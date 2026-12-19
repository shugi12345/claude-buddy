"""Ties something Buddy shows to the program it was shown for.

check() says whether that program's window is the one in front (Buddy's own windows don't count as
"another program"), how far it has moved, or that it's gone. Works on Windows and on Linux X11; where the
active window can't be known (Wayland) nothing is bound and everything stays shown.
"""
from __future__ import annotations

import logging
import os
import sys

from . import winutil

log = logging.getLogger(__name__)


class WindowBinding:
    def __init__(self):
        self.anchor = 0
        self.rect0: tuple | None = None
        self.dx = self.dy = 0
        self.shown = True           # last decision

    def bind(self, hwnd: int | None = None, at: tuple[int, int] | None = None) -> int:
        """Bind to hwnd, else to the window under `at`, else to the active window (never Buddy's own)."""
        own = os.getpid()
        anchor = 0
        try:
            cands = [hwnd] if hwnd else []
            if at is not None:
                cands.append(winutil.window_at(int(at[0]), int(at[1])))
            cands.append(winutil.foreground_window())
            for h in cands:
                if h and winutil.window_pid(h) != own:
                    anchor = h
                    break
        except Exception as e:  # noqa: BLE001
            log.debug("bind failed: %s", e)
        st = winutil.window_state(anchor) if anchor else None
        self.anchor = anchor if st else 0
        self.rect0 = st[0] if st else None
        self.dx = self.dy = 0
        self.shown = True
        return self.anchor

    def clear(self):
        self.anchor = 0
        self.rect0 = None
        self.dx = self.dy = 0
        self.shown = True

    def check(self):
        """True = show, False = hide (another program is in front / minimized), None = the window closed."""
        if not self.anchor:
            return True
        st = winutil.window_state(self.anchor)
        if st is None:
            return None
        rect, minimized = st
        if self.rect0:
            self.dx, self.dy = rect[0] - self.rect0[0], rect[1] - self.rect0[1]
        if minimized:
            self.shown = False
            return False
        fg = winutil.foreground_window()
        if not fg or fg == self.anchor:
            self.shown = True
            return True
        try:
            pid = winutil.window_pid(fg)
        except Exception:  # noqa: BLE001
            return self.shown
        if pid == os.getpid():
            return self.shown                       # clicking Buddy's own windows changes nothing
        self.shown = pid == winutil.window_pid(self.anchor) and owned_by(fg, self.anchor)
        return self.shown


def owned_by(win: int, owner: int) -> bool:
    """A dialog/popup of the bound window (Windows). Elsewhere the same app counts."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        u = ctypes.WinDLL("user32")
        u.GetWindow.restype = ctypes.c_void_p
        u.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        h = win
        for _ in range(4):
            h = u.GetWindow(h, 4) or 0        # GW_OWNER
            if not h:
                return False
            if int(h) == int(owner):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False
