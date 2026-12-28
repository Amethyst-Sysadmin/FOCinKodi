#!/usr/bin/env python3
"""Generate FOC Stim calibration funscripts for FOC in Kodi.

Writes a set of funscripts that loop a single-electrode-at-a-time pattern:
every 500 ms the maximum intensity jumps to the next electrode (with minimum
intensity elsewhere), for the requested duration. Constant auxiliary scripts
fix volume at 90% and carrier frequency / pulse frequency / pulse width /
pulse rise time at pos 50, which the add-on maps to the middle of whichever
preset range the user has selected.

Notes on the pattern values (derived from the FOC-Stim firmware):

- 3-phase: the firmware interpolator in
  ``FOC-Stim/src/signals/threephase_math.cpp`` maps the unit-circle corners
  at 0/+120/-120 degrees to electrode triples (1,.5,.5), (.5,1,.5),
  (.5,.5,1) -- one electrode maximum, the other two sharing the return at
  minimum. Those corners are (alpha, beta) = (1,0), (-.5,.866), (-.5,-.866),
  i.e. funscript pos (100,50), (25,93), (25,7).
- 4-phase: the firmware's ``fourphase_constrain_coordinates`` maps
  (1,0,0,0) to (1,1/3,1/3,1/3) etc., defined in ``fourphase_math.cpp``
  (``PointCoords``) as maximum on one electrode, minimum on the rest.

Because the add-on linearly interpolates between actions, a single action
per boundary would sweep over the full 500 ms. Instead each boundary emits
a hold action 20 ms before the boundary plus the new value at the boundary,
giving a ~480 ms dwell and a quick transition (the firmware also ramps axis
moves over 30 ms, so a shorter scripted transition would gain little).

Usage:
    python3 generate_calibration_funscripts.py [--phase {3,4}]
        [--duration-minutes FLOAT | --duration-seconds FLOAT]
        [--output-dir DIR]

Defaults: 3-phase, 10 minutes, current directory. Play the generated
scripts by placing a video with the same basename next to them, e.g.
``FOC_Calibration_3_Phase.mp4`` alongside
``FOC_Calibration_3_Phase.alpha.funscript``.
"""
import argparse
import json
import math
import sys
from pathlib import Path

STEP_MS = 500
TRANSITION_MS = 20

# Electrode step patterns: list of steps, each a {axis suffix: funscript pos}.
# 3-phase corners (alpha, beta) at 0/+120/-120 degrees.
PATTERNS_3PH = [
    {"alpha": 100, "beta": 50},   # A: (1, 0)
    {"alpha": 25, "beta": 93},    # B: (-0.5, +0.866)
    {"alpha": 25, "beta": 7},     # C: (-0.5, -0.866)
]

PATTERNS_4PH = [
    {"e1": 100, "e2": 0, "e3": 0, "e4": 0},
    {"e1": 0, "e2": 100, "e3": 0, "e4": 0},
    {"e1": 0, "e2": 0, "e3": 100, "e4": 0},
    {"e1": 0, "e2": 0, "e3": 0, "e4": 100},
]

PHASE_CONFIG = {
    3: ("FOC_Calibration_3_Phase", PATTERNS_3PH),
    4: ("FOC_Calibration_4_Phase", PATTERNS_4PH),
}

# Constant auxiliary axes: (suffix, funscript pos). Pos 50 maps to the
# midpoint of the user-selected preset range in the add-on.
CONSTANT_AXES = [
    ("volume", 90),
    ("frequency", 50),
    ("pulse_frequency", 50),
    ("pulse_width", 50),
    ("pulse_rise_time", 50),
]


def build_step_actions(values, duration_ms, step_ms=STEP_MS,
                       transition_ms=TRANSITION_MS):
    """Actions for one electrode axis cycling through ``values`` (pos ints).

    Holds each value for one step, switching at each step boundary via a
    hold action ``transition_ms`` before the boundary and the new value at
    the boundary. A final hold action at exactly ``duration_ms`` ensures the
    timeline spans the full duration (also when duration is not a multiple
    of the step or cycle length).
    """
    if duration_ms <= 0:
        raise ValueError("duration_ms must be positive")
    if not values:
        raise ValueError("values must not be empty")
    if transition_ms < 0 or transition_ms >= step_ms:
        raise ValueError("transition_ms must be in [0, step_ms)")

    actions = []

    def emit(at, pos):
        if actions and at <= actions[-1]["at"]:
            raise ValueError("action times must be strictly increasing")
        actions.append({"at": int(at), "pos": int(pos)})

    num_steps = -(-duration_ms // step_ms)  # ceil
    for k in range(num_steps):
        start = k * step_ms
        value = values[k % len(values)]
        if k == 0:
            emit(0, value)
        else:
            emit(start - transition_ms, values[(k - 1) % len(values)])
            emit(start, value)
    if actions[-1]["at"] < duration_ms:
        emit(duration_ms, values[(num_steps - 1) % len(values)])
    return actions


def build_constant_actions(pos, duration_ms):
    """Two actions holding ``pos`` constant from 0 to ``duration_ms``."""
    if duration_ms <= 0:
        raise ValueError("duration_ms must be positive")
    return [{"at": 0, "pos": int(pos)}, {"at": int(duration_ms), "pos": int(pos)}]


def build_axis_actions(phase, duration_ms):
    """Return {suffix: actions} for all funscripts of the given phase."""
    if phase not in PHASE_CONFIG:
        raise ValueError("phase must be 3 or 4")
    _basename, pattern = PHASE_CONFIG[phase]
    axes = sorted(pattern[0].keys())
    result = {}
    for suffix in axes:
        values = [step[suffix] for step in pattern]
        result[suffix] = build_step_actions(values, duration_ms)
    for suffix, pos in CONSTANT_AXES:
        result[suffix] = build_constant_actions(pos, duration_ms)
    return result


def _write_funscript(path, actions):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"actions": actions}, f, indent=2)
        f.write("\n")


def generate_files(phase, duration_ms, output_dir):
    """Write the calibration funscripts for ``phase``; return list of Paths."""
    basename, _pattern = PHASE_CONFIG[phase]
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for suffix, actions in sorted(build_axis_actions(phase, duration_ms).items()):
        path = output_dir / ("%s.%s.funscript" % (basename, suffix))
        _write_funscript(path, actions)
        written.append(path)
    return written


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Generate FOC Stim calibration funscripts (single-"
                    "electrode jump pattern, looping for the full duration).")
    parser.add_argument("--phase", type=int, choices=[3, 4], default=3,
                        help="3-phase or 4-phase funscripts (default: 3)")
    parser.add_argument("--duration-minutes", type=float, default=None,
                        metavar="MINUTES",
                        help="duration in minutes (default: 10; "
                             "ignored if --duration-seconds is given)")
    parser.add_argument("--duration-seconds", type=float, default=None,
                        metavar="SECONDS",
                        help="duration in seconds (overrides "
                             "--duration-minutes)")
    parser.add_argument("--output-dir", type=Path, default=Path("."),
                        help="directory to write funscripts into "
                             "(default: current directory)")
    args = parser.parse_args(argv)

    if args.duration_seconds is not None:
        total_seconds = args.duration_seconds
    elif args.duration_minutes is not None:
        total_seconds = args.duration_minutes * 60.0
    else:
        total_seconds = 10 * 60.0

    if not math.isfinite(total_seconds) or total_seconds <= 0:
        parser.error("duration must be a positive number")
    duration_ms = int(round(total_seconds * 1000.0))
    if duration_ms < 1:
        parser.error("duration must be at least 1 ms")
    args.duration_ms = duration_ms
    return args


def main(argv=None):
    args = _parse_args(argv)
    basename, _pattern = PHASE_CONFIG[args.phase]
    written = generate_files(args.phase, args.duration_ms, args.output_dir)
    for path in written:
        print("wrote %s" % path)
    print("%d-phase calibration scripts (%d ms) written to %s"
          % (args.phase, args.duration_ms, args.output_dir))
    print("To use: put a video named %s.<extension> in the same folder "
          "(longer than the scripts, or loop it)." % basename)
    return 0


if __name__ == "__main__":
    sys.exit(main())
