"""Minimal protobuf wire codec for the FOC Stim RPC protocol.

Kodi's ``script.module.protobuf`` is version 4.23.2, while Restim's generated
``*_pb2.py`` files require protobuf 6.31, so Restim's generated code cannot
be used in Kodi. The FOC Stim messages needed by this add-on are tiny,
however, and this module implements just enough of the protobuf wire format
(varint, length-delimited, 32-bit float) to encode the six request types we
send and decode the response/notification fields we read. Encoding is
byte-for-byte identical to Restim's generated code (verified by unit tests
against the real protobuf library), including proto3 default omission.

Field numbers are taken from the descriptors embedded in Restim's
``device/focstim/*_pb2.py`` files (no .proto sources ship with Restim).
"""
import struct


class WireError(Exception):
    pass


# ---------------------------------------------------------------------------
# Low level wire primitives
# ---------------------------------------------------------------------------

WIRE_VARINT = 0
WIRE_64BIT = 1
WIRE_LENGTH_DELIMITED = 2
WIRE_32BIT = 5


def encode_varint(value):
    value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def decode_varint(data, pos):
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise WireError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise WireError("varint too long")


def _tag(field_number, wire_type):
    return encode_varint((field_number << 3) | wire_type)


def encode_varint_field(field_number, value):
    if value == 0:  # proto3 default omission
        return b""
    return _tag(field_number, WIRE_VARINT) + encode_varint(value)


def encode_float_field(field_number, value):
    if value == 0.0:  # proto3 default omission (also matches -0.0)
        return b""
    return _tag(field_number, WIRE_32BIT) + struct.pack('<f', value)


def encode_bytes_field(field_number, payload):
    return _tag(field_number, WIRE_LENGTH_DELIMITED) + encode_varint(len(payload)) + payload


def encode_string_field(field_number, value):
    return encode_bytes_field(field_number, value.encode('utf-8'))


def parse_fields(data):
    """Yield ``(field_number, wire_type, value)`` for each field in *data*.

    Values are decoded as: varint -> int, 32-bit -> float, 64-bit -> bytes,
    length-delimited -> bytes. Unknown fields are yielded too (callers skip
    them), which keeps the parser forward-compatible with new device
    notifications and firmware fields.
    """
    pos = 0
    end = len(data)
    while pos < end:
        tag, pos = decode_varint(data, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if wire_type == WIRE_VARINT:
            value, pos = decode_varint(data, pos)
            yield field_number, wire_type, value
        elif wire_type == WIRE_64BIT:
            if pos + 8 > end:
                raise WireError("truncated 64-bit field")
            value = data[pos:pos + 8]
            pos += 8
            yield field_number, wire_type, bytes(value)
        elif wire_type == WIRE_LENGTH_DELIMITED:
            length, pos = decode_varint(data, pos)
            if pos + length > end:
                raise WireError("truncated length-delimited field")
            value = data[pos:pos + length]
            pos += length
            yield field_number, wire_type, bytes(value)
        elif wire_type == WIRE_32BIT:
            if pos + 4 > end:
                raise WireError("truncated 32-bit field")
            value = struct.unpack('<f', data[pos:pos + 4])[0]
            pos += 4
            yield field_number, wire_type, value
        else:
            raise WireError("unsupported wire type %d" % wire_type)


# ---------------------------------------------------------------------------
# FOC Stim message field numbers (focstim_rpc.proto / messages.proto)
# ---------------------------------------------------------------------------

# RpcMessage
RPC_REQUEST = 2
RPC_RESPONSE = 4
RPC_NOTIFICATION = 5

# Request / Response common
REQ_ID = 1

# Request oneof fields
REQUEST_AXIS_MOVE_TO = 5
REQUEST_FIRMWARE_VERSION = 500
REQUEST_CAPABILITIES_GET = 501
REQUEST_SIGNAL_START = 502
REQUEST_SIGNAL_STOP = 503

# Response oneof fields
RESPONSE_ERROR = 3
RESPONSE_FIRMWARE_VERSION = 500
RESPONSE_CAPABILITIES_GET = 501

# RequestAxisMoveTo
AXIS_MOVE_TO_AXIS = 1
AXIS_MOVE_TO_VALUE = 3
AXIS_MOVE_TO_INTERVAL = 4

# RequestSignalStart
SIGNAL_START_MODE = 1

# OutputMode enum
OUTPUT_THREEPHASE = 2
OUTPUT_FOURPHASE_INDIVIDUAL_ELECTRODES = 4

# ResponseFirmwareVersion
FW_RESP_STM32_VERSION = 3
FW_RESP_ESP32_VERSION = 4

# FirmwareVersion
FW_MAJOR = 1
FW_MINOR = 2
FW_REVISION = 3
FW_BRANCH = 4
FW_COMMENT = 5

# ResponseCapabilitiesGet
CAP_THREEPHASE = 1
CAP_FOURPHASE = 2
CAP_BATTERY = 3
CAP_DEVICE_VOLUME = 4
CAP_MAX_WAVEFORM_AMPS = 5
CAP_LSM6DSOX = 6

# Error
ERROR_CODE = 1

# Notification (inside RpcMessage field 5)
NOTIF_BOOT = 1
NOTIF_DEBUG_STRING = 1000
DEBUG_STRING_MESSAGE = 1


# ---------------------------------------------------------------------------
# Encoding (client -> device)
# ---------------------------------------------------------------------------

def encode_axis_move_to(axis, value, interval):
    payload = encode_varint_field(AXIS_MOVE_TO_AXIS, axis)
    payload += encode_float_field(AXIS_MOVE_TO_VALUE, float(value))
    payload += encode_varint_field(AXIS_MOVE_TO_INTERVAL, int(interval))
    return payload


def encode_signal_start(mode):
    return encode_varint_field(SIGNAL_START_MODE, mode)


def build_rpc_request(request_id, oneof_field, inner_payload=b""):
    """Build a serialised RpcMessage wrapping a Request."""
    request = encode_varint_field(REQ_ID, request_id)
    request += encode_bytes_field(oneof_field, inner_payload)
    return encode_bytes_field(RPC_REQUEST, request)


def build_firmware_version_request(request_id):
    return build_rpc_request(request_id, REQUEST_FIRMWARE_VERSION)


def build_capabilities_get_request(request_id):
    return build_rpc_request(request_id, REQUEST_CAPABILITIES_GET)


def build_signal_start_request(request_id, mode):
    return build_rpc_request(request_id, REQUEST_SIGNAL_START, encode_signal_start(mode))


def build_signal_stop_request(request_id):
    return build_rpc_request(request_id, REQUEST_SIGNAL_STOP)


def build_axis_move_to_request(request_id, axis, value, interval):
    return build_rpc_request(
        request_id, REQUEST_AXIS_MOVE_TO, encode_axis_move_to(axis, value, interval))


# ---------------------------------------------------------------------------
# Decoding (device -> client)
# ---------------------------------------------------------------------------

class FirmwareVersion(object):
    def __init__(self):
        self.major = 0
        self.minor = 0
        self.revision = 0
        self.branch = ""
        self.comment = ""

    def __repr__(self):
        return "FirmwareVersion(%d.%d.%d branch=%r)" % (
            self.major, self.minor, self.revision, self.branch)


class Capabilities(object):
    def __init__(self):
        self.threephase = False
        self.fourphase = False
        self.battery = False
        self.device_volume = False
        self.maximum_waveform_amplitude_amps = 0.0
        self.lsm6dsox = False

    def __repr__(self):
        return ("Capabilities(threephase=%r, fourphase=%r, battery=%r, "
                "device_volume=%r, max_amplitude=%r, lsm6dsox=%r)" % (
                    self.threephase, self.fourphase, self.battery,
                    self.device_volume, self.maximum_waveform_amplitude_amps,
                    self.lsm6dsox))


class ParsedMessage(object):
    def __init__(self):
        self.kind = "unknown"  # "response" | "notification" | "request"
        self.request_id = None
        self.firmware = None          # FirmwareVersion (stm32) or None
        self.capabilities = None      # Capabilities or None
        self.error_code = None        # int or None
        self.notification_boot = False
        self.notification_debug_string = None

    def __repr__(self):
        return ("ParsedMessage(kind=%r, id=%r, firmware=%r, capabilities=%r, "
                "error=%r, boot=%r, debug=%r)" % (
                    self.kind, self.request_id, self.firmware,
                    self.capabilities, self.error_code,
                    self.notification_boot, self.notification_debug_string))


def _parse_firmware_version(payload):
    version = FirmwareVersion()
    for field, wire_type, value in parse_fields(payload):
        if field == FW_MAJOR and wire_type == WIRE_VARINT:
            version.major = value
        elif field == FW_MINOR and wire_type == WIRE_VARINT:
            version.minor = value
        elif field == FW_REVISION and wire_type == WIRE_VARINT:
            version.revision = value
        elif field == FW_BRANCH and wire_type == WIRE_LENGTH_DELIMITED:
            version.branch = value.decode('utf-8', 'replace')
        elif field == FW_COMMENT and wire_type == WIRE_LENGTH_DELIMITED:
            version.comment = value.decode('utf-8', 'replace')
    return version


def _parse_capabilities(payload):
    caps = Capabilities()
    for field, wire_type, value in parse_fields(payload):
        if wire_type == WIRE_VARINT:
            if field == CAP_THREEPHASE:
                caps.threephase = bool(value)
            elif field == CAP_FOURPHASE:
                caps.fourphase = bool(value)
            elif field == CAP_BATTERY:
                caps.battery = bool(value)
            elif field == CAP_DEVICE_VOLUME:
                caps.device_volume = bool(value)
            elif field == CAP_LSM6DSOX:
                caps.lsm6dsox = bool(value)
        elif field == CAP_MAX_WAVEFORM_AMPS and wire_type == WIRE_32BIT:
            caps.maximum_waveform_amplitude_amps = float(value)
    return caps


def _parse_error_code(payload):
    code = 0
    for field, wire_type, value in parse_fields(payload):
        if field == ERROR_CODE and wire_type == WIRE_VARINT:
            code = value
    return code


def _parse_response(payload, parsed):
    for field, wire_type, value in parse_fields(payload):
        if field == REQ_ID and wire_type == WIRE_VARINT:
            parsed.request_id = value
        elif field == RESPONSE_ERROR and wire_type == WIRE_LENGTH_DELIMITED:
            parsed.error_code = _parse_error_code(value)
        elif field == RESPONSE_FIRMWARE_VERSION and wire_type == WIRE_LENGTH_DELIMITED:
            for sub_field, sub_wire, sub_value in parse_fields(value):
                if sub_field == FW_RESP_STM32_VERSION and sub_wire == WIRE_LENGTH_DELIMITED:
                    parsed.firmware = _parse_firmware_version(sub_value)
        elif field == RESPONSE_CAPABILITIES_GET and wire_type == WIRE_LENGTH_DELIMITED:
            parsed.capabilities = _parse_capabilities(value)
    return parsed


def _parse_notification(payload, parsed):
    for field, wire_type, value in parse_fields(payload):
        if field == NOTIF_BOOT:
            parsed.notification_boot = True
        elif field == NOTIF_DEBUG_STRING and wire_type == WIRE_LENGTH_DELIMITED:
            for sub_field, sub_wire, sub_value in parse_fields(value):
                if sub_field == DEBUG_STRING_MESSAGE and sub_wire == WIRE_LENGTH_DELIMITED:
                    parsed.notification_debug_string = sub_value.decode('utf-8', 'replace')
    return parsed


def parse_rpc_message(data):
    """Parse a serialised RpcMessage into a ParsedMessage."""
    parsed = ParsedMessage()
    for field, wire_type, value in parse_fields(data):
        if field == RPC_RESPONSE and wire_type == WIRE_LENGTH_DELIMITED:
            parsed.kind = "response"
            _parse_response(value, parsed)
        elif field == RPC_NOTIFICATION and wire_type == WIRE_LENGTH_DELIMITED:
            parsed.kind = "notification"
            _parse_notification(value, parsed)
        elif field == RPC_REQUEST and wire_type == WIRE_LENGTH_DELIMITED:
            parsed.kind = "request"
    return parsed
