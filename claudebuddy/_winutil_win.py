"""Small Win32 helpers (ctypes only, no pywin32)."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import sys

user32 = ctypes.WinDLL("user32", use_last_error=True)

WDA_NONE = 0x0
WDA_EXCLUDEFROMCAPTURE = 0x11

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_LAYERED = 0x80000
WS_EX_TOOLWINDOW = 0x80
WS_EX_NOACTIVATE = 0x08000000

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010

MONITOR_DEFAULTTONEAREST = 2


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
user32.MonitorFromPoint.restype = wt.HMONITOR
user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]

MonitorEnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)


def exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """Hide our own windows from screenshots (Win10 2004+). Falls back silently."""
    try:
        ok = user32.SetWindowDisplayAffinity(wt.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE)
        return bool(ok)
    except Exception:
        return False


def make_click_through(hwnd: int) -> None:
    style = user32.GetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE)
    style |= WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    user32.SetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE, style)


def cursor_pos() -> tuple[int, int]:
    """Cursor position in physical pixels (process is per-monitor DPI aware under Qt6)."""
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def monitors() -> list[dict]:
    """All monitors in physical pixel coordinates, with device names like \\\\.\\DISPLAY1."""
    result: list[dict] = []

    def _cb(hmon, _hdc, _rect, _lp):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            result.append({
                "device": info.szDevice,
                "left": r.left, "top": r.top,
                "width": r.right - r.left, "height": r.bottom - r.top,
                "primary": bool(info.dwFlags & 1),
            })
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_cb), 0)
    return result


def monitor_at(x: int, y: int) -> dict:
    mons = monitors()
    for m in mons:
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            return m
    for m in mons:
        if m["primary"]:
            return m
    return mons[0]


def send_win_h() -> None:
    """Open Windows voice typing (Win+H) for whatever control has focus."""
    VK_LWIN, VK_H, KEYUP = 0x5B, 0x48, 0x2
    user32.keybd_event(VK_LWIN, 0, 0, 0)
    user32.keybd_event(VK_H, 0, 0, 0)
    user32.keybd_event(VK_H, 0, KEYUP, 0)
    user32.keybd_event(VK_LWIN, 0, KEYUP, 0)


def open_console(cmd: list[str], title: str = "Claude Buddy") -> None:
    """Open a visible console window running cmd (used for `claude auth login`)."""
    line = subprocess.list2cmdline(cmd)
    subprocess.Popen(
        ["cmd.exe", "/k", f"title {title} && {line}"],
        creationflags=CREATE_NEW_CONSOLE,
        close_fds=True,
    )


# ----- Start with Windows (HKCU Run key) -----
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ClaudeBuddy"


def set_autostart(enabled: bool, command: str) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


def get_autostart() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def autostart_command() -> str:
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"
    import os
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.pyw")
    return f'"{exe}" "{script}"'


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def active_window_title() -> str:
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def open_path(path: str) -> None:
    import os
    os.startfile(path)


def probe_cursor() -> None:
    """Windows always knows where the cursor is."""
    return None


# ------------------------------------------------------------------ binding drawings to a window
_u2 = ctypes.WinDLL("user32", use_last_error=True)
_u2.GetForegroundWindow.restype = wt.HWND
_u2.WindowFromPoint.argtypes = [wt.POINT]
_u2.WindowFromPoint.restype = wt.HWND
_u2.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_u2.GetAncestor.restype = wt.HWND
_u2.IsWindow.argtypes = [wt.HWND]
_u2.IsIconic.argtypes = [wt.HWND]
_u2.IsWindowVisible.argtypes = [wt.HWND]
_u2.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_u2.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
_u2.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
_u2.GetWindow.argtypes = [wt.HWND, wt.UINT]
_u2.GetWindow.restype = wt.HWND
GA_ROOT = 2


def foreground_window() -> int:
    return int(_u2.GetForegroundWindow() or 0)


def window_at(x: int, y: int) -> int:
    """Top-level window under a physical screen point (click-through windows are skipped)."""
    h = _u2.WindowFromPoint(wt.POINT(int(x), int(y)))
    return int(_u2.GetAncestor(h, GA_ROOT) or 0) if h else 0


def window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    _u2.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_owner(hwnd: int) -> int:
    return int(_u2.GetWindow(hwnd, 4) or 0)         # GW_OWNER


def window_state(hwnd: int):
    """None if the window is gone, else ((l, t, r, b), minimized)."""
    if not hwnd or not _u2.IsWindow(hwnd) or not _u2.IsWindowVisible(hwnd):
        return None
    r = RECT()
    _u2.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom), bool(_u2.IsIconic(hwnd))


_HWND_TOPMOST = wt.HWND(-1)


def stack_on_top(hwnds: list[int]) -> None:
    """Put these always-on-top windows at the very top, in order (the last one ends up on top)."""
    flags = 0x0001 | 0x0002 | 0x0010 | 0x0200      # NOSIZE | NOMOVE | NOACTIVATE | NOOWNERZORDER
    for h in hwnds:
        _u2.SetWindowPos(h, _HWND_TOPMOST, 0, 0, 0, 0, flags)
