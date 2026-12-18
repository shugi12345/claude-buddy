"""Global shortcuts (Ctrl+Alt+Q…): Win32 RegisterHotKey on Windows, the Linux input listener on Linux."""
from __future__ import annotations

import logging
import sys
import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000

_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT,
         "win": MOD_WIN, "windows": MOD_WIN, "super": MOD_WIN, "meta": MOD_WIN}
_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC,
    ".": 0xBE, "/": 0xBF, "\\": 0xDC, "pause": 0x13, "printscreen": 0x2C,
}
for _i in range(1, 25):
    _KEYS[f"f{_i}"] = 0x70 + _i - 1


def parse_hotkey(text: str) -> tuple[int, int]:
    """'Ctrl+Alt+Space' -> (modifiers, vk). Raises ValueError on nonsense."""
    parts = [p.strip().lower() for p in text.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    mods, vk = 0, None
    for p in parts:
        if p in _MODS:
            mods |= _MODS[p]
        elif p in _KEYS:
            vk = _KEYS[p]
        elif len(p) == 1 and (p.isalnum()):
            vk = ord(p.upper())
        else:
            raise ValueError(f"unknown key '{p}'")
    if vk is None:
        raise ValueError("hotkey needs a non-modifier key")
    if mods == 0 and vk not in (0x13, 0x2C) and not (0x70 <= vk <= 0x87):
        raise ValueError("add Ctrl, Alt, Shift or Win so normal typing isn't hijacked")
    return mods, vk


class _LinuxHotkeys(QObject):
    """Matches shortcuts against the global key stream (it can't stop the key reaching the app in front)."""

    triggered = Signal(str)
    _MOD_VKS = {MOD_CONTROL: {0x11, 0xA2, 0xA3}, MOD_ALT: {0x12, 0xA4, 0xA5}, MOD_SHIFT: {0x10, 0xA0, 0xA1},
                MOD_WIN: {0x5B, 0x5C}}

    def __init__(self):
        super().__init__()
        from . import linput
        from .hooks_linux import BUS
        self.ok = bool(linput.listen_backend())
        self._combos: dict[str, tuple[int, int]] = {}
        self._down: set[int] = set()
        self._last = 0.0
        BUS.key.connect(self._on_key)

    def register(self, action: str, text: str) -> str | None:
        self.unregister(action)
        if not text:
            return None
        try:
            mods, vk = parse_hotkey(text)
        except ValueError as e:
            return f"{text}: {e}"
        if not self.ok:
            return ("global shortcuts need the installer's 'full control' step on this desktop "
                    "(or add a desktop shortcut that runs: claude-buddy --talk)")
        self._combos[action] = (mods, vk)
        return None

    def unregister(self, action: str) -> None:
        self._combos.pop(action, None)

    def is_registered(self, action: str) -> bool:
        return action in self._combos

    def unregister_all(self) -> None:
        self._combos.clear()

    def _on_key(self, vk: int, down: bool):
        if not down:
            self._down.discard(vk)
            return
        if vk in self._down:
            return
        self._down.add(vk)
        mods = 0
        for bit, vks in self._MOD_VKS.items():
            if self._down & vks:
                mods |= bit
        for action, (m, k) in self._combos.items():
            if k == vk and m == mods and time.monotonic() - self._last > 0.25:
                self._last = time.monotonic()
                self.triggered.emit(action)
                break


if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class HotkeyManager(QWidget):
        """Hidden window that owns the hotkey registrations."""

        triggered = Signal(str)  # action name

        def __init__(self):
            super().__init__()
            self.setWindowTitle("ClaudeBuddyHotkeys")
            self._hwnd = int(self.winId())
            self._ids: dict[int, str] = {}
            self._by_action: dict[str, int] = {}
            self._next = 1

        def register(self, action: str, text: str) -> str | None:
            """Returns None on success, or a human-readable error."""
            self.unregister(action)
            if not text:
                return None
            try:
                mods, vk = parse_hotkey(text)
            except ValueError as e:
                return f"{text}: {e}"
            hid = self._next
            self._next += 1
            if not user32.RegisterHotKey(wt.HWND(self._hwnd), hid, mods | MOD_NOREPEAT, vk):
                err = ctypes.get_last_error()
                log.warning("RegisterHotKey %s (%s) failed: %s", action, text, err)
                return f"{text} is already used by another app (pick a different shortcut in Settings)"
            self._ids[hid] = action
            self._by_action[action] = hid
            return None

        def unregister(self, action: str) -> None:
            hid = self._by_action.pop(action, None)
            if hid is not None:
                user32.UnregisterHotKey(wt.HWND(self._hwnd), hid)
                self._ids.pop(hid, None)

        def is_registered(self, action: str) -> bool:
            return action in self._by_action

        def unregister_all(self) -> None:
            for a in list(self._by_action):
                self.unregister(a)

        def nativeEvent(self, eventType, message):  # noqa: N802 (Qt API)
            try:
                msg = wt.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    action = self._ids.get(int(msg.wParam))
                    if action:
                        self.triggered.emit(action)
                    return True, 0
            except Exception:  # never let a hotkey crash the app
                log.exception("hotkey dispatch failed")
            return False, 0

else:
    HotkeyManager = _LinuxHotkeys  # noqa: N816
