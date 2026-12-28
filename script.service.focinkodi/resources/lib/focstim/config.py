"""Configuration, presets and Restim-default constants for the FOC in Kodi add-on.

Pure stdlib module: no Kodi imports, so it can be unit-tested outside Kodi.
Values come from ``resources/settings.xml`` via the Kodi service entry point.
"""
import itertools
from dataclasses import dataclass, replace
from typing import Optional


# ---------------------------------------------------------------------------
# Restim defaults (qt_ui/settings.py and qt_ui/models/funscript_kit.py)
# ---------------------------------------------------------------------------

#: Carrier frequency constant used by Restim when no .frequency funscript exists.
DEFAULT_CARRIER_HZ = 700.0
#: Pulse frequency constant when no .pulse_frequency funscript exists.
DEFAULT_PULSE_FREQUENCY_HZ = 70.0
#: Pulse width constant (carrier cycles) when no .pulse_width funscript exists.
DEFAULT_PULSE_WIDTH_CYCLES = 5.0
#: Pulse rise time constant (carrier cycles) when no .pulse_rise_time funscript.
DEFAULT_PULSE_RISE_TIME_CYCLES = 10.0
#: Pulse interval random constant. Restim stores the UI percent (10) divided
#: by 100 and sends that fraction on AXIS_PULSE_INTERVAL_RANDOM_PERCENT.
DEFAULT_PULSE_INTERVAL_RANDOM = 0.1
#: Nerve time constant used by TauCalibration (settings.tau_us).
TAU_US = 355.0
#: Waveform amplitude cap in amps (DeviceConfiguration default 0.120 A).
WAVEFORM_AMPLITUDE_AMPS = 0.120
#: Hardware carrier limits (stim_math/limits.CarrierFrequencyFOC).
CARRIER_MIN_HZ = 300.0
CARRIER_MAX_HZ = 2000.0
#: Safety limits applied to the carrier before tau derating. Deliberately the
#: hardware extremes so that preset ranges are used exactly as specified
#: (Restim's code default safety range is 500-1000 Hz, which would cap the
#: add-on presets at 800-1500 Hz; the add-on presets are authoritative
#: instead).
SAFETY_MIN_CARRIER_HZ = CARRIER_MIN_HZ
SAFETY_MAX_CARRIER_HZ = CARRIER_MAX_HZ
#: Restim feature flags (settings.py defaults).
BURST_GAP_ENABLED = True
PULSE_FREQUENCY_ADJUSTMENT_ENABLED = True
#: Slow-start ramp duration in seconds (settings.volume_slow_start_time).
SLOW_START_SECONDS = 1.0


@dataclass(frozen=True)
class Preset:
    name: str
    carrier: tuple        # (min, max) Hz; min == max means fixed
    pulse_frequency: tuple  # (min, max) Hz
    pulse_width: tuple    # (min, max) carrier cycles
    pulse_rise_time: tuple  # (min, max) carrier cycles


# Order is the stored settings.xml option order (preset_index), so do not
# reorder. Every preset currently shares the 800-1500 Hz carrier range, but
# ``carrier`` stays a per-preset parameter: .foc.ini files can override it
# per video (see with_video_overrides), and presets may diverge again later.
PRESETS = (
    Preset("Default", (800.0, 1500.0), (0.0, 100.0), (3.0, 10.0), (2.0, 20.0)),
    Preset("Punchy", (800.0, 1500.0), (0.0, 100.0), (3.0, 20.0), (2.0, 20.0)),
    Preset("Spicy", (800.0, 1500.0), (0.0, 200.0), (3.0, 10.0), (2.0, 20.0)),
    Preset("Punchy + Spicy", (800.0, 1500.0), (0.0, 200.0), (3.0, 20.0), (2.0, 20.0)),
    Preset("RIP", (800.0, 1500.0), (0.0, 200.0), (3.0, 20.0), (2.0, 2.0)),
)


# ---------------------------------------------------------------------------
# Electrode layouts
#
# A layout tuple is written in physical/device order and lists which
# *content* electrode feeds each physical electrode: layout[i] is the
# content electrode (1-based) sent to physical electrode i+1. The physical
# wiring is fixed (1,2,3 / 1,2,3,4 lowest-to-highest); layouts remap content
# onto it in software. Calibration stays bound to the physical electrodes.
# The tables are in lexicographic order and mirror the option order (and
# stored values) in resources/settings.xml; their order is part of the
# persisted settings format, so do not reorder once shipped.
# ---------------------------------------------------------------------------

LAYOUTS_3PH = tuple(itertools.permutations((1, 2, 3)))
LAYOUTS_4PH = tuple(itertools.permutations((1, 2, 3, 4)))

#: Default settings (settings.xml <default> and config_from_values fallback):
#: triphase content most commonly expects 2,3,1; four-phase uses the
#: physical standard order. (The AddonConfig dataclass default itself is
#: the identity layout, the neutral value for programmatic construction.)
DEFAULT_LAYOUT_3PH_INDEX = 3
DEFAULT_LAYOUT_4PH_INDEX = 0
DEFAULT_LAYOUT_3PH = LAYOUTS_3PH[DEFAULT_LAYOUT_3PH_INDEX]
DEFAULT_LAYOUT_4PH = LAYOUTS_4PH[DEFAULT_LAYOUT_4PH_INDEX]


def parse_layout_string(value, size):
    """Parse a layout like ``"3, 2, 1"`` for ``size`` electrodes.

    Returns the validated tuple, or None if the value is not a permutation
    of 1..size. Accepts comma- and/or whitespace-separated integers.
    """
    if isinstance(value, (list, tuple)):
        parts = list(value)
    elif isinstance(value, str):
        parts = value.replace(",", " ").split()
    else:
        return None
    if len(parts) != size:
        return None
    result = []
    for part in parts:
        try:
            # int(str) rejects floats like "1.5"; int(1.5) would truncate.
            number = part if isinstance(part, int) and not isinstance(part, bool) \
                else int(str(part).strip())
        except (TypeError, ValueError):
            return None
        result.append(number)
    if sorted(result) != list(range(1, size + 1)):
        return None
    return tuple(result)


def _layout_from_value(value, layouts, default_index):
    """Resolve a raw setting value to a layout tuple.

    Accepts a stored setting index (int, as Kodi provides), a layout string
    ("3,2,1") or a tuple/list. Anything invalid falls back to the layout at
    ``default_index``.
    """
    size = len(layouts[0])
    if isinstance(value, (str, list, tuple)):
        parsed = parse_layout_string(value, size)
        if parsed is not None:
            return parsed
    idx = _to_int(value, default_index)
    if 0 <= idx < len(layouts):
        return layouts[idx]
    return layouts[default_index]


@dataclass(frozen=True)
class VideoOverrides:
    """Per-video overrides from a ``<video>.foc.ini`` file (all optional).

    Ranges are stored as individual bounds, but a range only takes effect
    when *both* bounds are present (see with_video_overrides merging and
    foc_ini parsing, which enforces this).
    """
    carrier_frequency_min: Optional[float] = None
    carrier_frequency_max: Optional[float] = None
    pulse_frequency_min: Optional[float] = None
    pulse_frequency_max: Optional[float] = None
    pulse_width_min: Optional[float] = None
    pulse_width_max: Optional[float] = None
    pulse_rise_time_min: Optional[float] = None
    pulse_rise_time_max: Optional[float] = None
    electrode_layout_3ph: Optional[tuple] = None
    electrode_layout_4ph: Optional[tuple] = None

    def is_empty(self):
        return all(value is None for value in (
            self.carrier_frequency_min, self.carrier_frequency_max,
            self.pulse_frequency_min, self.pulse_frequency_max,
            self.pulse_width_min, self.pulse_width_max,
            self.pulse_rise_time_min, self.pulse_rise_time_max,
            self.electrode_layout_3ph, self.electrode_layout_4ph))


def _merged_range(preset_range, override_min, override_max):
    """Preset range with an ini pair applied.

    Both bounds must be present (explicit ranges only) and ordered;
    otherwise the preset range is used unchanged.
    """
    if override_min is None or override_max is None:
        return preset_range
    pair = (float(override_min), float(override_max))
    if pair[0] > pair[1]:
        return preset_range
    return pair


@dataclass(frozen=True)
class Calibration3:
    """Per-electrode 3-phase calibration in dB (largest normalised to 0)."""
    a: float = 0.0
    b: float = 0.0
    c: float = 0.0
    center_reduction_percent: float = 13.0  # Restim default -0.604 dB ~= 12.98 %


@dataclass(frozen=True)
class Calibration4:
    """Per-electrode 4-phase calibration in dB (largest normalised to 0)."""
    a: float = 0.0
    b: float = 0.0
    c: float = 0.0
    d: float = 0.0
    center_reduction_percent: float = 7.0  # Restim default 0.07 fraction


@dataclass(frozen=True)
class AddonConfig:
    enabled: bool = True
    ip_address: str = ""
    preset_index: int = 0
    # "3ph" or "4ph": which complete funscript set to play when a video
    # has both. Videos with only one set always play that set.
    preferred_mode: str = "3ph"
    sync_offset_ms: float = 0.0
    calib3: Calibration3 = Calibration3()
    calib4: Calibration4 = Calibration4()
    electrode_layout_3ph: tuple = (1, 2, 3)
    electrode_layout_4ph: tuple = (1, 2, 3, 4)
    # Effective (merged) preset for the current video when a .foc.ini
    # overrides ranges; None means "use PRESETS[preset_index]". Only set
    # on copies produced by with_video_overrides(), never from settings.
    preset_override: Optional[Preset] = None

    @property
    def preset(self):
        if self.preset_override is not None:
            return self.preset_override
        idx = self.preset_index
        if idx < 0 or idx >= len(PRESETS):
            idx = 0
        return PRESETS[idx]

    def with_video_overrides(self, overrides):
        """Copy with per-video (.foc.ini) overrides applied.

        Ranges replace the corresponding preset range only when the ini
        specifies both bounds; layouts replace the settings layout for
        their mode only. Everything else (calibration, sync offset, ...)
        is inherited unchanged, so live settings changes still apply to
        non-overridden fields. Recompute per call from the *current*
        global config, never cache a merged preset at file-start time.
        """
        if overrides is None or overrides.is_empty():
            return self
        preset = self.preset
        merged = Preset(
            name=preset.name + " (ini)",
            carrier=_merged_range(preset.carrier,
                                  overrides.carrier_frequency_min,
                                  overrides.carrier_frequency_max),
            pulse_frequency=_merged_range(preset.pulse_frequency,
                                          overrides.pulse_frequency_min,
                                          overrides.pulse_frequency_max),
            pulse_width=_merged_range(preset.pulse_width,
                                      overrides.pulse_width_min,
                                      overrides.pulse_width_max),
            pulse_rise_time=_merged_range(preset.pulse_rise_time,
                                          overrides.pulse_rise_time_min,
                                          overrides.pulse_rise_time_max),
        )
        return replace(
            self,
            preset_override=merged,
            electrode_layout_3ph=(
                overrides.electrode_layout_3ph
                if overrides.electrode_layout_3ph is not None
                else self.electrode_layout_3ph),
            electrode_layout_4ph=(
                overrides.electrode_layout_4ph
                if overrides.electrode_layout_4ph is not None
                else self.electrode_layout_4ph),
        )


def describe_playback(mode, config):
    """Single-line summary of a playback's effective mode, layout and ranges.

    One line on purpose: Kodi notifications scroll long single-line text,
    whereas multi-line notifications overflow/clip in the dialog box.
    Kept short (no preset name, no unit on the cycle-count ranges) so the
    scroll-through is quick.

    ``config`` must already be the effective config for the video (i.e.
    ``with_video_overrides()`` applied by the caller), so the ranges and
    layout shown are the merged ini/settings values actually in use; a
    ``<video>.foc.ini`` that took effect is visible from those values
    differing from the settings/preset ones. Ranges are the configured
    ones, before downstream algorithm/firmware clamping.
    """
    preset = config.preset
    if mode == "4ph":
        mode_label = "4-phase"
        layout = config.electrode_layout_4ph
    else:
        mode_label = "3-phase"
        layout = config.electrode_layout_3ph
    layout_text = ", ".join(str(v) for v in layout) if layout else ""

    def fmt_range(label, values, unit=None):
        low, high = values
        text = "%g" % low if low == high else "%g-%g" % (low, high)
        return "%s %s%s" % (label, text, " " + unit if unit else "")

    ranges = " · ".join((
        fmt_range("Carrier", preset.carrier, "Hz"),
        fmt_range("Pulse freq", preset.pulse_frequency, "Hz"),
        fmt_range("Pulse width", preset.pulse_width),
        fmt_range("Pulse rise", preset.pulse_rise_time),
    ))
    return "%s · Layout %s · %s" % (mode_label, layout_text, ranges)


def _to_float(value, default):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value, default):
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_bool(value, default):
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _to_preset_index(value, default=0):
    if isinstance(value, str):
        lowered = value.strip().lower()
        for i, preset in enumerate(PRESETS):
            if lowered == preset.name.lower():
                return i
    idx = _to_int(value, default)
    if idx < 0 or idx >= len(PRESETS):
        return default
    return idx


def _to_preferred_mode(value, default="3ph"):
    """Resolve a raw preferred-mode value to "3ph" or "4ph".

    Accepts the stored setting index (0/1, as Kodi provides), its string
    form, or a mode name ("3ph"/"4ph", "3-phase"/"4-phase", ...).
    Anything else falls back to ``default`` (three-phase).
    """
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "4", "4ph", "4-phase", "four-phase", "fourphase"):
            return "4ph"
        if lowered in ("0", "3", "3ph", "3-phase", "three-phase",
                       "threephase"):
            return "3ph"
        return default
    idx = _to_int(value, 0)
    if idx == 1:
        return "4ph"
    if idx == 0:
        return "3ph"
    return default


def config_from_values(values):
    """Build an AddonConfig from a mapping of raw setting values.

    ``values`` maps setting ids (see resources/settings.xml) to raw values as
    returned by xbmcaddon (strings, bools, numbers). Missing keys fall back
    to Restim-derived defaults.
    """
    values = values or {}
    # xbmcaddon in some Kodi versions returns the profile/setting id for
    # unset string settings as "" - handled by _to_float/_to_int defaults.
    return AddonConfig(
        enabled=_to_bool(values.get("enabled"), True),
        ip_address=str(values.get("ip_address") or "").strip(),
        preset_index=_to_preset_index(values.get("preset", 0)),
        preferred_mode=_to_preferred_mode(values.get("preferred_mode")),
        sync_offset_ms=_to_float(values.get("sync_offset_ms"), 0.0),
        calib3=Calibration3(
            a=_to_float(values.get("calib3_a"), 0.0),
            b=_to_float(values.get("calib3_b"), 0.0),
            c=_to_float(values.get("calib3_c"), 0.0),
            center_reduction_percent=_to_float(values.get("calib3_center_pct"), 13.0),
        ),
        calib4=Calibration4(
            a=_to_float(values.get("calib4_a"), 0.0),
            b=_to_float(values.get("calib4_b"), 0.0),
            c=_to_float(values.get("calib4_c"), 0.0),
            d=_to_float(values.get("calib4_d"), 0.0),
            center_reduction_percent=_to_float(values.get("calib4_center_pct"), 7.0),
        ),
        electrode_layout_3ph=_layout_from_value(
            values.get("electrode_layout_3ph"), LAYOUTS_3PH,
            DEFAULT_LAYOUT_3PH_INDEX),
        electrode_layout_4ph=_layout_from_value(
            values.get("electrode_layout_4ph"), LAYOUTS_4PH,
            DEFAULT_LAYOUT_4PH_INDEX),
    )
