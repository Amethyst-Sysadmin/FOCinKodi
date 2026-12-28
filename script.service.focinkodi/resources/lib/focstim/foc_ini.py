"""Per-video ``<video>.foc.ini`` overrides.

Optional ini file sitting next to a video and its funscripts, e.g.
``Euphoria 8.foc.ini`` for ``Euphoria 8.mp4``. Stdlib-only (configparser),
Kodi-independent apart from an optional xbmcvfs-backed default reader,
mirroring focstim.funscript.

Format: a single ``[focstim]`` section. Range properties must give both
``*_min`` and ``*_max`` (a lone bound is ignored, keeping ranges explicit).
Any problem - unparseable file, invalid number, inverted range, invalid
layout - is logged and that field (or, for structural parse errors, the
whole file) is ignored; playback always proceeds with normal settings.
"""
import configparser
import logging
import math

from .config import VideoOverrides, parse_layout_string

logger = logging.getLogger("focstim.foc_ini")

SECTION = "focstim"

# ini key -> VideoOverrides field, grouped by range property
_RANGE_KEYS = (
    ("carrier_frequency", "carrier_frequency_min_hz", "carrier_frequency_max_hz"),
    ("pulse_frequency", "pulse_frequency_min_hz", "pulse_frequency_max_hz"),
    ("pulse_width", "pulse_width_min_cycles", "pulse_width_max_cycles"),
    ("pulse_rise_time", "pulse_rise_time_min_cycles", "pulse_rise_time_max_cycles"),
)
_LAYOUT_KEYS = (
    ("electrode_order_3ph", 3, "electrode_layout_3ph"),
    ("electrode_order_4ph", 4, "electrode_layout_4ph"),
)
_KNOWN_KEYS = set()
for _prop, _min_key, _max_key in _RANGE_KEYS:
    _KNOWN_KEYS.add(_min_key)
    _KNOWN_KEYS.add(_max_key)
for _key, _size, _field in _LAYOUT_KEYS:
    _KNOWN_KEYS.add(_key)


class FocIniError(ValueError):
    """The ini file could not be parsed at all (structural error)."""


def _default_reader(path):
    """Read a text file, preferring Kodi's VFS (handled by caller normally)."""
    try:
        import xbmcvfs
        with xbmcvfs.File(path, 'r') as f:
            return f.read()
    except Exception:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()


def _parse_float(raw, key, source):
    """Finite float from an ini value, or None (with a warning)."""
    if raw is None or raw.strip() == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("%s: %s=%r is not a number (ignoring)", source, key, raw)
        return None
    if not math.isfinite(value):
        logger.warning("%s: %s=%r is not finite (ignoring)", source, key, raw)
        return None
    return value


def parse_foc_ini_text(text, source="<ini>"):
    """Parse ini text into VideoOverrides.

    Raises FocIniError on structural errors (missing section header,
    duplicate keys, ...). Field-level problems are logged and the field
    is left unset.
    """
    parser = configparser.ConfigParser(
        interpolation=None, inline_comment_prefixes=(";", "#"))
    try:
        parser.read_string(text.lstrip("\ufeff"))
    except configparser.Error as exc:
        raise FocIniError(str(exc)) from exc

    values = {}
    if not parser.has_section(SECTION):
        # An empty/comment-only file has no sections: that is simply
        # "no overrides". Other sections are reported and ignored.
        for section in parser.sections():
            logger.warning("%s: ignoring section [%s] (expected [%s])",
                           source, section, SECTION)
        return VideoOverrides()

    for section in parser.sections():
        if section != SECTION:
            logger.warning("%s: ignoring section [%s] (expected [%s])",
                           source, section, SECTION)

    section = parser[SECTION]
    for key in section:
        if key not in _KNOWN_KEYS:
            logger.warning("%s: unknown key %r in [%s] (ignoring)",
                           source, key, SECTION)

    def raw_value(key):
        # configparser lowercases keys (optionxform), values are stripped.
        return section.get(key, fallback=None)

    for prop, min_key, max_key in _RANGE_KEYS:
        low = _parse_float(raw_value(min_key), min_key, source)
        high = _parse_float(raw_value(max_key), max_key, source)
        if (low is None) != (high is None):
            present = min_key if low is not None else max_key
            logger.warning("%s: %s given without its pair; both min and max "
                           "are required (ignoring %s)",
                           source, present, prop)
            low = high = None
        elif low is not None and low > high:
            logger.warning("%s: %s min (%s) > max (%s) (ignoring %s)",
                           source, min_key, low, high, prop)
            low = high = None
        values[prop + "_min"] = low
        values[prop + "_max"] = high

    for key, size, field in _LAYOUT_KEYS:
        raw = raw_value(key)
        if raw is None or raw.strip() == "":
            continue
        layout = parse_layout_string(raw, size)
        if layout is None:
            logger.warning("%s: %s=%r is not a permutation of 1..%d (ignoring)",
                           source, key, raw, size)
            continue
        values[field] = layout

    return VideoOverrides(**values)


def load_foc_ini(path, reader=None):
    """Load and parse the ini file at ``path``. Raises FocIniError/OSError."""
    text = (reader or _default_reader)(path)
    return parse_foc_ini_text(text, source=path)


def describe_overrides(overrides):
    """One-line human-readable summary of the set fields (for logging)."""
    if overrides is None or overrides.is_empty():
        return ""
    parts = []

    def fmt_range(label, low, high, unit):
        if low is not None and high is not None:
            parts.append("%s %g-%g %s" % (label, low, high, unit))

    fmt_range("carrier", overrides.carrier_frequency_min,
              overrides.carrier_frequency_max, "Hz")
    fmt_range("pulse_frequency", overrides.pulse_frequency_min,
              overrides.pulse_frequency_max, "Hz")
    fmt_range("pulse_width", overrides.pulse_width_min,
              overrides.pulse_width_max, "cycles")
    fmt_range("pulse_rise_time", overrides.pulse_rise_time_min,
              overrides.pulse_rise_time_max, "cycles")
    if overrides.electrode_layout_3ph is not None:
        parts.append("layout3 %s" % ",".join(
            str(v) for v in overrides.electrode_layout_3ph))
    if overrides.electrode_layout_4ph is not None:
        parts.append("layout4 %s" % ",".join(
            str(v) for v in overrides.electrode_layout_4ph))
    return ", ".join(parts)
