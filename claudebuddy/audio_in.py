"""Microphone recording for push-to-talk (16 kHz mono float32), with live level for the waveform."""
from __future__ import annotations

import contextlib
import logging
import sys
import threading
import time

import numpy as np
import sounddevice as sd

from . import audio_devices

log = logging.getLogger(__name__)
RATE = 16000
BLOCK_S = 0.03
MIN_TAIL_S = 0.08           # always listen this long after the key is released (sound reaches us late)
QUIET_S = 0.2               # this much silence means the last word is over (gaps inside words are shorter)
VIRTUAL = ("steam streaming", "virtual desktop", "vb-audio", "cable output", "voicemeeter", "vdvad",
           "sound mapper", "primary sound capture", "stereo mix", "wave)", "nvidia broadcast")


def _hostapi_name(dev) -> str:
    try:
        return sd.query_hostapis()[dev["hostapi"]]["name"]
    except Exception:  # noqa: BLE001
        return ""


def list_mics() -> list[str]:
    """Unique real-looking input device names (WASAPI preferred)."""
    with audio_devices.using():         # (no reload under our feet)
        inputs = [d for d in sd.query_devices() if d["max_input_channels"] > 0]
        names = [d["name"] for d in inputs if "WASAPI" in _hostapi_name(d)] or [d["name"] for d in inputs]
    return list(dict.fromkeys(names))


def is_virtual(name: str) -> bool:
    n = name.lower()
    return any(v in n for v in VIRTUAL)


def pick_device(preferred: str = "") -> int | None:
    """Device index: the user's choice, else Windows' default unless it's a virtual mic, else a real one."""
    devs = list(sd.query_devices())
    inputs = [(i, d) for i, d in enumerate(devs) if d["max_input_channels"] > 0]
    wasapi = [(i, d) for i, d in inputs if "WASAPI" in _hostapi_name(d)]
    pool = wasapi or inputs
    if preferred:
        for i, d in pool:
            if d["name"] == preferred or preferred.lower() in d["name"].lower():
                return i
    try:
        default_in = sd.default.device[0]
        dname = devs[default_in]["name"] if default_in is not None and default_in >= 0 else ""
    except Exception:  # noqa: BLE001
        dname = ""
    if dname and not is_virtual(dname):
        for i, d in pool:
            if d["name"].lower().startswith(dname.lower()[:20]) or dname.lower().startswith(d["name"].lower()[:20]):
                return i
    for i, d in pool:
        if not is_virtual(d["name"]):
            return i
    return pool[0][0] if pool else None


def resample(x: np.ndarray, src: int, dst: int = RATE) -> np.ndarray:
    if src == dst or len(x) == 0:
        return x.astype(np.float32)
    n = int(round(len(x) * dst / src))
    t_src = np.linspace(0, 1, len(x), endpoint=False)
    t_dst = np.linspace(0, 1, n, endpoint=False)
    return np.interp(t_dst, t_src, x).astype(np.float32)


def trailing_silence(rms, block_s: float = BLOCK_S) -> float:
    """Seconds of silence at the end of a recording, from the loudness of its blocks. 0 when it can't tell
    (too short, or the background is too loud), so the caller then waits the whole tail."""
    a = np.asarray(rms, dtype=np.float32)
    if len(a) * block_s < 0.5:
        return 0.0
    floor, speech = np.percentile(a, (10, 90))
    loud = np.flatnonzero(a > min(0.06 * speech, max(0.0005, 2.5 * floor)))
    return (len(a) - (int(loud[-1]) + 1 if len(loud) else 0)) * block_s


class _Take:
    """One recording. Each has its own state, so a quick second press can't mix with the one being finished."""

    def __init__(self):
        self.stream: sd.InputStream | None = None
        self.frames: list[np.ndarray] = []
        self.rms: list[float] = []
        self.rate = RATE
        self.done = False           # takes no more sound; whoever holds the stream closes it
        self.stopping = False       # stop() is finishing it
        self.cancelled = False
        self.hurry = threading.Event()      # don't wait for the rest of the tail
        self.t0 = time.monotonic()
        self.first_ms = 0           # from the key press to the first sound


class Recorder:
    """start(), stop() and cancel() may come from different threads, in any order.

    Opening a Bluetooth mic can take over a second, so call start() on a worker thread: take = arm() right when
    the key goes down, then start(name, take) on the worker. A stop() or cancel() in between wins: the mic is
    then closed as soon as it opens (or never opened), and start() returns False with an empty .error.
    """

    def __init__(self):
        self.level = 0.0          # 0..1, smoothed, for the waveform
        self.device_name = ""
        self.error = ""
        self.lost = False         # the mic disappeared (unplugged) while recording
        self.late = False         # the key was released before the mic had opened (nothing was recorded)
        self._lock = threading.Lock()
        self._take: _Take | None = None

    @property
    def stream(self):
        t = self._take
        return t.stream if t is not None else None

    def arm(self) -> _Take:
        """Begin a new recording (quick, any thread); pass the result to start()."""
        take = _Take()
        with self._lock:
            old, self._take = self._take, take
            if old is not None:
                old.hurry.set()             # being stopped: keep its words, but finish now
                if not old.stopping:
                    old.done = old.cancelled = True
        if old is not None and not old.stopping:
            self._close(old)
        self.level = 0.0
        self.error = ""
        self.lost = self.late = False
        return take

    def start(self, preferred: str = "", take: _Take | None = None) -> bool:
        take = take or self.arm()
        err = None
        for attempt in range(2):
            if take.done:
                return False
            if attempt:
                # The device list may be stale (a mic unplugged or added without a notification): reload it.
                audio_devices.refresh(force=True, wait=0.4)
            try:
                if self._open(take, preferred):
                    return True
                err = None
            except Exception as e:  # noqa: BLE001
                err = e
                log.warning("mic open failed (try %d): %s", attempt + 1, e)
        if take.done:
            return False
        if err is None:
            self.error = "No microphone found. Plug one in, or pick one in Settings."
        elif sys.platform == "win32":
            self.error = ("Couldn't open the microphone. Check Windows Settings > Privacy > Microphone "
                          f"('Let desktop apps access your microphone'). ({err})")
        else:
            self.error = f"Couldn't open the microphone. Check your sound settings. ({err})"
        return False

    def _open(self, take: _Take, preferred: str) -> bool:
        # Devices changed? Give the voice we just interrupted a moment to let go, so the list can be reloaded.
        audio_devices.stream_opened(wait=0.4)
        stream = None
        try:
            idx = pick_device(preferred)
            if idx is None or take.done:
                audio_devices.stream_closed()
                return False
            dev = sd.query_devices(idx)
            name = dev["name"]
            take.rate = int(dev["default_samplerate"]) or 48000
            stream = sd.InputStream(device=idx, samplerate=take.rate, channels=1, dtype="float32",
                                    blocksize=int(take.rate * BLOCK_S),
                                    callback=lambda data, frames, t, status: self._cb(take, data))
            if not take.done:
                stream.start()
        except Exception:
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
            audio_devices.stream_closed()
            raise
        with self._lock:
            take.stream = stream
            late = take.done
        if late:                            # released or cancelled while it was opening
            self._close(take)
            return False
        if preferred and preferred.lower() not in name.lower():
            log.info("chosen mic %r isn't connected; using %s", preferred, name)
        self.device_name = name
        log.info("mic open: %s @ %d Hz in %.0f ms", name, take.rate, (time.monotonic() - take.t0) * 1000)
        return True

    def _cb(self, take: _Take, indata):
        x = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        with self._lock:
            if take.done:
                return
            if not take.frames:
                take.first_ms = (time.monotonic() - take.t0) * 1000
            take.frames.append(x)
            take.rms.append(rms)
        if take is self._take:
            self.level = self.level * 0.6 + min(1.0, rms * 12) * 0.4

    def stop(self, tail: float = 0.25) -> np.ndarray:
        """Keep recording a short tail so the last word isn't cut, then return 16 kHz audio. The tail (at most
        `tail` seconds) ends early once the last word is clearly over."""
        with self._lock:
            take = self._take
            if take is None or take.stopping:
                return np.zeros(0, np.float32)
            take.stopping = True
            if take.stream is None:         # still opening (start() then closes it), or it failed to open
                take.done = True
                self._take = None
                self.late = not self.error
                return np.zeros(0, np.float32)
        t0 = time.monotonic()
        if tail > 0:
            self._wait_tail(take, tail)
        waited = time.monotonic() - t0
        with self._lock:
            take.done = True
            s, frames, take.frames = take.stream, take.frames, []
        if s is not None:
            try:
                self.lost = not s.active
            except Exception:  # noqa: BLE001
                self.lost = True
            if self.lost:
                log.warning("mic stopped while recording (unplugged?)")
                audio_devices.mark_dirty()
        self._close(take)
        with self._lock:
            if self._take is take:
                self._take = None
                self.level = 0.0
        if take.cancelled or not frames:
            return np.zeros(0, np.float32)
        audio = resample(np.concatenate(frames), take.rate)
        log.info("recorded %.1f s (first sound after %.0f ms, tail %.0f ms)", len(audio) / RATE, take.first_ms,
                 waited * 1000)
        return audio

    def _wait_tail(self, take: _Take, tail: float):
        t0 = time.monotonic()
        while (left := t0 + tail - time.monotonic()) > 0:
            if take.done or take.hurry.wait(min(left, 0.01)):
                return
            if time.monotonic() - t0 >= min(MIN_TAIL_S, tail) and trailing_silence(take.rms) >= QUIET_S:
                return

    def _close(self, take: _Take):
        with self._lock:
            s, take.stream = take.stream, None
        if s is None:
            return
        for f in (s.stop, s.close):
            with contextlib.suppress(Exception):
                f()
        audio_devices.stream_closed()

    def cancel(self):
        """Close the mic and forget what it heard."""
        with self._lock:
            take, self._take = self._take, None
            if take is not None:
                take.done = take.cancelled = True
                take.hurry.set()
                take.frames = []
        self.level = 0.0
        if take is not None:
            self._close(take)

    stop_now = cancel
