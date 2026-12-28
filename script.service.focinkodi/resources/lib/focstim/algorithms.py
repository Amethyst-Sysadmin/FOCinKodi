"""Pure-Python port of Restim's FOC Stim signal algorithms.

Ported from:
  - ``device/focstim/threephase_algorithm.py`` (FOCStimThreephaseAlgorithm)
  - ``device/focstim/fourphase_algorithm.py`` (FOCStimFourphaseAlgorithm)
  - helpers in ``stim_math/limits.py``, ``stim_math/tau_calibration.py``,
    ``stim_math/pulse_frequency_calibration.py``, ``stim_math/trig.py``

Differences from Restim are limited to input plumbing (funscript timelines
plus constants instead of Qt axes) and the documented choices: preset ranges
are authoritative, and calibration A/B/C corrections are sent directly in dB
instead of via the neutral/right fields (verified identical to Restim's
modern-interface round-trip). Sensor nodes, patterns and the position
transform are not ported: Restim's defaults disable the transform, leaving
only unit-circle normalisation, which is reproduced here.

Axis ids are the ``AxisType`` enum values from ``constants_pb2``.
"""
import math

from .config import (
    BURST_GAP_ENABLED,
    CARRIER_MAX_HZ,
    CARRIER_MIN_HZ,
    DEFAULT_CARRIER_HZ,
    DEFAULT_PULSE_FREQUENCY_HZ,
    DEFAULT_PULSE_INTERVAL_RANDOM,
    DEFAULT_PULSE_RISE_TIME_CYCLES,
    DEFAULT_PULSE_WIDTH_CYCLES,
    PULSE_FREQUENCY_ADJUSTMENT_ENABLED,
    SAFETY_MAX_CARRIER_HZ,
    SAFETY_MIN_CARRIER_HZ,
    TAU_US,
    WAVEFORM_AMPLITUDE_AMPS,
)

# AxisType values (device/focstim/constants_pb2.py)
AXIS_POSITION_ALPHA = 1
AXIS_POSITION_BETA = 2
AXIS_WAVEFORM_AMPLITUDE_AMPS = 11
AXIS_CARRIER_FREQUENCY_HZ = 20
AXIS_PULSE_WIDTH_IN_CYCLES = 21
AXIS_PULSE_RISE_TIME_CYCLES = 22
AXIS_PULSE_FREQUENCY_HZ = 23
AXIS_PULSE_INTERVAL_RANDOM_PERCENT = 24
AXIS_CALIBRATION_3_A = 33
AXIS_CALIBRATION_3_B = 34
AXIS_CALIBRATION_3_C = 35
AXIS_CALIBRATION_3_REDUCTION_IN_CENTER = 36
AXIS_CALIBRATION_4_A = 41
AXIS_CALIBRATION_4_B = 42
AXIS_CALIBRATION_4_C = 43
AXIS_CALIBRATION_4_D = 44
AXIS_CALIBRATION_4_REDUCTION_IN_CENTER = 45
AXIS_ELECTRODE_1_POWER = 50
AXIS_ELECTRODE_2_POWER = 51
AXIS_ELECTRODE_3_POWER = 52
AXIS_ELECTRODE_4_POWER = 53

# stim_math/limits.py
_PULSE_FREQUENCY_MIN = 1.0
_PULSE_FREQUENCY_MAX = 200.0
_PULSE_WIDTH_MIN = 3.0
_PULSE_WIDTH_MAX = 20.0
_PULSE_DURATION_MAX_S = 0.035
_INTERPULSE_MIN_S = 0.005
_INTERPULSE_MAX_S = 1.0


def clip(value, minimum=None, maximum=None):
    if minimum is not None and value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


# --- stim_math/tau_calibration.py -------------------------------------------

def _tau_derating_factor(max_frequency, frequency, tau_seconds):
    return (frequency * tau_seconds + 0.5) / (max_frequency * tau_seconds + 0.5)


# --- stim_math/pulse_frequency_calibration.py --------------------------------

def _normalized_intensity(pulse_frequency):
    f = clip(pulse_frequency, 0.0, 175.0)
    return 0.9115 + 0.00203 * f - 0.00000576 * f * f


def _pulse_frequency_calibration_scale(pulse_frequency):
    return _normalized_intensity(0.0) / _normalized_intensity(pulse_frequency)


# --- timeline helpers ---------------------------------------------------------

def _timeline(timelines, name):
    tl = timelines.get(name) if timelines else None
    if tl is not None and len(tl) > 0:
        return tl
    return None


def _mapped_axis(timelines, name, t, limit_min, limit_max):
    """Funscript value mapped onto [limit_min, limit_max], or None if absent."""
    tl = _timeline(timelines, name)
    if tl is None:
        return None
    return tl.interpolate_mapped(t, limit_min, limit_max)


def _preset_axis(timelines, name, t, preset_range, default_constant):
    """Preset-controlled axis: funscript mapped into the preset range if a
    script exists, otherwise the Restim default constant clipped into the
    preset range (so fixed presets stay fixed)."""
    limit_min, limit_max = preset_range
    value = _mapped_axis(timelines, name, t, limit_min, limit_max)
    if value is None:
        value = clip(default_constant, limit_min, limit_max)
    return value


def _normalised_calibration_db(values):
    """Normalise per-electrode dB corrections so the largest is 0 dB,
    matching Restim's modern calibration interface behaviour."""
    peak = max(values)
    return [v - peak for v in values]


def _apply_layout(values, layout):
    """Reorder per-electrode values by a validated layout tuple.

    Output i gets input ``layout[i] - 1`` (layout is in physical order,
    listing the content electrode feeding each physical electrode).
    Invalid layouts fall back to the identity so a hand-built config can
    never crash playback.
    """
    try:
        indexes = [int(i) - 1 for i in layout]
    except (TypeError, ValueError):
        return list(values)
    if sorted(indexes) != list(range(len(values))):
        return list(values)
    return [values[i] for i in indexes]


# 3-phase layouts cannot reorder channel values (only alpha/beta are sent
# to the device); a permutation instead rotates/reflects the (alpha, beta)
# vector. Firmware electrode A peaks at 0deg, B at 120deg, C at 240deg, so
# the six dihedral transforms below are exactly the six permutations.
# Each entry is (m00, m01, m10, m11): alpha' = m00*alpha + m01*beta, etc.
_SQRT3_OVER_2 = math.sqrt(3.0) / 2.0
_LAYOUT_3PH_TRANSFORMS = {
    (1, 2, 3): (1.0, 0.0, 0.0, 1.0),
    (1, 3, 2): (1.0, 0.0, 0.0, -1.0),
    (2, 1, 3): (-0.5, _SQRT3_OVER_2, _SQRT3_OVER_2, 0.5),
    (2, 3, 1): (-0.5, _SQRT3_OVER_2, -_SQRT3_OVER_2, -0.5),
    (3, 1, 2): (-0.5, -_SQRT3_OVER_2, _SQRT3_OVER_2, -0.5),
    (3, 2, 1): (-0.5, -_SQRT3_OVER_2, -_SQRT3_OVER_2, 0.5),
}


def _apply_layout_3ph(alpha, beta, layout):
    matrix = _LAYOUT_3PH_TRANSFORMS.get(tuple(layout)) \
        if isinstance(layout, (list, tuple)) else None
    if matrix is None:
        return alpha, beta
    return (matrix[0] * alpha + matrix[1] * beta,
            matrix[2] * alpha + matrix[3] * beta)


# --- shared pulse/volume computation ------------------------------------------

def _pulse_and_volume(t, timelines, preset, is_playing, inactivity_volume):
    """Returns (carrier_hz, pulse_frequency_hz, pulse_width_cycles,
    pulse_rise_cycles, pulse_interval_random, volume) following the exact
    order of operations of Restim's FOC algorithms."""
    # volume = master * api * inactivity * external, each clipped to 0-1.
    # Master/external are fixed at 1.0 in this add-on (no volume settings);
    # the inactivity factor carries Restim's slow-start ramp.
    api_volume = _mapped_axis(timelines, "volume", t, 0.0, 1.0)
    if api_volume is None:
        api_volume = 1.0
    volume = (clip(1.0, 0.0, 1.0) * clip(api_volume, 0.0, 1.0)
              * clip(inactivity_volume, 0.0, 1.0) * clip(1.0, 0.0, 1.0))

    maximum_frequency = clip(CARRIER_MAX_HZ, SAFETY_MIN_CARRIER_HZ, SAFETY_MAX_CARRIER_HZ)
    minimum_frequency = clip(CARRIER_MIN_HZ, SAFETY_MIN_CARRIER_HZ, SAFETY_MAX_CARRIER_HZ)
    tau = TAU_US * 1e-6

    carrier_frequency = _preset_axis(
        timelines, "frequency", t, preset.carrier, DEFAULT_CARRIER_HZ)
    carrier_frequency = clip(carrier_frequency, minimum_frequency, maximum_frequency)
    volume *= clip(_tau_derating_factor(maximum_frequency, carrier_frequency, tau), 0.0, 1.0)

    pulse_frequency = _preset_axis(
        timelines, "pulse_frequency", t, preset.pulse_frequency, DEFAULT_PULSE_FREQUENCY_HZ)
    pulse_width = _preset_axis(
        timelines, "pulse_width", t, preset.pulse_width, DEFAULT_PULSE_WIDTH_CYCLES)
    pulse_frequency = clip(pulse_frequency, _PULSE_FREQUENCY_MIN, _PULSE_FREQUENCY_MAX)
    pulse_width = clip(pulse_width, _PULSE_WIDTH_MIN, _PULSE_WIDTH_MAX)

    # Convert burst/pulse frequency exactly as Restim does.
    pulse_width_s = clip(pulse_width / carrier_frequency, None, _PULSE_DURATION_MAX_S)
    if BURST_GAP_ENABLED:
        pause_s = clip(1.0 / pulse_frequency, _INTERPULSE_MIN_S, _INTERPULSE_MAX_S)
    else:
        pause_s = clip(1.0 / pulse_frequency - pulse_width_s,
                       _INTERPULSE_MIN_S, _INTERPULSE_MAX_S)
    pulse_frequency = 1.0 / (pulse_width_s + pause_s)

    if PULSE_FREQUENCY_ADJUSTMENT_ENABLED:
        volume *= clip(_pulse_frequency_calibration_scale(pulse_frequency), 0.0, 1.0)

    pulse_rise_time = _preset_axis(
        timelines, "pulse_rise_time", t, preset.pulse_rise_time,
        DEFAULT_PULSE_RISE_TIME_CYCLES)

    pulse_interval_random = _mapped_axis(timelines, "pulse_interval_random", t, 0.0, 1.0)
    if pulse_interval_random is None:
        pulse_interval_random = DEFAULT_PULSE_INTERVAL_RANDOM

    if not is_playing:
        volume *= 0.0

    return (carrier_frequency, pulse_frequency, pulse_width,
            pulse_rise_time, pulse_interval_random, volume)


# --- public parameter dicts ----------------------------------------------------

def threephase_parameter_dict(t, timelines, config, is_playing=True, inactivity_volume=1.0):
    """Port of FOCStimThreephaseAlgorithm.parameter_dict()."""
    preset = config.preset
    (carrier_frequency, pulse_frequency, pulse_width, pulse_rise_time,
     pulse_interval_random, volume) = _pulse_and_volume(
        t, timelines, preset, is_playing, inactivity_volume)

    alpha = _mapped_axis(timelines, "alpha", t, -1.0, 1.0)
    beta = _mapped_axis(timelines, "beta", t, -1.0, 1.0)
    if alpha is None:
        alpha = 0.0
    if beta is None:
        beta = 0.0

    # ThreePhasePosition.transform_position with transform/map-to-edge
    # disabled (Restim defaults): normalise to the unit circle only.
    norm = math.sqrt(alpha * alpha + beta * beta)
    if norm > 1.0:
        alpha /= norm
        beta /= norm

    # Electrode layout: rotate/reflect the position so the firmware's
    # per-electrode output matches the content electrode routed to each
    # physical electrode. Orthogonal, so the normalised radius is kept.
    # Calibration below stays bound to the physical electrodes.
    alpha, beta = _apply_layout_3ph(alpha, beta, config.electrode_layout_3ph)

    calib = _normalised_calibration_db(
        [config.calib3.a, config.calib3.b, config.calib3.c])
    center_reduction = config.calib3.center_reduction_percent / 100.0

    return {
        AXIS_POSITION_ALPHA: alpha,
        AXIS_POSITION_BETA: beta,
        AXIS_WAVEFORM_AMPLITUDE_AMPS: volume * WAVEFORM_AMPLITUDE_AMPS,
        AXIS_CARRIER_FREQUENCY_HZ: carrier_frequency,
        AXIS_PULSE_FREQUENCY_HZ: pulse_frequency,
        AXIS_PULSE_WIDTH_IN_CYCLES: pulse_width,
        AXIS_PULSE_RISE_TIME_CYCLES: pulse_rise_time,
        AXIS_PULSE_INTERVAL_RANDOM_PERCENT: pulse_interval_random,
        AXIS_CALIBRATION_3_A: calib[0],
        AXIS_CALIBRATION_3_B: calib[1],
        AXIS_CALIBRATION_3_C: calib[2],
        AXIS_CALIBRATION_3_REDUCTION_IN_CENTER: center_reduction,
    }


def fourphase_parameter_dict(t, timelines, config, is_playing=True, inactivity_volume=1.0):
    """Port of FOCStimFourphaseAlgorithm.parameter_dict().

    Note: Restim's 4-phase algorithm returns the *unclipped* pulse width
    interpolate, unlike its 3-phase sibling. Preset ranges already lie
    within the 3-20 limits, so the clipped value used here is identical
    for all add-on inputs.
    """
    preset = config.preset
    (carrier_frequency, pulse_frequency, pulse_width, pulse_rise_time,
     pulse_interval_random, volume) = _pulse_and_volume(
        t, timelines, preset, is_playing, inactivity_volume)

    electrodes = []
    for name in ("e1", "e2", "e3", "e4"):
        value = _mapped_axis(timelines, name, t, 0.0, 1.0)
        if value is None:
            value = 0.0
        electrodes.append(clip(value, 0.0, 1.0))

    # Electrode layout: route content electrodes onto the fixed physical
    # outputs. Calibration stays bound to the physical electrodes.
    electrodes = _apply_layout(electrodes, config.electrode_layout_4ph)

    calib = _normalised_calibration_db(
        [config.calib4.a, config.calib4.b, config.calib4.c, config.calib4.d])
    center_reduction = config.calib4.center_reduction_percent / 100.0

    return {
        AXIS_ELECTRODE_1_POWER: electrodes[0],
        AXIS_ELECTRODE_2_POWER: electrodes[1],
        AXIS_ELECTRODE_3_POWER: electrodes[2],
        AXIS_ELECTRODE_4_POWER: electrodes[3],
        AXIS_WAVEFORM_AMPLITUDE_AMPS: volume * WAVEFORM_AMPLITUDE_AMPS,
        AXIS_CARRIER_FREQUENCY_HZ: carrier_frequency,
        AXIS_PULSE_FREQUENCY_HZ: pulse_frequency,
        AXIS_PULSE_WIDTH_IN_CYCLES: pulse_width,
        AXIS_PULSE_RISE_TIME_CYCLES: pulse_rise_time,
        AXIS_PULSE_INTERVAL_RANDOM_PERCENT: pulse_interval_random,
        AXIS_CALIBRATION_4_A: calib[0],
        AXIS_CALIBRATION_4_B: calib[1],
        AXIS_CALIBRATION_4_C: calib[2],
        AXIS_CALIBRATION_4_D: calib[3],
        AXIS_CALIBRATION_4_REDUCTION_IN_CENTER: center_reduction,
    }


def parameter_dict(mode, t, timelines, config, is_playing=True, inactivity_volume=1.0):
    if mode == "4ph":
        return fourphase_parameter_dict(t, timelines, config, is_playing, inactivity_volume)
    return threephase_parameter_dict(t, timelines, config, is_playing, inactivity_volume)
