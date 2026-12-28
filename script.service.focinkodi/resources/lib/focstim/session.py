"""One playback session: handshake with the FOC Stim, then stream axes.

This is the Kodi-agnostic core of the add-on. The Kodi service supplies:

- ``config_provider``: callable returning the current ``AddonConfig``
  (called per tick, so preset/calibration changes apply live);
- ``playback_provider``: callable returning a ``PlaybackSnapshot`` with the
  current media position (already extrapolated by the service), whether
  media is playing (not paused), when playback last (re)started for the
  slow-start ramp, and a generation counter that increments on seek/file
  change.

The init/teardown sequence, dirty-only sending, 1 s forced resend and
pending-request guard mirror Restim's ``FOCStimProtoDevice``.
"""
import logging
import threading
import time
from dataclasses import dataclass

from . import algorithms, wire
from .config import SLOW_START_SECONDS
from .foc_client import FOCStimClient, FOCError

logger = logging.getLogger("focstim.session")

# Restim firmware compatibility (proto_device.py)
FOCSTIM_VERSION_MAJOR = 2
FOCSTIM_VERSION_MINIMUM_MINOR = 0
FOCSTIM_VERSION_BRANCH = "main"

TIMEOUT_SETUP = 2.0      # seconds, firmware/capabilities/start requests
TIMEOUT_CONNECT = 3.0    # seconds, TCP connect
#: Fixed firmware ramp interval (Restim parity). Deliberately NOT adapted
#: to the observed send cadence: with deadline-anchored pacing (below)
#: batches arrive every tick_interval, so a fixed 30 ms ramp always
#: overlaps the next move and the device's lag is a constant
#: (interval x velocity). Deriving the interval from the last gap would
#: make that lag a host-scheduling random variable, and could not
#: prevent holds during an unpredictable hiccup anyway (the interval
#: for the batch before the hiccup is already fixed by then).
AXIS_MOVE_INTERVAL_MS = 30
PENDING_LIMIT = 20
FORCE_RESEND_INTERVAL_S = 1.0


@dataclass
class PlaybackSnapshot(object):
    media_time: float = 0.0
    is_playing: bool = False
    play_started_monotonic: float = None
    generation: int = 0


class FOCSession(object):
    def __init__(self, ip_address, mode, timelines, config_provider,
                 playback_provider, client_factory=None,
                 tick_interval=1.0 / 60.0):
        self.ip_address = ip_address
        self.mode = mode  # "3ph" or "4ph"
        self.timelines = timelines
        self.config_provider = config_provider
        self.playback_provider = playback_provider
        self.client_factory = client_factory or (lambda ip: FOCStimClient(ip))
        self.tick_interval = tick_interval

        self._thread = None
        self._stop_event = threading.Event()
        self.error_message = None
        self.signal_started = False
        self.client = None

    # -- thread control --------------------------------------------------------

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_guarded, name="focstim-session", daemon=True)
        self._thread.start()

    def stop(self, timeout=3.0):
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() \
                and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()

    # -- helpers ---------------------------------------------------------------

    def _media_time(self, snapshot, config):
        return snapshot.media_time + config.sync_offset_ms / 1000.0

    def _slow_start_multiplier(self, snapshot):
        if not snapshot.is_playing:
            return 0.0
        if snapshot.play_started_monotonic is None:
            return 1.0
        elapsed = time.monotonic() - snapshot.play_started_monotonic
        if SLOW_START_SECONDS <= 0:
            return 1.0
        return max(0.0, min(1.0, elapsed / SLOW_START_SECONDS))

    def _current_params(self):
        config = self.config_provider()
        snapshot = self.playback_provider()
        params = algorithms.parameter_dict(
            self.mode,
            self._media_time(snapshot, config),
            self.timelines,
            config,
            is_playing=snapshot.is_playing,
            inactivity_volume=self._slow_start_multiplier(snapshot),
        )
        return params, snapshot, config

    # -- main ------------------------------------------------------------------

    def _run_guarded(self):
        try:
            self._run()
        except FOCError as exc:
            self.error_message = str(exc)
            logger.error("FOC session failed: %s", exc)
        except Exception:
            self.error_message = "unexpected error (see kodi.log)"
            logger.exception("FOC session crashed")
        finally:
            client = self.client
            if client is not None:
                if self.signal_started and client.connected:
                    try:
                        client.request_stop_signal().wait(0.5)
                    except Exception:
                        pass
                try:
                    client.close()
                except Exception:
                    pass
            logger.info("FOC session ended")

    def _run(self):
        client = self.client_factory(self.ip_address)
        self.client = client
        client.connect(timeout=TIMEOUT_CONNECT)

        # Firmware version / compatibility -------------------------------------------------
        logger.info("get firmware version...")
        try:
            response = client.request_firmware_version().wait(TIMEOUT_SETUP)
        except FOCError:
            raise
        firmware = response.firmware
        if firmware is None:
            raise FOCError("no firmware version in device response")
        logger.info("firmware %d.%d.%d branch=%r comment=%r",
                    firmware.major, firmware.minor, firmware.revision,
                    firmware.branch, firmware.comment)
        if firmware.branch != FOCSTIM_VERSION_BRANCH:
            raise FOCError(
                "incompatible FOC-Stim firmware branch %r (expected %r)"
                % (firmware.branch, FOCSTIM_VERSION_BRANCH))
        if firmware.major != FOCSTIM_VERSION_MAJOR \
                or firmware.minor < FOCSTIM_VERSION_MINIMUM_MINOR:
            raise FOCError(
                "incompatible FOC-Stim firmware %d.%d.%d (needs >= %d.%d.0)"
                % (firmware.major, firmware.minor, firmware.revision,
                   FOCSTIM_VERSION_MAJOR, FOCSTIM_VERSION_MINIMUM_MINOR))

        # Capabilities (informational; IMU streaming intentionally skipped) ---------------
        logger.info("get device capabilities...")
        try:
            response = client.request_capabilities_get().wait(TIMEOUT_SETUP)
            if response.capabilities is not None:
                logger.info("capabilities: %s", response.capabilities)
        except FOCError:
            raise

        # Initial axis values (interval=0), then start the signal --------------------------
        params, snapshot, _config = self._current_params()
        logger.info("start signal (mode=%s)...", self.mode)
        for axis, value in params.items():
            client.request_axis_move_to(axis, value, 0)

        mode_enum = (wire.OUTPUT_FOURPHASE_INDIVIDUAL_ELECTRODES
                     if self.mode == "4ph" else wire.OUTPUT_THREEPHASE)
        response = client.request_start_signal(mode_enum).wait(TIMEOUT_SETUP)
        if response.error_code:
            raise FOCError("device returned error starting signal (code %r)"
                           % (response.error_code,))
        self.signal_started = True
        logger.info("signal generation started")

        # Transmit loop ---------------------------------------------------------------------
        # Deadline-anchored pacing: batches are due on a fixed
        # tick_interval grid, so per-batch work (parameter computation,
        # TCP sends) does not accumulate into the period the way a
        # wait-after-work loop does. A batch that overruns its slot by
        # less than a full tick simply makes the next batch immediate;
        # falling a full tick behind resyncs the grid instead of
        # bursting catch-up batches of stale values (each batch already
        # carries the latest parameters).
        dirty = dict(params)
        last_generation = snapshot.generation
        last_force = time.monotonic()
        next_deadline = time.monotonic()
        while not self._stop_event.is_set():
            delay = next_deadline - time.monotonic()
            if delay > 0 and self._stop_event.wait(delay):
                break

            if client.boot_requested_stop:
                raise FOCError("device rebooted")
            if not client.connected:
                raise FOCError("connection to FOC-Stim lost")

            client.expire_pending(max_age=4.0)

            params, snapshot, _config = self._current_params()
            now = time.monotonic()
            generation_changed = snapshot.generation != last_generation
            periodic_force = (now - last_force) >= FORCE_RESEND_INTERVAL_S
            force = generation_changed or periodic_force
            interval = 0 if generation_changed else AXIS_MOVE_INTERVAL_MS

            if client.pending_count <= PENDING_LIMIT:
                for axis, value in params.items():
                    if force or dirty.get(axis) != value:
                        client.request_axis_move_to(axis, value, interval)
                dirty = dict(params)
                if force:
                    last_force = now
            # else: avoid spamming updates during a connection interruption
            # (matches Restim's pending-request guard).

            last_generation = snapshot.generation
            next_deadline += self.tick_interval
            now = time.monotonic()
            if now - next_deadline >= self.tick_interval:
                next_deadline = now + self.tick_interval
