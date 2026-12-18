"""Linux version of executor: clicks, typing, keys, scrolling, opening apps and focusing windows.
Uses XTest on X11 and a virtual input device (uinput) on Wayland; prefers the element's own
accessibility action when its position can't be trusted (Wayland)."""
from __future__ import annotations

import configparser
import glob
import logging
import os
import re
import shutil
import subprocess
import threading
import time

from . import linput, screen, xwin
from .atspi_tree import coords_reliable, top_windows, window_process, window_rect, window_title  # noqa: F401
from .atspi_tree import _A
from .stepwatch import Settler, small_gray

__all__ = ["ActError", "window_title", "window_rect", "top_windows", "window_process"]

log = logging.getLogger(__name__)


class ActError(Exception):
    pass


def _inj():
    try:
        return linput.injector()
    except linput.InjectError as e:
        raise ActError(str(e)) from None


# ------------------------------------------------------------------ keys
KEYS = {"enter": 28, "return": 28, "tab": 15, "esc": 1, "escape": 1, "space": 57, "backspace": 14,
        "delete": 111, "del": 111, "insert": 110, "home": 102, "end": 107, "pageup": 104, "pgup": 104,
        "pagedown": 109, "pgdn": 109, "left": 105, "up": 103, "right": 106, "down": 108, "ctrl": 29,
        "control": 29, "alt": 56, "altgr": 100, "shift": 42, "win": 125, "super": 125, "meta": 125,
        "windows": 125, "capslock": 58, "printscreen": 99, "menu": 127, "apps": 127, "plus": 13, "minus": 12,
        "comma": 51, "period": 52, "volumeup": 115, "volumedown": 114, "mute": 113, "playpause": 164,
        "nexttrack": 163, "prevtrack": 165}
for _i in range(1, 13):
    KEYS[f"f{_i}"] = (59 + _i - 1) if _i <= 10 else (87 + _i - 11)
# US layout: char -> (evdev code, needs shift)
_US = {}
for _row, _start in (("1234567890", 2), ("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    for _k, _c in enumerate(_row):
        _US[_c] = (_start + _k, False)
        if _c.isalpha():
            _US[_c.upper()] = (_start + _k, True)
for _c, _code in zip("!@#$%^&*()", range(2, 12)):
    _US[_c] = (_code, True)
for _c, (_code, _sh) in {" ": (57, False), "-": (12, False), "_": (12, True), "=": (13, False), "+": (13, True),
                         "[": (26, False), "{": (26, True), "]": (27, False), "}": (27, True), ";": (39, False),
                         ":": (39, True), "'": (40, False), '"': (40, True), "`": (41, False), "~": (41, True),
                         "\\": (43, False), "|": (43, True), ",": (51, False), "<": (51, True), ".": (52, False),
                         ">": (52, True), "/": (53, False), "?": (53, True), "\n": (28, False),
                         "\t": (15, False)}.items():
    _US[_c] = (_code, _sh)


def _tap(code: int, mods=()):
    inj = _inj()
    for m in mods:
        inj.key_ev(m, True)
    inj.key_ev(code, True)
    inj.key_ev(code, False)
    for m in reversed(mods):
        inj.key_ev(m, False)


def press_keys(combo: str):
    """'ctrl+shift+s', 'enter', 'alt+f4', 'super', 'a'."""
    parts = [p.strip().lower() for p in re.split(r"\+(?!$)", combo.replace(" ", "")) if p.strip()]
    codes = []
    for p in parts:
        if p in KEYS:
            codes.append(KEYS[p])
        elif len(p) == 1 and p in _US:
            codes.append(_US[p][0])
        else:
            raise ActError(f"unknown key '{p}'")
    inj = _inj()
    for c in codes:
        inj.key_ev(c, True)
    for c in reversed(codes):
        inj.key_ev(c, False)


def type_unicode(text: str):
    """Type plain US-keyboard characters as keys; anything else goes through the clipboard."""
    text = text.replace("\r\n", "\n")
    if not all(c in _US for c in text):
        paste_text(text)
        return
    for c in text:
        code, shift = _US[c]
        _tap(code, (42,) if shift else ())
        time.sleep(0.004)


def type_text(text: str):
    if len(text) > 400:
        paste_text(text)
    else:
        type_unicode(text)


def paste_text(text: str):
    old = linput.get_clipboard()
    if not linput.set_clipboard(text):
        raise ActError("couldn't use the clipboard to type this (install xclip or wl-clipboard)")
    time.sleep(0.05)
    term = "term" in (window_process(xwin.active_window()) or "").lower()
    press_keys("ctrl+shift+v" if term else "ctrl+v")
    time.sleep(0.15)
    if old is not None:
        linput.set_clipboard(old)


# ------------------------------------------------------------------ mouse
def mouse_move(x: float, y: float):
    _inj().move(x, y)


def mouse_click(x: float, y: float, button: str = "left", double: bool = False):
    inj = _inj()
    b = "r" if button == "right" else "l"
    inj.move(x, y)
    time.sleep(0.02)
    for _ in range(2 if double else 1):
        inj.button(b, True)
        inj.button(b, False)
        time.sleep(0.05)


def mouse_drag(x1, y1, x2, y2, steps: int = 12):
    inj = _inj()
    inj.move(x1, y1)
    inj.button("l", True)
    for k in range(1, steps + 1):
        time.sleep(0.012)
        inj.move(x1 + (x2 - x1) * k / steps, y1 + (y2 - y1) * k / steps)
    time.sleep(0.03)
    inj.button("l", False)


def wheel(x, y, clicks: int, horizontal: bool = False):
    inj = _inj()
    if x is not None:
        inj.move(x, y)
    inj.wheel(clicks, horizontal)


# ------------------------------------------------------------------ windows
def focus_window(w) -> bool:
    return xwin.focus_window(w)


def find_window(text: str, own_pids=()):
    low = text.lower()
    for h, t, p in top_windows(25, own_pids):
        if low in t.lower() or low == (p or "").lower():
            return h
    return None


def is_elevated_window(w) -> bool:
    """Root-owned GUI windows (pkexec dialogs, etc.)."""
    if not isinstance(w, int):
        return False
    pid = xwin.window_pid(w)
    try:
        return pid > 0 and os.stat(f"/proc/{pid}").st_uid == 0 and os.getuid() != 0
    except OSError:
        return False


# ------------------------------------------------------------------ apps
_apps: dict[str, str] = {}
_apps_ready = threading.Event()


def _load_apps():
    dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/share/applications",
            "/usr/local/share/applications", "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
    lang = (os.environ.get("LANG") or "en").split("_")[0]
    for d in dirs:
        for path in glob.glob(os.path.join(d, "*.desktop")):
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cp.read(path, encoding="utf-8")
                e = cp["Desktop Entry"]
            except Exception:  # noqa: BLE001
                continue
            if e.get("NoDisplay", "false").lower() == "true" or e.get("Type", "Application") != "Application":
                continue
            did = os.path.basename(path)[:-8]
            for key in ("Name", f"Name[{lang}]", "GenericName", "Keywords"):
                for n in (e.get(key) or "").split(";"):
                    if n.strip():
                        _apps.setdefault(n.strip().lower(), did)
            _apps.setdefault(did.lower(), did)
    _apps_ready.set()


threading.Thread(target=_load_apps, daemon=True).start()


def _launch(desktop_id: str):
    if shutil.which("gtk-launch"):
        subprocess.Popen(["gtk-launch", desktop_id], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif shutil.which("gio"):
        for d in ("/usr/share/applications", os.path.expanduser("~/.local/share/applications")):
            p = os.path.join(d, desktop_id + ".desktop")
            if os.path.exists(p):
                subprocess.Popen(["gio", "launch", p], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
        raise ActError(f"can't start {desktop_id}")
    else:
        raise ActError("no app launcher found (gtk-launch)")


def open_target(target: str, own_pids=()) -> str:
    """App name, file/folder path or URL. Returns a short description."""
    t = target.strip().strip('"')
    before = {_wkey(h) for h, _, _ in top_windows(30, own_pids)}
    path = os.path.expandvars(os.path.expanduser(t))
    if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) or os.path.exists(path):
        subprocess.Popen(["xdg-open", path if os.path.exists(path) else t], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        how = f"opened {t}"
    else:
        _apps_ready.wait(8)
        low = t.lower()
        cands = [n for n in _apps if n == low] or [n for n in _apps if n.startswith(low)] or \
            [n for n in _apps if low in n]
        if cands:
            name = sorted(cands, key=len)[0]
            _launch(_apps[name])
            how = f"started {name}"
        elif shutil.which(low):
            subprocess.Popen([low], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            how = f"ran {low}"
        else:
            raise ActError(f'no app called "{t}" is installed')
    key = re.sub(r"[^a-z0-9]", "", t.lower().split("/")[-1].split(".")[0])[:12]
    for i in range(50):
        time.sleep(0.1)
        fg = xwin.active_window()
        title = xwin.window_title(fg) if fg else ""
        if not title:
            continue
        if _wkey(fg) not in before:
            return how + f'; window "{title[:60]}" is in front'
        proc = re.sub(r"[^a-z0-9]", "", (xwin.window_process(fg) or "").lower())
        if i >= 4 and key and (key in proc or key in re.sub(r"[^a-z0-9]", "", title.lower())):
            return how + f'; its window "{title[:60]}" is in front'
    return how + " (no new window appeared yet)"


def _wkey(w):
    if isinstance(w, int) or w is None:
        return w
    try:
        return (w.get_process_id(), w.get_name())
    except Exception:  # noqa: BLE001
        return id(w)


# ------------------------------------------------------------------ settle
def wait_settle(hwnd=None, min_s=0.15, max_s=3.0) -> float:
    t0 = time.monotonic()
    if not screen.fast():
        time.sleep(max(min_s, min(max_s, 0.7)))      # can't watch pixels cheaply on Wayland
        return time.monotonic() - t0
    st = Settler(min_s=min_s, max_s=max_s, thresh=0.004)
    st.start()
    while True:
        h = hwnd or xwin.active_window()
        l, t, r, b = window_rect(h) if h else (0, 0, 0, 0)
        if r - l < 10 or b - t < 10:
            time.sleep(0.05)
            if time.monotonic() - t0 > max_s:
                break
            continue
        img = screen.grab_rect(l, t, r - l, b - t)
        if st.feed(small_gray(img.tobytes("raw", "BGRX"), img.width, img.height)):
            break
        time.sleep(0.05)
    return time.monotonic() - t0


# ------------------------------------------------------------------ element actions
_ACTION_NAMES = ("click", "press", "activate", "jump", "toggle", "select", "open", "expand or contract")


def _do_action(e) -> str | None:
    from .atspi_tree import _A
    A = _A()
    try:
        if e.get_action_iface() is None:
            return None
        names = [(A.Action.get_action_name(e, i) or "").lower() for i in range(A.Action.get_n_actions(e))]
        for want in _ACTION_NAMES:
            if want in names:
                A.Action.do_action(e, names.index(want))
                return want
        if names:
            A.Action.do_action(e, 0)
            return names[0] or "activate"
    except Exception:  # noqa: BLE001
        return None
    return None


def element_alive_rect(node):
    from .atspi_tree import _A
    A = _A()
    try:
        r = node.elem.get_extents(A.CoordType.SCREEN)
        rect = (r.x, r.y, r.x + r.width, r.y + r.height)
    except Exception:
        raise ActError(f"{node.id} is gone (the screen changed) - look again") from None
    if rect[2] - rect[0] < 1:
        raise ActError(f"{node.id} is not visible any more")
    return rect


def click_element(node, button="left", double=False, prefer="mouse") -> str:
    if coords_reliable() and prefer == "mouse":
        l, t, r, b = element_alive_rect(node)
        mouse_click((l + r) / 2, (t + b) / 2, button, double)
        return "clicked"
    if button == "left" and not double:
        how = _do_action(node.elem)
        if how:
            return f"{how}ed" if not how.endswith("e") else f"{how}d"
    if coords_reliable():
        l, t, r, b = element_alive_rect(node)
        mouse_click((l + r) / 2, (t + b) / 2, button, double)
        return "clicked"
    try:
        _A().Component.grab_focus(node.elem)
        press_keys("shift+f10" if button == "right" else "enter")
        return "focused it and pressed " + ("the menu key" if button == "right" else "Enter")
    except Exception:  # noqa: BLE001
        raise ActError("can't click that here (its position isn't known on this desktop) - try screenshot "
                       "and click_xy") from None


def set_text(node, text: str, replace: bool = True) -> str:
    if node.password:
        raise ActError("That's a password field - Buddy never types passwords. Ask the user to type it.")
    e = node.elem
    A = _A()
    try:
        A.Component.grab_focus(e)
    except Exception:  # noqa: BLE001
        if coords_reliable():
            l, t, r, b = element_alive_rect(node)
            mouse_click((l + r) / 2, (t + b) / 2)
    time.sleep(0.05)
    if replace and "\n" not in text:
        try:
            if e.get_editable_text_iface() is not None and A.EditableText.set_text_contents(e, text):
                return "set"
        except Exception:  # noqa: BLE001
            pass
    if replace:
        press_keys("ctrl+a")
        press_keys("delete")
    type_text(text)
    return "typed"


def scroll_element(node, direction: str, amount: int = 5) -> str:
    x = y = None
    if node is not None and coords_reliable():
        l, t, r, b = element_alive_rect(node)
        x, y = (l + r) / 2, (t + b) / 2
    elif coords_reliable():
        w = xwin.active_window()
        if w:
            l, t, r, b = window_rect(w)
            x, y = (l + r) / 2, (t + b) / 2
    d = direction.lower()
    clicks = -amount if d in ("down", "right") else amount
    wheel(x, y, clicks, horizontal=d in ("left", "right"))
    return f"scrolled {d}"


def foreground():
    return xwin.active_window()
