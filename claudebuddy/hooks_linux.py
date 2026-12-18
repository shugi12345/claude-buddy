"""Linux global input: hold-to-talk, Esc, shake-to-stop, take-over and click watching.

Same signals as the Windows hooks. Positions of clicks are known on X11; with evdev on Wayland they are
not (reported as -1, -1) and guide mode then checks the screen instead.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, Signal

from . import linput
from .gestures import DoubleTap, ShakeDetector, TakeoverDetector
from .hooks_common import MODIFIER_VKS, PttMachine, parse_combo
from .plat import is_wayland

log = logging.getLogger(__name__)


class _Bus(QObject):
    """Raw key stream for the Linux hotkey manager."""
    key = Signal(int, bool)


BUS = _Bus()


class Hooks(QObject):
    ptt = Signal(str)
    esc = Signal()
    mouse = Signal(str, int, int)
    key = Signal(int, bool)
    shake = Signal()
    takeover = Signal(str)
    esc2 = Signal()

    def __init__(self, combo_text: str):
        super().__init__()
        self.machine = PttMachine(parse_combo(combo_text))
        self.combo_text = combo_text
        self.watch_mouse = False
        self.watch_keys = False
        self.shaker = ShakeDetector()
        self.taker = TakeoverDetector()
        self.esc_tap = DoubleTap(0.6)
        self._buttons = 0
        self._vx = self._vy = 0.0
        self._pos = None
        self.inject_grace_until = 0.0
        self.src = None
        self.backend = ""
        try:
            self.backend, self.src = self._make_source()
        except Exception as e:  # noqa: BLE001
            log.warning("input listener failed: %s", e)
            self.backend, self.src = "", None
        log.info("global input: %s", self.backend or "none (use the --talk shortcut)")

    def _make_source(self):
        b = linput.listen_backend()
        if b == "evdev":
            return b, linput.EvdevSource(self._on)
        if b == "xrecord":
            return b, linput.XRecordSource(self._on)
        return "", None

    @property
    def available(self) -> bool:
        return bool(self.backend)

    def set_combo(self, text: str):
        self.machine = PttMachine(parse_combo(text))
        self.combo_text = text

    def set_mouse_watch(self, on: bool):
        self.watch_mouse = on

    def set_driving(self, on: bool):
        self.taker.arm(on)

    def note_injection(self, seconds: float = 0.8):
        """X11 can't tell Buddy's own clicks from the user's: ignore input for a moment after Buddy acts."""
        self.inject_grace_until = time.monotonic() + seconds

    # ------------------------------------------------------------------ events (listener thread)
    def _on(self, kind, *a):
        try:
            now = time.monotonic()
            if kind == "key":
                vk, down, injected = a
                injected = injected or now < self.inject_grace_until
                self._key(vk, down, injected, now)
            elif kind == "move":
                dx, dy, injected = a
                self._vx += dx
                self._vy += dy
                self._motion(self._vx, self._vy, injected or now < self.inject_grace_until, now)
            elif kind == "pos":
                x, y, injected = a
                self._pos = (x, y)
                self._motion(x, y, injected or now < self.inject_grace_until, now)
            elif kind == "button":
                b, down, injected = a[0], a[1], a[2]
                if len(a) >= 5:
                    self._pos = (a[3], a[4])
                self._button(b, down, injected or now < self.inject_grace_until)
        except Exception:  # noqa: BLE001 - never break on a weird event
            log.debug("input event failed", exc_info=True)

    def _key(self, vk, down, injected, now):
        act = None if injected else self.machine.key(vk, down, now)
        if act:
            self.ptt.emit(act)
        if not injected:
            BUS.key.emit(int(vk), bool(down))
        if down and vk == 0x1B and not injected:
            self.esc.emit()
            if self.esc_tap.press(now):
                self.esc2.emit()
        elif down and not act and not injected and vk not in MODIFIER_VKS and self.taker.click_or_key(False):
            self.takeover.emit("key")
        if self.watch_keys and not injected:
            self.key.emit(int(vk), bool(down))

    def _motion(self, x, y, injected, now):
        if not injected and self.shaker.feed(x, y, now):
            self.shake.emit()
        if self.taker.mouse(x, y, injected):
            self.takeover.emit("mouse")

    def _where(self):
        if self._pos is not None and self.backend in ("xrecord", "eventtap"):
            return self._pos
        if not is_wayland():
            try:
                from ._winutil_linux import cursor_pos
                return cursor_pos()
            except Exception:  # noqa: BLE001
                pass
        return (-1, -1)

    def _button(self, b, down, injected):
        if b != "wheel" and not injected:
            self._buttons = self._buttons + 1 if down else max(0, self._buttons - 1)
            self.shaker.button_down = self._buttons > 0
        if down and b != "wheel" and self.taker.click_or_key(injected):
            self.takeover.emit("mouse")
        if self.watch_mouse and not injected:
            kind = "wheel" if b == "wheel" else {"l": "ldown", "r": "rdown", "m": "mdown"}[b] if down else \
                ("lup" if b == "l" else "")
            if kind:
                x, y = self._where()
                self.mouse.emit(kind, int(x), int(y))

    def close(self):
        if self.src is not None:
            self.src.close()
