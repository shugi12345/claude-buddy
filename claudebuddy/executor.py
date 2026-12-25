"""Fast local input: clicks (UIA patterns or real mouse), typing (Unicode/clipboard/SetValue), keys, scroll,
drag, opening apps, focusing windows, waiting for the screen to settle. No model round-trips here.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import re
import subprocess
import threading
import time

from .stepwatch import Settler, grab_small
from .uia_tree import _uia, is_timeout, top_windows, window_process, window_rect, window_title

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.windll.kernel32

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_EXTENDED = 0x2, 0x4, 0x1
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x1, 0x8000, 0x4000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x8, 0x10
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x800, 0x1000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]

VK = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
      "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "left": 0x25, "up": 0x26, "right": 0x27,
      "down": 0x28, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "windows": 0x5B,
      "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D, "apps": 0x5D, "plus": 0xBB, "minus": 0xBD,
      "comma": 0xBC, "period": 0xBE, "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD,
      "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1}
for i in range(1, 25):
    VK[f"f{i}"] = 0x70 + i - 1
EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x5B, 0x5D}


class ActError(Exception):
    pass


BUSY = "that app isn't responding right now - wait a bit, then look again"
BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "zen", "librewolf", "chromium"}


def wait_until(cond, max_s: float, step: float = 0.02) -> bool:
    """Poll cond() until it's true or max_s passed."""
    end = time.monotonic() + max_s
    while not cond():
        if time.monotonic() >= end:
            return False
        time.sleep(step)
    return True


# ------------------------------------------------------------------ low-level input
def _send(inputs: list[INPUT]):
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        raise ActError("Windows blocked the input (the window may be running as administrator, or a "
                       "security prompt is open).")


def _key_input(vk: int, up: bool) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, 0, (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDED if vk in EXTENDED else 0), 0, 0)
    return i


def _uni_input(ch: str, up: bool) -> list[INPUT]:
    out = []
    data = ch.encode("utf-16-le")
    for k in range(0, len(data), 2):
        code = int.from_bytes(data[k:k + 2], "little")
        i = INPUT(type=INPUT_KEYBOARD)
        i.u.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, 0)
        out.append(i)
    return out


def press_keys(combo: str):
    """'ctrl+shift+s', 'enter', 'alt+f4', 'win+r', 'a'."""
    parts = [p.strip().lower() for p in re.split(r"\+(?!$)", combo.replace(" ", "")) if p.strip()]
    vks = []
    for p in parts:
        if p in VK:
            vks.append(VK[p])
        elif len(p) == 1:
            r = user32.VkKeyScanW(ord(p))
            if r == -1:
                raise ActError(f"can't press '{p}' on this keyboard layout")
            vks.append(r & 0xFF)
        else:
            raise ActError(f"unknown key '{p}'")
    seq = [_key_input(v, False) for v in vks] + [_key_input(v, True) for v in reversed(vks)]
    _send(seq)


def type_unicode(text: str, chunk: int = 60):
    text = text.replace("\r\n", "\n")
    buf: list[INPUT] = []
    for ch in text:
        if ch == "\n":
            buf += [_key_input(0x0D, False), _key_input(0x0D, True)]
        elif ch == "\t":
            buf += [_key_input(0x09, False), _key_input(0x09, True)]
        else:
            buf += _uni_input(ch, False) + _uni_input(ch, True)
        if len(buf) >= chunk * 2:
            _send(buf)
            buf = []
            time.sleep(0.004)
    _send(buf)


def _abs(x: float, y: float):
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    return int((x - vx) * 65535 / max(1, vw - 1)), int((y - vy) * 65535 / max(1, vh - 1))


def _mouse(flags: int, x=None, y=None, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    dx = dy = 0
    if x is not None:
        dx, dy = _abs(x, y)
        flags |= MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    i.u.mi = MOUSEINPUT(dx, dy, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, 0)
    return i


def mouse_click(x: float, y: float, button: str = "left", double: bool = False):
    down, up = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if button == "right" else \
        (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
    seq = [_mouse(0, x, y), _mouse(down), _mouse(up)]
    if double:
        seq += [_mouse(down), _mouse(up)]
    _send(seq)


def mouse_move(x: float, y: float):
    _send([_mouse(0, x, y)])


def mouse_drag(x1, y1, x2, y2, steps: int = 12):
    _send([_mouse(0, x1, y1), _mouse(MOUSEEVENTF_LEFTDOWN)])
    for k in range(1, steps + 1):
        time.sleep(0.012)
        _send([_mouse(0, x1 + (x2 - x1) * k / steps, y1 + (y2 - y1) * k / steps)])
    time.sleep(0.03)
    _send([_mouse(MOUSEEVENTF_LEFTUP)])


def wheel(x, y, clicks: int, horizontal: bool = False):
    _send([_mouse(0, x, y), _mouse(MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL, data=120 * clicks)])


# ------------------------------------------------------------------ windows
def focus_window(hwnd) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    if user32.GetForegroundWindow() == hwnd:
        return True
    # Windows only lets the foreground app hand focus over; a quick Alt tap makes us eligible.
    _send([_key_input(0x12, False), _key_input(0x12, True)])
    user32.SetForegroundWindow(hwnd)
    if wait_until(lambda: user32.GetForegroundWindow() == hwnd, 0.4, 0.01):
        return True
    fg = user32.GetForegroundWindow()
    if user32.IsHungAppWindow(hwnd) or user32.IsHungAppWindow(fg):
        return False                    # the calls below would wait for the hung app
    cur = kernel32.GetCurrentThreadId()
    tid = user32.GetWindowThreadProcessId(fg, None)
    user32.AttachThreadInput(cur, tid, True)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(cur, tid, False)
    return wait_until(lambda: user32.GetForegroundWindow() == hwnd, 0.05, 0.01)


def find_window(text: str, own_pids=()):
    low = text.lower()
    for h, t, p in top_windows(25, own_pids):
        if low in t.lower() or low == p.lower():
            return h
    return None


def is_elevated_window(hwnd) -> bool:
    """True if the window's process runs elevated and we don't (input would be blocked)."""
    try:
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        tok = wt.HANDLE()
        adv = ctypes.windll.advapi32
        ok = adv.OpenProcessToken(h, 0x8, ctypes.byref(tok))
        kernel32.CloseHandle(h)
        if not ok:
            return True
        elev = wt.DWORD()
        size = wt.DWORD()
        adv.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(size))
        kernel32.CloseHandle(tok)
        return bool(elev.value) and not ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ apps
_apps: dict[str, str] = {}
_apps_ready = threading.Event()
_apps_lock = threading.Lock()
_apps_thread = None


def _load_apps():
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"],
                           capture_output=True, timeout=30, creationflags=0x08000000)
        for line in p.stdout.decode("utf-8", "replace").splitlines():
            if "|" in line:
                n, a = line.rsplit("|", 1)
                _apps[n.strip().lower()] = a.strip()
    except Exception as e:  # noqa: BLE001
        log.warning("app list failed: %s", e)
    _apps_ready.set()


def load_apps():
    """Start reading the list of installed apps in the background (once)."""
    global _apps_thread
    with _apps_lock:
        if _apps_thread is None:
            _apps_thread = threading.Thread(target=_load_apps, daemon=True)
            _apps_thread.start()


def open_target(target: str, own_pids=()) -> str:
    """App name, file/folder path, URL or ms-settings: URI. Returns a short description."""
    t = target.strip().strip('"')
    before = {h for h, _, _ in top_windows(30, own_pids)}
    fg0 = user32.GetForegroundWindow()
    title0 = window_title(fg0)
    web = bool(re.match(r"^https?:", t, re.I))
    keys = {re.sub(r"[^a-z0-9]", "", t.lower().split("\\")[-1].split("/")[-1].split(".")[0])[:12]}
    if t.lower().startswith("ms-settings:"):
        keys = {"systemsettings", "settings"}
    if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) and not re.match(r"^[a-z]:\\", t, re.I):
        os.startfile(t)
        how = f"opened {t}"
    elif os.path.exists(os.path.expandvars(os.path.expanduser(t))):
        os.startfile(os.path.expandvars(os.path.expanduser(t)))
        how = f"opened {t}"
    else:
        load_apps()
        _apps_ready.wait(8)
        low = t.lower()
        cands = [n for n in _apps if n == low] or [n for n in _apps if n.startswith(low)] or \
            [n for n in _apps if low in n]
        if cands:
            name = sorted(cands, key=len)[0]
            os.startfile("shell:AppsFolder\\" + _apps[name])
            how = f"started {name}"
        else:
            press_keys("win")
            time.sleep(0.45)
            type_unicode(t)
            time.sleep(0.6)
            press_keys("enter")
            how = f"searched Start for '{t}' and pressed Enter"
    # wait for a new window - or for the app's existing window (single-window apps reuse it) - in front
    keys.discard("")
    t0, nudged = time.monotonic(), False
    while True:
        time.sleep(0.03)
        el = time.monotonic() - t0
        if el > 5:
            break
        fg = user32.GetForegroundWindow()
        title = window_title(fg)
        if not title:
            continue
        if fg not in before:
            return how + f'; window "{title[:60]}" is in front'
        if el > 1.6 and keys and not nudged:    # an existing window Windows wouldn't bring forward: do it
            nudged = True
            h = find_window(t if not os.path.sep in t else min(keys, key=len), own_pids)
            if h and h != fg:
                focus_window(h)
                continue
        proc = re.sub(r"[^a-z0-9]", "", window_process(fg).lower())
        name_now = re.sub(r"[^a-z0-9]", "", title.lower())
        if (fg != fg0 or el > 0.5) and any(k in proc or k in name_now for k in keys) or \
                web and proc in BROWSERS and (fg != fg0 or title != title0):
            return how + f'; its window "{title[:60]}" is in front'
    return how + " (no new window appeared yet)"


# ------------------------------------------------------------------ settle
def wait_settle(hwnd=None, min_s=0.15, max_s=3.0) -> float:
    t0 = time.monotonic()
    st = Settler(min_s=min_s, max_s=max_s, thresh=0.004, calm_s=0.1)
    st.start()
    while True:
        h = hwnd or user32.GetForegroundWindow()
        l, t, r, b = window_rect(h)
        if r - l < 10 or b - t < 10:
            if time.monotonic() - t0 > max_s:
                break
        elif st.feed(grab_small(l, t, r - l, b - t)):
            break
        time.sleep(0.03)
    return time.monotonic() - t0


# ------------------------------------------------------------------ element actions
def element_alive_rect(node):
    """Current rectangle of a cached element (it may have moved), or raise if gone."""
    try:
        r = node.elem.CurrentBoundingRectangle
        rect = (r.left, r.top, r.right, r.bottom)
        if rect[2] - rect[0] < 1:
            raise ActError(f"{node.id} is not visible any more")
        return rect
    except ActError:
        raise
    except Exception as e:
        if is_timeout(e):
            raise ActError(BUSY) from None
        raise ActError(f"{node.id} is gone (the screen changed) - look again") from None


def hit_test_ok(node, x, y) -> bool:
    """Is the element (or a child/parent of it) actually what's under (x, y)? i.e. not covered."""
    try:
        ia, _ = _uia()
        pt = wt.POINT(int(x), int(y))
        under = ia.ElementFromPoint(pt)
        if under is None:
            return False
        if ia.CompareElements(under, node.elem):
            return True
        walker = ia.ControlViewWalker
        p = walker.GetParentElement(under)
        for _ in range(6):
            if p is None:
                break
            if ia.CompareElements(p, node.elem):
                return True
            p = walker.GetParentElement(p)
        # element contains the hit element's rect -> fine (e.g. text inside a button)
        r = under.CurrentBoundingRectangle
        nr = node.elem.CurrentBoundingRectangle
        return r.left >= nr.left - 2 and r.top >= nr.top - 2 and r.right <= nr.right + 2 and r.bottom <= nr.bottom + 2
    except Exception as e:  # noqa: BLE001
        if is_timeout(e):
            raise ActError(BUSY) from None      # can't tell what's there: don't click blindly
        return True


def click_element(node, button="left", double=False, prefer="mouse") -> str:
    _, m = _uia()
    l, t, r, b = element_alive_rect(node)
    x, y = (l + r) / 2, (t + b) / 2
    if prefer == "mouse" and hit_test_ok(node, x, y):
        mouse_click(x, y, button, double)
        return "clicked"
    if button == "left" and not double:
        e = node.elem
        for pid, how in ((m.UIA_InvokePatternId, "invoke"), (m.UIA_SelectionItemPatternId, "select"),
                         (m.UIA_TogglePatternId, "toggle"), (m.UIA_ExpandCollapsePatternId, "expand")):
            try:
                pat = e.GetCurrentPattern(pid)
                if not pat:
                    continue
                if how == "invoke":
                    pat.QueryInterface(m.IUIAutomationInvokePattern).Invoke()
                elif how == "select":
                    pat.QueryInterface(m.IUIAutomationSelectionItemPattern).Select()
                elif how == "toggle":
                    pat.QueryInterface(m.IUIAutomationTogglePattern).Toggle()
                else:
                    ec = pat.QueryInterface(m.IUIAutomationExpandCollapsePattern)
                    (ec.Collapse if ec.CurrentExpandCollapseState == 1 else ec.Expand)()
                return f"{how}d (it was covered, so used its {how} action)"
            except Exception as ex:  # noqa: BLE001
                if is_timeout(ex):              # it got the action but is still busy (e.g. opened a dialog):
                    return f"used its {how} action; the app is still busy with it"      # never do it twice
                continue
    mouse_click(x, y, button, double)
    return "clicked (it may be covered by another window)"


def set_text(node, text: str, replace: bool = True) -> str:
    if node.password:
        raise ActError("That's a password field - Buddy never types passwords. Ask the user to type it.")
    _, m = _uia()
    e = node.elem
    try:
        e.SetFocus()
    except Exception:  # noqa: BLE001
        l, t, r, b = element_alive_rect(node)
        mouse_click((l + r) / 2, (t + b) / 2)
    if replace and "\n" not in text:
        try:
            pat = e.GetCurrentPattern(m.UIA_ValuePatternId)
            if pat:
                vp = pat.QueryInterface(m.IUIAutomationValuePattern)
                if not vp.CurrentIsReadOnly:
                    vp.SetValue(text)
                    # some apps only react to real keystrokes; nudge with End so listeners see activity
                    return "set"
        except Exception as ex:  # noqa: BLE001
            if is_timeout(ex):
                raise ActError(BUSY) from None
    if replace:
        press_keys("ctrl+a")
        press_keys("delete")
    type_text(text)
    return "typed"


def type_text(text: str):
    if len(text) > 400:
        paste_text(text)
    else:
        type_unicode(text)


def paste_text(text: str):
    """Paste via the clipboard and restore whatever was there."""
    CF_UNICODETEXT = 13
    old = None
    if user32.OpenClipboard(None):
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if h:
                p = kernel32.GlobalLock(h)
                old = ctypes.wstring_at(p)
                kernel32.GlobalUnlock(h)
            user32.EmptyClipboard()
            data = text.encode("utf-16-le") + b"\0\0"
            hmem = kernel32.GlobalAlloc(0x2, len(data))
            p = kernel32.GlobalLock(hmem)
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(CF_UNICODETEXT, hmem)
        finally:
            user32.CloseClipboard()
    press_keys("ctrl+v")
    time.sleep(0.15)
    if old is not None and user32.OpenClipboard(None):
        try:
            user32.EmptyClipboard()
            data = old.encode("utf-16-le") + b"\0\0"
            hmem = kernel32.GlobalAlloc(0x2, len(data))
            p = kernel32.GlobalLock(hmem)
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(CF_UNICODETEXT, hmem)
        finally:
            user32.CloseClipboard()


def scroll_element(node, direction: str, amount: int = 5) -> str:
    if node is not None:
        l, t, r, b = element_alive_rect(node)
        x, y = (l + r) / 2, (t + b) / 2
    else:
        l, t, r, b = window_rect(user32.GetForegroundWindow())
        x, y = (l + r) / 2, (t + b) / 2
    d = direction.lower()
    clicks = -amount if d in ("down", "right") else amount
    wheel(x, y, clicks, horizontal=d in ("left", "right"))
    return f"scrolled {d}"


kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]


def foreground():
    return user32.GetForegroundWindow()


def coords_reliable() -> bool:
    return True
