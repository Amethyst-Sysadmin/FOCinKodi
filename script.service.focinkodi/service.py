"""FOC in Kodi service.

Watches video playback; when a video has Restim funscripts alongside it
(.alpha/.beta for 3-phase or .e1-.e4 for 4-phase), connects to the FOC
Stim device and streams axis values synced to the video position.
Otherwise it does nothing.

Structure follows the Howl Sync service add-on (Monitor + Player callbacks
with an event queue), with all signal processing done locally by the
stdlib-only ``focstim`` package in resources/lib.
"""
import logging
import os
import queue
import sys
import threading
import time

# Make the bundled focstim package importable (also when run unbundled).
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_LIB_DIR = os.path.join(_BASE_DIR, "resources", "lib")
if os.path.isdir(_LIB_DIR) and _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from focstim.config import (
    DEFAULT_LAYOUT_3PH_INDEX,
    DEFAULT_LAYOUT_4PH_INDEX,
    config_from_values,
    describe_playback,
)
from focstim.foc_ini import describe_overrides, load_foc_ini
from focstim.funscript import FunscriptTimeline
from focstim.session import FOCSession, PlaybackSnapshot

LOG_TAG = "FOCinKodi"


def log(msg, level=xbmc.LOGINFO):
    xbmc.log("[%s] %s" % (LOG_TAG, msg), level)


class _XbmcLogHandler(logging.Handler):
    """Forward focstim.* stdlib logging to the Kodi log."""

    _LEVELS = {
        logging.DEBUG: xbmc.LOGDEBUG,
        logging.INFO: xbmc.LOGINFO,
        logging.WARNING: xbmc.LOGWARNING,
        logging.ERROR: xbmc.LOGERROR,
        logging.CRITICAL: xbmc.LOGFATAL,
    }

    def emit(self, record):
        try:
            message = "[%s] %s" % (LOG_TAG, self.format(record))
            xbmc.log(message, self._LEVELS.get(record.levelno, xbmc.LOGINFO))
        except Exception:
            pass


def _install_log_handler():
    logger = logging.getLogger("focstim")
    if not any(isinstance(h, _XbmcLogHandler) for h in logger.handlers):
        logger.addHandler(_XbmcLogHandler())
    logger.setLevel(logging.DEBUG)
    logger.propagate = False


# ---------------------------------------------------------------------------
# Playback state (written by the service main thread, read by session thread)
# ---------------------------------------------------------------------------

#: Media-clock re-anchor threshold, in seconds (Restim MediaSource style):
#: while playing, routine position polls are only drift checks against the
#: extrapolated clock. Drift within this bound is poll jitter and is ignored
#: (sample-and-hold anchoring at poll rate would inject that jitter into the
#: funscript time at 20 Hz); drift beyond it is a real discontinuity (seek
#: missed by a callback, stall, speed change) and hard re-anchors the clock.
#: Restim uses 2.0 s against its (coarser, external-player) reports; 0.5 s
#: bounds the worst-case sync error here while staying far above any
#: plausible getTime() jitter. Every re-anchor is logged so its frequency
#: in practice can be assessed.
REANCHOR_DRIFT_SECONDS = 0.5


class PlaybackState(object):
    def __init__(self):
        self._lock = threading.Lock()
        self.file_path = None
        self.detected = None  # (mode, timelines) for the current file
        self.cursor = 0.0
        self.cursor_wall = time.monotonic()
        self.is_playing = False
        self.paused_flag = False
        self.play_started_monotonic = None
        self.generation = 0

    def reset_for_file(self, path):
        with self._lock:
            self.file_path = path
            self.detected = None
            self.cursor = 0.0
            self.cursor_wall = time.monotonic()
            self.is_playing = False
            self.paused_flag = False
            self.play_started_monotonic = None
            self.generation += 1

    def clear(self):
        with self._lock:
            self.file_path = None
            self.detected = None
            self.is_playing = False
            self.paused_flag = False
            self.play_started_monotonic = None
            self.generation += 1

    def set_position(self, position, now, force=False):
        """Offer a freshly sampled media position to the clock.

        ``now`` must be sampled immediately after ``position`` was read
        from the player, so the pair describes one instant.

        While playing, this is a drift check, not a re-anchor: the
        extrapolated position is compared with the reported one and the
        anchor is only replaced when the drift exceeds
        REANCHOR_DRIFT_SECONDS (logged), when ``force`` is set (seek),
        or whenever playback is not running (paused/first poll, where
        there is no extrapolation to protect). Returns True when the
        anchor was replaced.
        """
        position = float(position)
        drift = None
        with self._lock:
            if force or not self.is_playing:
                self.cursor = position
                self.cursor_wall = now
                reanchored = True
            else:
                extrapolated = self.cursor + max(0.0, now - self.cursor_wall)
                drift = position - extrapolated
                if abs(drift) > REANCHOR_DRIFT_SECONDS:
                    self.cursor = position
                    self.cursor_wall = now
                    reanchored = True
                else:
                    reanchored = False
        if reanchored and drift is not None:
            log("media clock drift %.3fs exceeds %.3fs - re-anchoring "
                "at %.1fs" % (drift, REANCHOR_DRIFT_SECONDS, position))
        return reanchored

    def note_playing(self, now):
        """Poll saw video playing and not paused."""
        with self._lock:
            if self.paused_flag:
                return
            self.is_playing = True
            if self.play_started_monotonic is None:
                self.play_started_monotonic = now

    def is_paused(self):
        with self._lock:
            return self.paused_flag

    def set_paused(self, paused, now, current_position=None):
        """Record paused/playing state from a callback or a poll.

        Idempotent: repeated calls with the current state are no-ops
        (in particular they do not reset the slow-start timer).
        Returns True only when the paused state actually flipped, so
        callers can log transitions once instead of per poll.
        """
        with self._lock:
            flipped = paused != self.paused_flag
            self.paused_flag = paused
            if paused:
                self.is_playing = False
                if current_position is not None:
                    self.cursor = float(current_position)
                self.cursor_wall = now
            elif flipped or not self.is_playing:
                # (Re)starting playback: begin the slow-start ramp and
                # anchor extrapolation at the current position. This
                # also covers the first poll after a file starts, where
                # paused_flag was already False.
                self.is_playing = True
                self.play_started_monotonic = now
                if current_position is not None:
                    self.cursor = float(current_position)
                self.cursor_wall = now
            return flipped

    def set_detected(self, detected):
        with self._lock:
            self.detected = detected

    def bump_generation(self):
        with self._lock:
            self.generation += 1

    def snapshot(self, now=None):
        if now is None:
            now = time.monotonic()
        with self._lock:
            if self.is_playing:
                media_time = self.cursor + max(0.0, now - self.cursor_wall)
            else:
                media_time = self.cursor
            return PlaybackSnapshot(
                media_time=media_time,
                is_playing=self.is_playing,
                play_started_monotonic=self.play_started_monotonic,
                generation=self.generation,
            )

    def current(self):
        with self._lock:
            return self.file_path, self.detected


# ---------------------------------------------------------------------------
# Funscript detection
# ---------------------------------------------------------------------------

REQUIRED_3PH = ["alpha", "beta"]
REQUIRED_4PH = ["e1", "e2", "e3", "e4"]
OPTIONAL_SUFFIXES = ["volume", "frequency", "pulse_frequency", "pulse_width",
                     "pulse_rise_time", "pulse_interval_random"]


def _read_vfs_text(path):
    with xbmcvfs.File(path, 'r') as f:
        return f.read()


def detect_funscripts(video_path, preferred_mode="3ph"):
    """Return (mode, timelines, ini_overrides) or None if no complete set.

    ``preferred_mode`` ("3ph"/"4ph") only breaks the tie when a video has
    both complete sets; a video with only one set always plays that set.

    ini_overrides is a VideoOverrides from the optional
    ``<base>.foc.ini`` next to the video, or None when absent/empty/invalid
    (an ini problem never blocks playback).
    """
    if any(video_path.startswith(proto)
           for proto in ('pvr://', 'dvd://', 'bluray://')):
        return None

    base, _ext = os.path.splitext(video_path)

    def funscript_path(suffix):
        return "%s.%s.funscript" % (base, suffix)

    def exists(suffix):
        return xbmcvfs.exists(funscript_path(suffix))

    has_4ph = all(exists(s) for s in REQUIRED_4PH)
    has_3ph = all(exists(s) for s in REQUIRED_3PH)
    if has_3ph and has_4ph:
        mode = "4ph" if preferred_mode == "4ph" else "3ph"
        required = REQUIRED_4PH if mode == "4ph" else REQUIRED_3PH
        log("video %s has both 3-phase and 4-phase funscripts; "
            "playing %s (preferred mode)" % (video_path, mode))
    elif has_4ph:
        mode, required = "4ph", REQUIRED_4PH
    elif has_3ph:
        mode, required = "3ph", REQUIRED_3PH
    else:
        present = [s for s in REQUIRED_4PH + REQUIRED_3PH if exists(s)]
        if present:
            log("incomplete funscript set for %s (found: %s), ignoring"
                % (video_path, ", ".join(present)), xbmc.LOGDEBUG)
        else:
            log("no FOC funscripts found for %s" % video_path, xbmc.LOGDEBUG)
        return None

    timelines = {}
    for suffix in required:
        path = funscript_path(suffix)
        try:
            timeline = FunscriptTimeline.from_path(path, reader=_read_vfs_text)
        except Exception as exc:
            log("failed to load %s: %s" % (path, exc), xbmc.LOGERROR)
            return None
        if len(timeline) == 0:
            log("funscript %s has no actions, ignoring video" % path, xbmc.LOGERROR)
            return None
        timelines[suffix] = timeline

    for suffix in OPTIONAL_SUFFIXES:
        if exists(suffix):
            path = funscript_path(suffix)
            try:
                timeline = FunscriptTimeline.from_path(path, reader=_read_vfs_text)
            except Exception as exc:
                log("failed to load optional funscript %s: %s (ignoring)"
                    % (path, exc), xbmc.LOGWARNING)
                continue
            if len(timeline) == 0:
                log("optional funscript %s is empty (ignoring)" % path, xbmc.LOGWARNING)
                continue
            timelines[suffix] = timeline

    # Optional per-video overrides (<base>.foc.ini), only probed once a
    # complete funscript set exists. Failures leave playback unaffected.
    ini_overrides = None
    ini_path = "%s.foc.ini" % base
    if xbmcvfs.exists(ini_path):
        try:
            parsed = load_foc_ini(ini_path, reader=_read_vfs_text)
        except Exception as exc:
            log("failed to load %s: %s (ignoring)" % (ini_path, exc),
                xbmc.LOGWARNING)
        else:
            if parsed is not None and not parsed.is_empty():
                ini_overrides = parsed
                log("loaded %s (%s)" % (ini_path, describe_overrides(parsed)))

    log("detected %s funscripts for %s (%s)"
        % (mode, video_path, ", ".join(sorted(timelines.keys()))))
    return mode, timelines, ini_overrides


# ---------------------------------------------------------------------------
# Player callbacks -> event queue (processed by the service main loop)
# ---------------------------------------------------------------------------

class FOCPlayer(xbmc.Player):
    def __init__(self, events):
        super().__init__()
        self._events = events

    def onAVStarted(self):
        try:
            path = self.getPlayingFile()
        except Exception:
            path = None
        self._events.put(("started", path))

    def onPlayBackStopped(self):
        self._events.put(("stopped", None))

    def onPlayBackEnded(self):
        self._events.put(("stopped", None))

    def onPlayBackPaused(self):
        self._events.put(("paused", True))

    def onPlayBackResumed(self):
        self._events.put(("paused", False))

    def onPlayBackSeek(self, time, seekOffset):
        self._events.put(("seek", None))

    def onPlayBackSeekChapter(self, chapter):
        self._events.put(("seek", None))


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class FOCService(xbmc.Monitor):
    def __init__(self):
        super().__init__()
        self._events = queue.Queue()
        self.player = FOCPlayer(self._events)
        self.state = PlaybackState()
        self.config = self._load_config()
        self.session = None
        self._notified_session = None
        self._settings_changed = threading.Event()
        self._last_poll = 0.0
        log("Service started")

    # -- settings -------------------------------------------------------------

    def _load_config(self):
        addon = xbmcaddon.Addon()
        values = {}
        values["enabled"] = self._get_bool(addon, "enabled", True)
        values["ip_address"] = addon.getSettingString("ip_address")
        values["preset"] = self._get_int(addon, "preset", 0)
        values["preferred_mode"] = self._get_int(addon, "preferred_mode", 0)
        values["sync_offset_ms"] = self._get_int(addon, "sync_offset_ms", 0)
        for key in ("calib3_a", "calib3_b", "calib3_c"):
            values[key] = self._get_float(addon, key, 0.0)
        values["calib3_center_pct"] = self._get_int(addon, "calib3_center_pct", 13)
        values["electrode_layout_3ph"] = self._get_int(
            addon, "electrode_layout_3ph", DEFAULT_LAYOUT_3PH_INDEX)
        for key in ("calib4_a", "calib4_b", "calib4_c", "calib4_d"):
            values[key] = self._get_float(addon, key, 0.0)
        values["calib4_center_pct"] = self._get_int(addon, "calib4_center_pct", 7)
        values["electrode_layout_4ph"] = self._get_int(
            addon, "electrode_layout_4ph", DEFAULT_LAYOUT_4PH_INDEX)
        return config_from_values(values)

    @staticmethod
    def _get_bool(addon, key, default):
        try:
            getter = getattr(addon, "getSettingBool", None)
            if getter is not None:
                return getter(key)
        except Exception:
            pass
        try:
            return addon.getSettingString(key)
        except Exception:
            return default

    @staticmethod
    def _get_int(addon, key, default):
        try:
            getter = getattr(addon, "getSettingInt", None)
            if getter is not None:
                return getter(key)
        except Exception:
            pass
        try:
            return addon.getSettingString(key)
        except Exception:
            return default

    @staticmethod
    def _get_float(addon, key, default):
        try:
            getter = getattr(addon, "getSettingNumber", None)
            if getter is not None:
                return getter(key)
        except Exception:
            pass
        try:
            return addon.getSettingString(key)
        except Exception:
            return default

    def onSettingsChanged(self):
        # Kodi may invoke this on the Monitor thread; defer the work
        # (potential session restart) to the main loop.
        self._settings_changed.set()

    def _process_settings_changed(self):
        old = self.config
        new = self._load_config()
        self.config = new
        if new == old:
            return
        log("settings changed: enabled=%s ip=%s preset=%d preferred_mode=%s "
            "layout3=%s layout4=%s"
            % (new.enabled, new.ip_address, new.preset_index,
               new.preferred_mode,
               ",".join(str(v) for v in new.electrode_layout_3ph),
               ",".join(str(v) for v in new.electrode_layout_4ph)))

        if not new.enabled:
            self._stop_session()
            return

        file_path, detected = self.state.current()
        if detected is None or file_path is None:
            return
        running = self.session is not None and self.session.is_alive()
        if running:
            if new.ip_address != old.ip_address:
                log("IP address changed, restarting FOC session")
                self._stop_session()
                self._start_session()
        else:
            # Session not running (disabled at playback start, no IP set,
            # or it failed earlier): settings may have fixed the cause.
            self.session = None
            self._start_session()

    # -- session management -----------------------------------------------------

    def _notify(self, message, icon=None, time_ms=5000):
        try:
            xbmcgui.Dialog().notification(
                "FOC in Kodi", message,
                xbmcgui.NOTIFICATION_WARNING if icon is None else icon,
                time_ms)
        except Exception:
            pass

    def _start_session(self):
        file_path, detected = self.state.current()
        if detected is None or file_path is None:
            return
        if not self.config.enabled:
            return
        if not self.config.ip_address:
            log("no FOC Stim IP address configured", xbmc.LOGWARNING)
            self._notify("Set the FOC Stim IP address in the add-on settings")
            return

        mode, timelines, ini_overrides = detected

        def config_provider(overrides=ini_overrides):
            # Per-tick merge of the current global settings with this
            # file's .foc.ini overrides (captured per session, so a file
            # change can never leak overrides into a stopping session).
            if overrides is None:
                return self.config
            return self.config.with_video_overrides(overrides)

        # Effective settings snapshot for the start-of-playback info toast
        # (and log): global settings merged with this file's .foc.ini, as
        # the session will see them. The session thread connects to the
        # device asynchronously, so this intentionally precedes any
        # connection result; a failed connect follows up with the existing
        # session-error notification.
        summary = describe_playback(mode, config_provider())
        self.session = FOCSession(
            self.config.ip_address,
            mode,
            timelines,
            config_provider=config_provider,
            playback_provider=self.state.snapshot,
        )
        log("starting FOC session for %s (%s, device %s): %s"
            % (file_path, mode, self.config.ip_address, summary))
        self.session.start()
        self._notify(summary, icon=xbmcgui.NOTIFICATION_INFO, time_ms=8000)

    def _stop_session(self):
        session = self.session
        self.session = None
        if session is not None:
            session.stop(timeout=3.0)

    def _check_session_health(self):
        session = self.session
        if session is None or session.is_alive():
            return
        self.session = None
        if session is self._notified_session:
            return
        self._notified_session = session
        if session.error_message:
            log("FOC session ended: %s" % session.error_message, xbmc.LOGERROR)
            self._notify(session.error_message)
        else:
            log("FOC session ended", xbmc.LOGWARNING)

    # -- playback events (main loop) --------------------------------------------

    def _handle_started(self, path):
        self._stop_session()
        self.state.reset_for_file(path)
        if not path:
            return
        if not self.config.enabled:
            log("add-on disabled, ignoring %s" % path, xbmc.LOGDEBUG)
            return
        detected = detect_funscripts(
            path, preferred_mode=self.config.preferred_mode)
        if detected is None:
            return
        self.state.set_detected(detected)
        self._start_session()

    def _handle_stopped(self):
        self._stop_session()
        self.state.clear()

    def _handle_seek(self):
        self.state.bump_generation()
        try:
            if not self.player.isPlayingVideo():
                return
            # Sample first, timestamp immediately after: the pair must
            # describe one instant. A seek is a hard anchor (force),
            # bypassing the drift check in set_position.
            position = float(self.player.getTime())
            now = time.monotonic()
        except Exception:
            return
        self.state.set_position(position, now, force=True)

    def _apply_paused(self, paused, now, current_position=None):
        """Apply a paused/playing observation; log actual transitions once."""
        if not self.state.set_paused(paused, now,
                                     current_position=current_position):
            return
        media_time = self.state.snapshot(now).media_time
        if paused:
            log("video paused at %.1fs - silencing FOC output (signal held)"
                % media_time)
        else:
            log("video resumed at %.1fs - restarting FOC output" % media_time)

    def _set_paused_from_event(self, paused):
        position = None
        try:
            if self.player.isPlayingVideo():
                position = self.player.getTime()
        except Exception:
            position = None
        # Timestamp after sampling, so (position, now) describe one
        # instant (see PlaybackState.set_position).
        now = time.monotonic()
        self._apply_paused(paused, now, current_position=position)

    def _process_events(self):
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                return
            try:
                if kind == "started":
                    self._handle_started(payload)
                elif kind == "stopped":
                    self._handle_stopped()
                elif kind == "paused":
                    self._set_paused_from_event(bool(payload))
                elif kind == "seek":
                    self._handle_seek()
            except Exception as exc:
                log("error handling %s event: %s" % (kind, exc), xbmc.LOGERROR)

    # -- polling -----------------------------------------------------------------

    def _poll_player(self):
        entry_now = time.monotonic()
        if entry_now - self._last_poll < 0.05:
            return
        self._last_poll = entry_now
        try:
            if not self.player.isPlayingVideo():
                return
            # Sample first, timestamp immediately after: the pair must
            # describe one instant. (Previously the timestamp was taken
            # before getTime(), so variable API latency became anchor
            # jitter.) While playing, set_position treats the sample as
            # a drift check against the extrapolated clock rather than
            # an unconditional re-anchor (Restim MediaSource style), so
            # poll-rate jitter no longer steps the media time.
            position = float(self.player.getTime())
            now = time.monotonic()
        except Exception:
            return

        self.state.set_position(position, now)

        # Player.Paused is a boolean condition, not a string infolabel:
        # getInfoLabel("Player.Paused") returns "" in real Kodi, whereas
        # getCondVisibility returns the actual paused state. Treating a
        # failed query as "unknown" (None) preserves the callback state.
        paused = None
        try:
            paused = bool(xbmc.getCondVisibility("Player.Paused"))
        except Exception:
            paused = None
        if paused is not None:
            self._apply_paused(paused, now, current_position=position)
            if not paused:
                self.state.note_playing(now)
        elif not self.state.is_paused():
            self.state.note_playing(now)

    # -- main loop -----------------------------------------------------------------

    def run(self):
        while not self.abortRequested():
            self._process_events()
            if self._settings_changed.is_set():
                self._settings_changed.clear()
                try:
                    self._process_settings_changed()
                except Exception:
                    log("error applying changed settings", xbmc.LOGERROR)
            self._poll_player()
            self._check_session_health()
            if self.waitForAbort(0.05):
                break
        self._stop_session()
        log("Service stopped")


if __name__ == '__main__':
    _install_log_handler()
    FOCService().run()
