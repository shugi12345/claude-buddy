"""Microphone recording for push-to-talk (16 kHz mono float32), with live level for the waveform."""
from __future__ import annotations

import logging
import sys
import threading
import time

import numpy as np
import sounddevice as sd

from . import audio_devices

log = logging.getLogger(__name__)
RATE = 16000
VIRTUAL = ("steam streaming", "virtual desktop", "vb-audio", "cable output", "voicemeeter", "vdvad",
           "sound mapper", "primary sound capture", "stereo mix", "wave)", "nvidia broadcast")


def _hostapi_name(dev) -> str:
    try:
        return sd.query_hostapis()[dev["hostapi"]]["name"]
    except Exception:  # noqa: BLE001
        return ""


def list_mics() -> list[str]:
    """Unique real-looking input device names (WASAPI preferred)."""
    names = []
    for d in sd.query_devices():
        if d["max_input_channels"] > 0 and "WASAPI" in _hostapi_name(d):
            names.append(d["name"])
    if not names:
        names = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]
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


class Recorder:
    def __init__(self):
        self.stream: sd.InputStream | None = None
        self.frames: list[np.ndarray] = []
        self.level = 0.0          # 0..1, smoothed, for the waveform
        self.rate = RATE
        self.device_name = ""
        self._lock = threading.Lock()
        self.error = ""
        self.lost = False         # the mic disappeared (unplugged) while recording

    def start(self, preferred: str = "") -> bool:
        self.stop_now()
        self.frames = []
        self.level = 0.0
        self.error = ""
        self.lost = False
        err = None
        for attempt in range(2):
            if attempt:
                # The device list may be stale (a mic unplugged or added without a notification): reload it.
                audio_devices.refresh(force=True)
            try:
                if self._open(preferred):
                    return True
                err = None
            except Exception as e:  # noqa: BLE001
                err = e
                log.warning("mic open failed (try %d): %s", attempt + 1, e)
        if err is None:
            self.error = "No microphone found. Plug one in, or pick one in Settings."
        elif sys.platform == "win32":
            self.error = ("Couldn't open the microphone. Check Windows Settings > Privacy > Microphone "
                          f"('Let desktop apps access your microphone'). ({err})")
        else:
            self.error = f"Couldn't open the microphone. Check your sound settings. ({err})"
        return False

    def _open(self, preferred: str) -> bool:
        audio_devices.stream_opened()
        try:
            idx = pick_device(preferred)
            if idx is None:
                audio_devices.stream_closed()
                return False
            dev = sd.query_devices(idx)
            name = dev["name"]
            self.rate = int(dev["default_samplerate"]) or 48000
            stream = sd.InputStream(device=idx, samplerate=self.rate, channels=1, dtype="float32",
                                    blocksize=int(self.rate * 0.03), callback=self._cb)
            stream.start()
        except Exception:
            audio_devices.stream_closed()
            raise
        if preferred and preferred.lower() not in name.lower():
            log.info("chosen mic %r isn't connected; using %s", preferred, name)
        self.stream = stream
        self.device_name = name
        log.info("mic open: %s @ %d Hz", name, self.rate)
        return True

    def _cb(self, indata, frames, t, status):
        x = indata[:, 0].copy()
        with self._lock:
            self.frames.append(x)
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        lvl = min(1.0, rms * 12)
        self.level = self.level * 0.6 + lvl * 0.4

    def stop(self, tail: float = 0.25) -> np.ndarray:
        """Keep recording a short tail so the last word isn't cut, then return 16 kHz audio."""
        if self.stream is not None and tail > 0:
            time.sleep(tail)
        s = self.stream
        if s is not None:
            try:
                self.lost = not s.active
            except Exception:  # noqa: BLE001
                self.lost = True
            if self.lost:
                log.warning("mic stopped while recording (unplugged?)")
                audio_devices.mark_dirty()
        self.stop_now()
        with self._lock:
            audio = np.concatenate(self.frames) if self.frames else np.zeros(0, np.float32)
            self.frames = []
        self.level = 0.0
        return resample(audio, self.rate)

    def stop_now(self):
        s, self.stream = self.stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:  # noqa: BLE001
                pass
            audio_devices.stream_closed()

    def cancel(self):
        self.stop_now()
        with self._lock:
            self.frames = []
        self.level = 0.0
