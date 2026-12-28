"""HDLC-style framing for the FOC Stim protocol.

Adapted from Restim's ``device/focstim/hdlc.py`` (MIT licence, see the
add-on LICENSE file). The CRC is Restim's ``crc.Calculator(crc.Crc16.X25)``
reimplemented as a small table-driven function so no third-party ``crc``
package is required in Kodi.

Wire format: 0x7E <escaped payload> <escaped CRC-16/X25, little endian> 0x7E
Escaping: 0x7E and 0x7D are sent as 0x7D followed by (byte XOR 0x20).
"""
import struct

# CRC-16/X25: reflected polynomial 0x8408, init 0xFFFF, xorout 0xFFFF.


def _make_crc_table():
    poly = 0x8408
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ poly
            else:
                crc >>= 1
        table.append(crc)
    return table


_CRC_TABLE = _make_crc_table()


def crc16_x25(data):
    """CRC-16/X25 checksum of *data* (matches crc.Calculator(crc.Crc16.X25))."""
    crc = 0xFFFF
    for byte in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFF


class HDLC(object):
    FRAME_BOUNDARY_MARKER = 0x7E
    ESCAPE_MARKER = 0x7D

    STATE_WAITING_FOR_FRAME_MARKER = 0
    STATE_CONSUMING_PAYLOAD = 1

    def __init__(self, max_len=1024):
        self._max_len = max_len
        self._escape_next = False
        self._state = HDLC.STATE_WAITING_FOR_FRAME_MARKER
        self._pending_payload = bytearray()

    def parse(self, data):
        """Feed raw bytes, return a list of complete, CRC-valid payloads."""
        resulting_frames = []

        for c in data:
            if c == HDLC.FRAME_BOUNDARY_MARKER:
                # end frame, check crc
                if len(self._pending_payload) >= 2:
                    payload = bytes(self._pending_payload[:-2])
                    packet_crc = struct.unpack(b'<H', bytes(self._pending_payload[-2:]))[0]
                    if crc16_x25(payload) == packet_crc:
                        resulting_frames.append(payload)
                    self._reset()
                else:
                    # frame not long enough to contain crc
                    self._reset()
            elif c == HDLC.ESCAPE_MARKER:
                self._escape_next = True
            else:
                if self._escape_next:
                    c ^= (1 << 5)
                    self._escape_next = False

                if self._state == self.STATE_CONSUMING_PAYLOAD:
                    self._pending_payload.append(c)

                if len(self._pending_payload) > self._max_len:
                    self._overrun()

        return resulting_frames

    @classmethod
    def encode(cls, payload):
        if len(payload) > 65536:
            raise ValueError("Maximum length of payload is 65536")

        checksum = struct.pack(b'<H', crc16_x25(payload))

        replacechars = {
            HDLC.FRAME_BOUNDARY_MARKER: [HDLC.ESCAPE_MARKER, (HDLC.FRAME_BOUNDARY_MARKER ^ 0x20)],
            HDLC.ESCAPE_MARKER: [HDLC.ESCAPE_MARKER, (HDLC.ESCAPE_MARKER ^ 0x20)],
        }

        def escape(s):
            out = []
            for c in s:
                if c in replacechars:
                    out.append(HDLC.ESCAPE_MARKER)
                    out.append(c ^ 0x20)
                else:
                    out.append(c)
            return out

        output = [HDLC.FRAME_BOUNDARY_MARKER] + \
            escape(payload) + \
            escape(checksum) + \
            [HDLC.FRAME_BOUNDARY_MARKER]

        return bytes(output)

    def _reset(self):
        self._escape_next = False
        self._pending_payload.clear()
        self._state = HDLC.STATE_CONSUMING_PAYLOAD

    def _overrun(self):
        self._escape_next = False
        self._pending_payload.clear()
        self._state = HDLC.STATE_WAITING_FOR_FRAME_MARKER

    @classmethod
    def _crcframe(cls, payload):
        return crc16_x25(payload)
