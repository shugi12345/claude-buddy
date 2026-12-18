"""Which platform / desktop session we're on."""
from __future__ import annotations

import os
import sys

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_MAC = sys.platform == "darwin"


def phys_scale(dpr: float) -> float:
    """Our 'physical' coordinates are real pixels on Windows/Linux but points on macOS (what Quartz,
    accessibility and Qt all use there), so the Qt scale factor doesn't apply on a Mac."""
    return 1.0 if IS_MAC else dpr


def session_type() -> str:
    """'windows', 'x11' or 'wayland'."""
    if IS_WIN:
        return "windows"
    st = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    if st in ("x11", "wayland"):
        return st
    return "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"


def is_wayland() -> bool:
    return session_type() == "wayland"


def desktop() -> str:
    """Lower-case desktop name, e.g. 'gnome', 'kde', 'xfce' ('' if unknown)."""
    return (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").split(":")[-1].lower()


def popen_flags() -> dict:
    """Extra subprocess kwargs so helper processes don't flash a console window on Windows."""
    return {"creationflags": 0x08000000} if IS_WIN else {}
