"""Threaded TCP client for the FOC Stim RPC protocol.

Port of the transport behaviour of Restim's ``FOCStimProtoDevice`` /
``FOCStimProtoAPI`` (MIT licence) from Qt signals/sockets to plain
sockets and threads:

- a reader thread receives bytes, runs them through the HDLC parser and
  the protobuf wire decoder, fulfils pending request futures, and flags
  device-boot notifications;
- request ids cycle 1..4095 (Restim: modulo 4096, skipping 0);
- sends are serialised with a lock (HDLC encode + sendall).

Only the requests this add-on needs are implemented: firmware version,
capabilities, signal start/stop and axis move-to. IMU streaming, WiFi
provisioning, firmware flashing and teleplot are intentionally omitted.
"""
import logging
import random
import socket
import threading
import time

from . import wire
from .hdlc import HDLC

logger = logging.getLogger("focstim.client")

DEFAULT_PORT = 55533
RECV_CHUNK = 256


class FOCError(Exception):
    pass


class FOCConnectionError(FOCError):
    pass


class FOCTimeoutError(FOCError):
    pass


class RequestFuture(object):
    def __init__(self, request_id):
        self.id = request_id
        self._event = threading.Event()
        self._result = None
        self._error = None
        self.created = time.monotonic()

    def complete(self, result):
        if not self._event.is_set():
            self._result = result
            self._event.set()

    def fail(self, error):
        if not self._event.is_set():
            self._error = error
            self._event.set()

    def timed_out(self):
        if not self._event.is_set():
            self._error = FOCTimeoutError("request %d timed out" % self.id)
            self._event.set()

    def wait(self, timeout):
        """Block up to *timeout* seconds; return the ParsedMessage response."""
        if not self._event.wait(timeout):
            raise FOCTimeoutError("request %d timed out after %.1fs" % (self.id, timeout))
        if self._error is not None:
            raise self._error
        return self._result

    def done(self):
        return self._event.is_set()


class FOCStimClient(object):
    def __init__(self, host, port=DEFAULT_PORT):
        self.host = host
        self.port = port
        self._sock = None
        self._hdlc = HDLC()
        self._reader_thread = None
        self._send_lock = threading.Lock()
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._request_id = random.randint(1, 4096)
        self._stop_event = threading.Event()
        self._boot_event = threading.Event()
        self.connected = False
        self.bytes_read = 0
        self.bytes_written = 0

    # -- lifecycle -----------------------------------------------------------

    def connect(self, timeout=3.0):
        if self.connected:
            return
        logger.info("connecting to FOC-Stim at %s:%d", self.host, self.port)
        try:
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
        except OSError as exc:
            raise FOCConnectionError(
                "could not connect to FOC-Stim at %s:%d (%s)" % (self.host, self.port, exc))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # Short timeout so the reader thread can notice stop requests.
        sock.settimeout(0.5)
        self._sock = sock
        self._stop_event.clear()
        self._boot_event.clear()
        self.connected = True
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="focstim-reader", daemon=True)
        self._reader_thread.start()

    def close(self):
        self._stop_event.set()
        self._fail_all_pending(FOCConnectionError("connection closed"))
        sock = self._sock
        self._sock = None
        was_connected = self.connected
        self.connected = False
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        thread = self._reader_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._reader_thread = None
        return was_connected

    @property
    def boot_requested_stop(self):
        return self._boot_event.is_set()

    @property
    def pending_count(self):
        with self._pending_lock:
            return len(self._pending)

    def expire_pending(self, max_age=4.0):
        """Drop (and fail) requests older than *max_age* seconds.
        Returns the number expired. Mirrors Restim's 4 s axis timeout."""
        now = time.monotonic()
        expired = []
        with self._pending_lock:
            for req_id, fut in list(self._pending.items()):
                if now - fut.created > max_age:
                    expired.append(fut)
                    del self._pending[req_id]
        for fut in expired:
            fut.timed_out()
        return len(expired)

    # -- sending -------------------------------------------------------------

    def _next_request_id(self):
        self._request_id = (self._request_id + 1) % 4096
        if self._request_id == 0:
            self._request_id = 1
        return self._request_id

    def _send(self, payload):
        frame = HDLC.encode(payload)
        with self._send_lock:
            if self._sock is None:
                raise FOCConnectionError("not connected")
            try:
                self._sock.sendall(frame)
            except OSError as exc:
                raise FOCConnectionError("error writing to FOC-Stim (%s)" % exc)
            self.bytes_written += len(frame)

    def _request(self, builder, *args):
        request_id = self._next_request_id()
        payload = builder(request_id, *args)
        fut = RequestFuture(request_id)
        with self._pending_lock:
            self._pending[request_id] = fut
        try:
            self._send(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise
        return fut

    def request_firmware_version(self):
        return self._request(wire.build_firmware_version_request)

    def request_capabilities_get(self):
        return self._request(wire.build_capabilities_get_request)

    def request_start_signal(self, mode):
        return self._request(wire.build_signal_start_request, mode)

    def request_stop_signal(self):
        return self._request(wire.build_signal_stop_request)

    def request_axis_move_to(self, axis, value, interval):
        return self._request(wire.build_axis_move_to_request, axis, float(value), int(interval))

    # -- receiving -----------------------------------------------------------

    def _fail_all_pending(self, error):
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for fut in pending:
            fut.fail(error)

    def _reader_loop(self):
        sock = self._sock
        try:
            while not self._stop_event.is_set():
                try:
                    block = sock.recv(RECV_CHUNK)
                except socket.timeout:
                    continue
                except OSError as exc:
                    if not self._stop_event.is_set():
                        logger.error("FOC-Stim connection error: %s", exc)
                    break
                if not block:
                    if not self._stop_event.is_set():
                        logger.error("FOC-Stim closed the connection")
                    break
                self.bytes_read += len(block)
                for frame in self._hdlc.parse(block):
                    self._handle_frame(frame)
        finally:
            if self.connected and not self._stop_event.is_set():
                self.connected = False
                self._fail_all_pending(FOCConnectionError("connection lost"))
            self._stop_event.set()

    def _handle_frame(self, frame):
        try:
            message = wire.parse_rpc_message(frame)
        except wire.WireError:
            logger.error("protobuf decode error")
            return

        if message.kind == "response":
            with self._pending_lock:
                fut = self._pending.pop(message.request_id, None)
            if fut is not None:
                fut.complete(message)
            else:
                logger.warning("no pending request for response id %r", message.request_id)
        elif message.kind == "notification":
            if message.notification_boot:
                logger.error("boot notification received - device restarted")
                self._boot_event.set()
                self._fail_all_pending(FOCConnectionError("device rebooted"))
            elif message.notification_debug_string:
                logger.warning("device: %s", message.notification_debug_string)
            # All other notifications (currents, battery, ...) are ignored.
