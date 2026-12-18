"""Low-level keyboard/mouse hooks: hold-to-talk on modifier combos (e.g. Ctrl+Win), Esc, and the
click/key watching that guide mode uses to notice a step was done.

Hooks live on their own thread with a message loop. Callbacks must return fast (Windows drops hooks
that block for ~300 ms), so they only update state and emit Qt signals (queued to the GUI thread).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading
import time

from PySide6.QtCore import QObject, Signal

from .gestures import DoubleTap, ShakeDetector, TakeoverDetector

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN, WM_RBUTTONUP = 0x201, 0x202, 0x204, 0x205
WM_MBUTTONDOWN, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x207, 0x20A, 0x20E
WM_MOUSEMOVE, WM_MBUTTONUP = 0x200, 0x208
WM_QUIT, WM_USER = 0x12, 0x400
LLKHF_INJECTED = 0x10
MASK_VK = 0xE8   # unassigned key: pressing it between Win down/up stops the Start menu from opening

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


# Each part of a combo is a set of acceptable VKs (left or right variant)
PART_VKS = {
    "ctrl": {0xA2, 0xA3, 0x11}, "control": {0xA2, 0xA3, 0x11},
    "alt": {0xA4, 0xA5, 0x12}, "shift": {0xA0, 0xA1, 0x10},
    "win": {0x5B, 0x5C}, "lwin": {0x5B}, "rwin": {0x5C},
    "rightalt": {0xA5}, "ralt": {0xA5}, "rightctrl": {0xA3}, "rctrl": {0xA3},
    "capslock": {0x14}, "space": {0x20}, "`": {0xC0},
}
for _i in range(1, 25):
    PART_VKS[f"f{_i}"] = {0x70 + _i - 1}
MODIFIER_VKS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C}


def parse_combo(text: str) -> list[set[int]]:
    parts = [p.strip().lower().replace(" ", "") for p in text.split("+") if p.strip()]
    out = []
    for p in parts:
        if p in PART_VKS:
            out.append(PART_VKS[p])
        elif len(p) == 1 and p.isalnum():
            out.append({ord(p.upper())})
        else:
            raise ValueError(f"unknown key '{p}'")
    if not out:
        raise ValueError("empty combo")
    return out


class PttMachine:
    """Pure state machine for hold-to-talk. Feed key events, get actions back. (Unit-tested.)"""

    def __init__(self, combo: list[set[int]], tap_ms: int = 250):
        self.combo = combo
        self.tap_ms = tap_ms
        self.down: set[int] = set()
        self.active = False
        self.t0 = 0.0
        self.chord_broken = False

    def _satisfied(self) -> bool:
        return all(self.down & part for part in self.combo)

    def key(self, vk: int, is_down: bool, t: float) -> str | None:
        """Returns 'press' | 'release' | 'tap' | 'cancel' | None."""
        combo_vks = set().union(*self.combo)
        if is_down:
            if vk in self.down:
                return None     # auto-repeat
            self.down.add(vk)
            if self.active and vk not in combo_vks:
                # another key while holding (e.g. Ctrl+Win+D): user meant a shortcut, not talking
                self.active = False
                self.chord_broken = True
                return "cancel"
            if not self.active and self._satisfied() and not (self.down - combo_vks - MODIFIER_VKS):
                extra_mods = (self.down & MODIFIER_VKS) - combo_vks
                if extra_mods:
                    return None
                self.active = True
                self.chord_broken = False
                self.t0 = t
                return "press"
            return None
        self.down.discard(vk)
        if self.active and vk in combo_vks and not self._satisfied():
            self.active = False
            return "tap" if (t - self.t0) * 1000 < self.tap_ms else "release"
        return None


class Hooks(QObject):
    ptt = Signal(str)                    # press | release | tap | cancel
    esc = Signal()
    mouse = Signal(str, int, int)        # kind (ldown/lup/rdown/mdown/wheel), x, y (physical px)
    key = Signal(int, bool)              # vk, down  (only while watch_keys)
    shake = Signal()                     # user shook the mouse -> stop talking / acting
    takeover = Signal(str)               # user moved/clicked/typed while Buddy drives ("mouse"/"key")
    esc2 = Signal()                      # Esc pressed twice quickly

    def __init__(self, combo_text: str):
        super().__init__()
        self.machine = PttMachine(parse_combo(combo_text))
        self.combo_text = combo_text
        self.watch_mouse = False
        self.watch_keys = False
        self._tid = 0
        self._kb = None
        self._ms = None
        self._kb_proc = HOOKPROC(self._kb_cb)
        self._ms_proc = HOOKPROC(self._ms_cb)
        self.shaker = ShakeDetector()
        self.taker = TakeoverDetector()
        self.esc_tap = DoubleTap(0.6)
        self._buttons = 0
        self.test_injected = os.environ.get("CLAUDEBUDDY_TEST_INJECTED") == "1"   # tests only
        self._ready = threading.Event()
        threading.Thread(target=self._thread, daemon=True, name="hooks").start()
        self._ready.wait(3)

    def set_combo(self, text: str):
        self.machine = PttMachine(parse_combo(text))
        self.combo_text = text

    def set_mouse_watch(self, on: bool):
        """Guide mode: report clicks. (The mouse hook itself is always on for shake / take-over.)"""
        self.watch_mouse = on

    def set_driving(self, on: bool):
        """Buddy is controlling the PC: real user input means take-over."""
        self.taker.arm(on)

    def _thread(self):
        self._tid = kernel32.GetCurrentThreadId()
        self._kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, None, 0)
        if not self._kb:
            log.error("keyboard hook failed: %s", ctypes.get_last_error())
        self._ms = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, None, 0)
        if not self._ms:
            log.error("mouse hook failed: %s", ctypes.get_last_error())
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _kb_cb(self, n, wparam, lparam):
        try:
            if n == 0:
                k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (k.flags & LLKHF_INJECTED and k.vkCode == MASK_VK):
                    down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    act = self.machine.key(k.vkCode, down, time.monotonic())
                    if act == "press" and any(v in (0x5B, 0x5C) for v in self.machine.down):
                        # tap the mask key so releasing Win later doesn't open Start
                        user32.keybd_event(MASK_VK, 0, 0, 0)
                        user32.keybd_event(MASK_VK, 0, 2, 0)
                    if act:
                        self.ptt.emit(act)
                    injected = bool(k.flags & LLKHF_INJECTED)
                    if down and k.vkCode == 0x1B and not injected:
                        self.esc.emit()
                        if self.esc_tap.press(time.monotonic()):
                            self.esc2.emit()
                    elif down and not act and not injected and k.vkCode not in MODIFIER_VKS \
                            and self.taker.click_or_key(injected):
                        self.takeover.emit("key")      # (a modifier alone, e.g. push-to-talk, isn't one)
                    if self.watch_keys and not injected:
                        self.key.emit(int(k.vkCode), down)
        except Exception:  # noqa: BLE001 - never break the user's keyboard
            pass
        return user32.CallNextHookEx(None, n, wparam, lparam)

    def _ms_cb(self, n, wparam, lparam):
        try:
            if n == 0:
                m = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                injected = bool(m.flags & 0x1)
                x, y = int(m.pt.x), int(m.pt.y)
                if wparam == WM_MOUSEMOVE:
                    if (not injected or self.test_injected) and self.shaker.feed(x, y, time.monotonic()):
                        self.shake.emit()
                    if self.taker.mouse(x, y, injected):
                        self.takeover.emit("mouse")
                else:
                    if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN) and not injected:
                        self._buttons += 1
                    elif wparam in (WM_LBUTTONUP, 0x205, WM_MBUTTONUP) and not injected:
                        self._buttons = max(0, self._buttons - 1)
                    self.shaker.button_down = self._buttons > 0
                    if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN) and \
                            self.taker.click_or_key(injected):
                        self.takeover.emit("mouse")
                    if self.watch_mouse and not injected:
                        kind = {WM_LBUTTONDOWN: "ldown", WM_LBUTTONUP: "lup", WM_RBUTTONDOWN: "rdown",
                                WM_MBUTTONDOWN: "mdown", WM_MOUSEWHEEL: "wheel", WM_MOUSEHWHEEL: "wheel"}.get(wparam)
                        if kind:
                            self.mouse.emit(kind, x, y)
        except Exception:  # noqa: BLE001
            pass
        return user32.CallNextHookEx(None, n, wparam, lparam)

    def close(self):
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
