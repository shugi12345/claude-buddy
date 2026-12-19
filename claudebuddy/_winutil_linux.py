"""Linux versions of the desktop helpers in winutil (same names).

The app runs Qt through X11 (or XWayland on a Wayland desktop) so overlays can be placed anywhere, kept on
top and made click-through. "Physical" coordinates here are X root-window pixels.
"""
from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading

from .plat import is_wayland

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = 0
CREATE_NEW_CONSOLE = 0

_x = threading.local()


def xdisplay():
    """A per-thread python-xlib Display, or None if X isn't reachable."""
    d = getattr(_x, "d", None)
    if d is None:
        try:
            from Xlib import display
            d = display.Display()
        except Exception as e:  # noqa: BLE001
            log.info("no X display: %s", e)
            d = False
        _x.d = d
    return d or None


def exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """Not possible on Linux; screen.grab() hides our own windows for a moment instead."""
    return False


def make_click_through(hwnd: int) -> None:
    """Qt.WindowTransparentForInput already sets an empty X input shape."""
    return None


# ------------------------------------------------------------------ cursor
_last_cursor: list = [None]


def cursor_pos() -> tuple[int, int]:
    """Cursor in X root pixels. On Wayland X only sees the pointer over X windows, so this can be stale;
    probe_cursor() refreshes it."""
    d = xdisplay()
    if d is not None:
        try:
            p = d.screen().root.query_pointer()
            pos = (int(p.root_x), int(p.root_y))
            if not is_wayland() or _last_cursor[0] is None:
                return pos
        except Exception:  # noqa: BLE001
            pass
    if _last_cursor[0] is not None:
        return _last_cursor[0]
    m = next((m for m in monitors() if m["primary"]), None) or monitors()[0]
    return m["left"] + m["width"] // 2, m["top"] + m["height"] // 2


def probe_cursor() -> None:
    """Wayland: flash an almost invisible full-screen X window for a moment, so the compositor tells X
    where the pointer is. Must run on the Qt GUI thread. No-op on X11."""
    if not is_wayland():
        return
    try:
        from PySide6.QtCore import QCoreApplication, QEventLoop, Qt, QTimer
        from PySide6.QtGui import QCursor, QGuiApplication
        from PySide6.QtWidgets import QWidget
        app = QGuiApplication.instance()
        if app is None:
            return
        rect = None
        for s in QGuiApplication.screens():
            rect = s.geometry() if rect is None else rect.united(s.geometry())
        w = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.X11BypassWindowManagerHint
                    | Qt.WindowDoesNotAcceptFocus)
        w.setAttribute(Qt.WA_ShowWithoutActivating)
        w.setWindowOpacity(0.01)
        w.setGeometry(rect)
        w.show()
        loop = QEventLoop()
        QTimer.singleShot(90, loop.quit)
        loop.exec()
        QCoreApplication.processEvents()
        d = xdisplay()
        if d is not None:
            p = d.screen().root.query_pointer()
            _last_cursor[0] = (int(p.root_x), int(p.root_y))
        else:
            c = QCursor.pos()
            _last_cursor[0] = (c.x(), c.y())
        w.hide()
        w.deleteLater()
    except Exception as e:  # noqa: BLE001
        log.info("cursor probe failed: %s", e)


# ------------------------------------------------------------------ monitors
def monitors() -> list[dict]:
    """All monitors in X root pixels: [{device, left, top, width, height, primary}]."""
    out: list[dict] = []
    d = xdisplay()
    if d is not None:
        try:
            from Xlib.ext import randr
            root = d.screen().root
            res = randr.get_screen_resources_current(root) if hasattr(randr, "get_screen_resources_current") \
                else root.xrandr_get_screen_resources()
            prim = root.xrandr_get_output_primary().output
            for o in res.outputs:
                info = d.xrandr_get_output_info(o, res.config_timestamp)
                if not info.crtc:
                    continue
                c = d.xrandr_get_crtc_info(info.crtc, res.config_timestamp)
                if c.width and c.height:
                    out.append({"device": info.name, "left": c.x, "top": c.y, "width": c.width,
                                "height": c.height, "primary": o == prim})
        except Exception as e:  # noqa: BLE001
            log.debug("randr failed: %s", e)
            out = []
        if not out:
            try:
                s = d.screen()
                out = [{"device": "X", "left": 0, "top": 0, "width": s.width_in_pixels,
                        "height": s.height_in_pixels, "primary": True}]
            except Exception:  # noqa: BLE001
                pass
    if not out:
        try:
            from PySide6.QtGui import QGuiApplication
            if QGuiApplication.instance():
                prim = QGuiApplication.primaryScreen()
                for s in QGuiApplication.screens():
                    g, dpr = s.geometry(), s.devicePixelRatio()
                    out.append({"device": s.name(), "left": g.x(), "top": g.y(), "width": round(g.width() * dpr),
                                "height": round(g.height() * dpr), "primary": s is prim})
        except Exception:  # noqa: BLE001
            pass
    if not out:
        out = [{"device": "screen", "left": 0, "top": 0, "width": 1920, "height": 1080, "primary": True}]
    if not any(m["primary"] for m in out):
        out[0]["primary"] = True
    return out


def monitor_at(x: int, y: int) -> dict:
    mons = monitors()
    for m in mons:
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            return m
    for m in mons:
        if m["primary"]:
            return m
    return mons[0]


def desktop_bounds() -> tuple[int, int, int, int]:
    mons = monitors()
    l = min(m["left"] for m in mons)
    t = min(m["top"] for m in mons)
    r = max(m["left"] + m["width"] for m in mons)
    b = max(m["top"] + m["height"] for m in mons)
    return l, t, r - l, b - t


# ------------------------------------------------------------------ windows
def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    from . import xwin
    return xwin.window_rect(hwnd)


def active_window_title() -> str:
    from . import xwin
    try:
        return xwin.active_title()
    except Exception:  # noqa: BLE001
        return ""


def send_win_h() -> None:
    """Windows voice typing has no Linux equivalent."""
    return None


def open_path(path: str) -> None:
    subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _terminal(cmdline: str, title: str) -> list[str] | None:
    hold = f"{cmdline}; echo; read -r -p 'Press Enter to close this window… ' _"
    for term, args in (("x-terminal-emulator", ["-T", title, "-e", "bash", "-c", hold]),
                       ("gnome-terminal", ["--title", title, "--", "bash", "-c", hold]),
                       ("ptyxis", ["--", "bash", "-c", hold]),
                       ("kgx", ["--", "bash", "-c", hold]),
                       ("konsole", ["-e", "bash", "-c", hold]),
                       ("xfce4-terminal", ["-T", title, "-x", "bash", "-c", hold]),
                       ("xterm", ["-T", title, "-e", "bash", "-c", hold])):
        p = shutil.which(term)
        if p:
            return [p] + args
    return None


def open_console(cmd: list[str], title: str = "Claude Buddy") -> None:
    """Open a visible terminal window running cmd (used for `claude auth login`)."""
    argv = _terminal(" ".join(shlex.quote(c) for c in cmd), title)
    if not argv:
        raise RuntimeError("No terminal app found. Open a terminal and run: " + " ".join(cmd))
    subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ start with the desktop
def _autostart_file() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", "claude-buddy.desktop")


def set_autostart(enabled: bool, command: str) -> None:
    path = _autostart_file()
    if enabled:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Claude Buddy\n"
                    f"Exec={command}\nIcon=claude-buddy\nX-GNOME-Autostart-enabled=true\n"
                    "Comment=Voice screen helper for your Claude subscription\n")
    elif os.path.exists(path):
        os.remove(path)


def get_autostart() -> bool:
    return os.path.isfile(_autostart_file())


def autostart_command() -> str:
    launcher = os.path.expanduser("~/.local/bin/claude-buddy")
    if os.path.isfile(launcher):
        return launcher
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.pyw")
    return f"{shlex.quote(sys.executable)} {shlex.quote(script)}"


# ------------------------------------------------------------------ binding drawings to a window
def foreground_window() -> int:
    """X11 window id of the active window; 0 on Wayland (apps can't track other windows there)."""
    if is_wayland():
        return 0
    from . import xwin
    try:
        return int(xwin.active_window() or 0)
    except Exception:  # noqa: BLE001
        return 0


def window_at(x: int, y: int) -> int:
    return foreground_window()


def window_pid(wid: int) -> int:
    from . import xwin
    return xwin.window_pid(wid)


def window_state(wid: int):
    from . import xwin
    return xwin.window_state(wid)


def stack_on_top(wids: list) -> None:
    return None
