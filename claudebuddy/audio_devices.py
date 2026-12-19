"""Keeps the microphone and speaker lists current while Buddy runs.

PortAudio (behind sounddevice) reads the device list once, when it starts: a headset plugged in later, or a
new default speaker picked in the system settings, stays invisible until it restarts. Qt tells us when
devices change (QMediaDevices, on Windows and Linux); we then restart PortAudio at the next moment no
stream is open, so the next time Buddy listens or talks it uses the current devices.
"""
from __future__ import annotations

import contextlib
import logging
import threading

import sounddevice as sd
from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger(__name__)

_lock = threading.RLock()
_active = 0                 # open PortAudio streams
_dirty = False


def mark_dirty() -> None:
    global _dirty
    _dirty = True


def refresh(force: bool = False) -> bool:
    """Restart PortAudio if the device list changed (or force) and nothing is using it. True if restarted."""
    global _dirty
    with _lock:
        if not (_dirty or force) or _active:
            return False
        try:
            sd._terminate()
            sd._initialize()
            _dirty = False
            log.info("audio devices reloaded: in=%s out=%s", _default_name(0), _default_name(1))
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("audio device reload failed: %s", e)
            with contextlib.suppress(Exception):
                sd._initialize()
            return False


def _default_name(kind: int) -> str:
    try:
        i = sd.default.device[kind]
        return sd.query_devices(i)["name"] if i is not None and i >= 0 else "-"
    except Exception:  # noqa: BLE001
        return "-"


def stream_opened() -> None:
    """Call right before opening a stream (reloads first if devices changed)."""
    global _active
    with _lock:
        if _dirty and not _active:
            refresh()
        _active += 1


def stream_closed() -> None:
    global _active
    with _lock:
        _active = max(0, _active - 1)


@contextlib.contextmanager
def using():
    stream_opened()
    try:
        yield
    finally:
        stream_closed()


class DeviceWatcher(QObject):
    """Emits changed(kind, default_name) when the inputs ('mic') or outputs ('speaker') change."""
    changed = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.md = None
        self._last = {"mic": "", "speaker": ""}
        try:
            from PySide6.QtMultimedia import QMediaDevices
            self.md = QMediaDevices(self)
            self.md.audioInputsChanged.connect(lambda: self._on_change("mic"))
            self.md.audioOutputsChanged.connect(lambda: self._on_change("speaker"))
            self._last = {"mic": self._default("mic"), "speaker": self._default("speaker")}
        except Exception as e:  # noqa: BLE001
            log.info("no device notifications (%s); checking every few seconds", e)
        # Catches a changed default the signal missed, and does the reload while Buddy is idle so the
        # next hold-to-talk doesn't wait for it.
        self.timer = QTimer(self)
        self.timer.setInterval(4000 if self.md is not None else 8000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _default(self, kind: str) -> str:
        if self.md is None:
            return ""
        d = self.md.defaultAudioInput() if kind == "mic" else self.md.defaultAudioOutput()
        return d.description() if not d.isNull() else ""

    def _on_change(self, kind: str):
        mark_dirty()
        refresh()
        name = self._default(kind)
        log.info("%s devices changed (default now %r)", kind, name)
        if name != self._last[kind]:
            self._last[kind] = name
            self.changed.emit(kind, name)

    def _tick(self):
        if self.md is None:
            mark_dirty()            # no notifications: reload every tick while idle (cheap)
        else:
            for kind in ("mic", "speaker"):
                if self._default(kind) != self._last[kind]:
                    self._on_change(kind)
        refresh()
