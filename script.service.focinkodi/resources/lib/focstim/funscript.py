"""Funscript loading and interpolation.

Adapted from Restim's ``funscript/funscript.py`` (MIT licence): actions are
``at`` in milliseconds and ``pos`` in 0-100, converted to seconds and 0-1.
Interpolation reproduces ``numpy.interp`` semantics (linear between actions,
clamped to the first/last value outside the range) using ``bisect``, so no
numpy is required in Kodi.

Values are stored *raw* (0-1); axis range mapping
(``clip(pos, 0, 1) * (max-min) + min``, as in Restim's algorithm factory) is
applied at query time, which lets presets change live without reloading.
"""
import bisect
import json
import logging
import time
from array import array

logger = logging.getLogger("focstim.funscript")


def _default_reader(path):
    """Read a text file, preferring Kodi's VFS (handles smb://, nfs://...)."""
    try:
        import xbmcvfs
        with xbmcvfs.File(path, 'r') as f:
            return f.read()
    except Exception:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()


class FunscriptTimeline(object):
    """A sorted series of (time_seconds, value_0_to_1) with linear interp."""

    def __init__(self, times, values):
        # Compact C arrays of doubles: same values as lists of floats, but
        # ~16 bytes/action instead of ~64, which matters for the very
        # large funscripts some videos ship with.
        self.times = array('d', times)
        self.values = array('d', values)

    def __len__(self):
        return len(self.times)

    def __bool__(self):
        return len(self.times) > 0

    @classmethod
    def from_actions(cls, actions):
        """Build from raw funscript action dicts (Restim-compatible parsing).

        ``actions`` is the list from the parsed JSON. Like Restim, a
        malformed action raises rather than being skipped.
        """
        actions = actions or []
        times = [a['at'] / 1000.0 for a in actions]
        values = [a['pos'] * 0.01 for a in actions]
        # Restim assumes sorted input; reorder defensively if needed
        # (stable for duplicate timestamps). Checking with sorted() is
        # O(n) for the sorted files seen in practice, so this is cheap.
        if times != sorted(times):
            order = sorted(range(len(times)), key=times.__getitem__)
            times = [times[i] for i in order]
            values = [values[i] for i in order]
        return cls(times, values)

    @classmethod
    def from_json_text(cls, text):
        js = json.loads(text)
        return cls.from_actions(js.get('actions', []))

    @classmethod
    def from_path(cls, path, reader=None):
        start = time.time()
        text = (reader or _default_reader)(path)
        timeline = cls.from_json_text(text)
        logger.info("imported %s (%d actions) in %.3f seconds",
                    path, len(timeline), time.time() - start)
        return timeline

    def interpolate(self, timestamp):
        """Linear interpolation matching numpy.interp (ends clamped)."""
        times = self.times
        values = self.values
        n = len(times)
        if n == 0:
            raise ValueError("cannot interpolate an empty timeline")
        if n == 1 or timestamp <= times[0]:
            return values[0]
        if timestamp >= times[-1]:
            return values[-1]
        idx = bisect.bisect_right(times, timestamp) - 1
        if idx < 0:
            return values[0]
        if idx >= n - 1:
            return values[-1]
        x0 = times[idx]
        x1 = times[idx + 1]
        y0 = values[idx]
        y1 = values[idx + 1]
        if x1 <= x0:
            return y1
        return y0 + (y1 - y0) * (timestamp - x0) / (x1 - x0)

    def interpolate_mapped(self, timestamp, limit_min, limit_max):
        """Interpolate, clip to 0-1, then map onto [limit_min, limit_max]."""
        pos = self.interpolate(timestamp)
        if pos < 0.0:
            pos = 0.0
        elif pos > 1.0:
            pos = 1.0
        return pos * (limit_max - limit_min) + limit_min
