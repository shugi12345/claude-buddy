"""Low-level keyboard/mouse hooks: hold-to-talk on modifier combos (e.g. Ctrl+Win), Esc, and the
click/key watching that guide mode uses to notice a step was done.

Hooks live on their own thread with a message loop. Callbacks must return fast (Windows drops hooks
that block for ~300 ms), so they only update state and emit Qt signals (queued to the GUI thread).

A mouse hook delays every mouse move of the whole PC until Python gets the GIL, so it is only installed while
it's needed: clicks in guide mode, and telling the user's input from Buddy's own while Buddy drives. The rest
of the time shakes are spotted from raw input messages, which arrive afterwards and never hold up the mouse.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import sys
import threading
import time

from PySide6.QtCore import QObject, Signal

from .gestures import DoubleTap, ShakeDetector, TakeoverDetector
from .hooks_common import MODIFIER_VKS, PttMachine, parse_combo

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN, WM_RBUTTONUP = 0x201, 0x202, 0x204, 0x205
WM_MBUTTONDOWN, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x207, 0x20A, 0x20E
WM_MOUSEMOVE, WM_MBUTTONUP = 0x200, 0x208
WM_QUIT, WM_USER = 0x12, 0x400
WM_INPUT = 0xFF
WM_SYNC = 0x8000 + 1    # (our own thread message) install / remove the mouse hook
HOOK_SWITCH_S = 0.0005  # while the mouse hook is on, a busy Python thread must hand over the GIL this quickly
RAW_MIN_MS = 8          # shakes need ~100 positions a second at most, not a gaming mouse's 1000+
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
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + \
    [wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetTickCount.restype = wt.DWORD


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


def _buttons_down() -> int:
    return sum(user32.GetAsyncKeyState(vk) < 0 for vk in (1, 2, 4))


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
        self._driving = False
        self._switch = sys.getswitchinterval()
        self._raw = None                     # message window receiving raw mouse input
        self._raw_t = 0                      # tick of the last raw move we looked at
        self.test_injected = os.environ.get("CLAUDEBUDDY_TEST_INJECTED") == "1"   # tests only
        self._ready = threading.Event()
        threading.Thread(target=self._thread, daemon=True, name="hooks").start()
        self._ready.wait(3)

    def set_combo(self, text: str):
        self.machine = PttMachine(parse_combo(text))
        self.combo_text = text

    def set_mouse_watch(self, on: bool):
        """Guide mode: report clicks."""
        self.watch_mouse = on
        self._sync()

    def set_driving(self, on: bool):
        """Buddy is controlling the PC: real user input means take-over."""
        self.taker.arm(on)
        self._driving = on
        self._sync()

    def _sync(self):
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_SYNC, 0, 0)

    # ------------------------------------------------------------------ hook thread
    def _sync_mouse_hook(self):
        want = self.watch_mouse or self._driving or not self._raw
        if want and not self._ms:
            self._buttons = _buttons_down()
            self._ms = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, None, 0)
            if not self._ms:
                log.error("mouse hook failed: %s", ctypes.get_last_error())
            else:
                sys.setswitchinterval(HOOK_SWITCH_S)
        elif self._ms and not want:
            user32.UnhookWindowsHookEx(self._ms)
            self._ms = None
            sys.setswitchinterval(self._switch)

    def _start_raw_input(self):
        """Ask Windows to also send us mouse movement as ordinary messages (works while other apps are in front)."""
        hwnd = user32.CreateWindowExW(0, "Static", None, 0, 0, 0, 0, 0, wt.HWND(-3), None, None, None)
        dev = RAWINPUTDEVICE(1, 2, 0x100, hwnd)                  # generic mouse, RIDEV_INPUTSINK
        if hwnd and user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
            self._raw = hwnd
        else:
            log.warning("raw mouse input failed (%s): keeping the mouse hook on", ctypes.get_last_error())
            if hwnd:
                user32.DestroyWindow(hwnd)

    def _raw_input(self, msg):
        """A mouse event, after the fact. Only used for shakes, and only when Buddy isn't moving the mouse."""
        if self._driving or not self.shaker.enabled or (msg.time - self._raw_t) & 0xFFFFFFFF < RAW_MIN_MS:
            return
        self._raw_t = msg.time
        age = (kernel32.GetTickCount() - msg.time) & 0xFFFFFFFF   # a backlog must not look like a fast shake
        self.shaker.button_down = _buttons_down() > 0
        if self.shaker.feed(msg.pt.x, msg.pt.y, time.monotonic() - age / 1000):
            self.shake.emit()

    def _thread(self):
        self._tid = kernel32.GetCurrentThreadId()
        self._kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, None, 0)
        if not self._kb:
            log.error("keyboard hook failed: %s", ctypes.get_last_error())
        try:
            self._start_raw_input()
        except Exception:  # noqa: BLE001
            log.warning("raw mouse input failed", exc_info=True)
        self._sync_mouse_hook()
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_INPUT:
                try:
                    self._raw_input(msg)
                except Exception:  # noqa: BLE001
                    pass
            elif msg.message == WM_SYNC and not msg.hWnd:
                self._sync_mouse_hook()
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _kb_cb(self, n, wparam, lparam):
        try:
            if n == 0:
                k = KBDLLHOOKSTRUCT.from_address(lparam)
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
            if n == 0 and (wparam != WM_MOUSEMOVE or self._driving or not self._raw):
                m = MSLLHOOKSTRUCT.from_address(lparam)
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
