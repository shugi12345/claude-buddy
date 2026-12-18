"""Linux input: listen to the keyboard/mouse globally and inject clicks/keys.

Listening, best first:
  evdev   - reads /dev/input directly. Works on X11 and Wayland; needs the user in the 'input' group.
  xrecord - X11 RECORD extension. Works on X11 sessions only (on Wayland it only sees X apps).
Injecting:
  xtest   - X11 sessions (exact coordinates, no setup).
  uinput  - a virtual keyboard+mouse in the kernel; works on Wayland. Needs write access to /dev/uinput
            (the installer adds a udev rule for the 'input' group).
Key codes are translated to Windows virtual-key numbers so the hold-to-talk logic is shared.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import select
import shutil
import subprocess
import threading
import time

from .plat import is_wayland

log = logging.getLogger(__name__)
VIRTUAL_NAME = "claude-buddy-virtual"

# ------------------------------------------------------------------ key code mapping (evdev code -> VK)
_EV2VK = {1: 0x1B, 14: 0x08, 15: 0x09, 28: 0x0D, 29: 0xA2, 97: 0xA3, 42: 0xA0, 54: 0xA1, 56: 0xA4, 100: 0xA5,
          125: 0x5B, 126: 0x5C, 57: 0x20, 58: 0x14, 41: 0xC0, 12: 0xBD, 13: 0xBB, 26: 0xDB, 27: 0xDD,
          39: 0xBA, 40: 0xDE, 51: 0xBC, 52: 0xBE, 53: 0xBF, 43: 0xDC, 110: 0x2D, 111: 0x2E, 102: 0x24,
          107: 0x23, 104: 0x21, 109: 0x22, 103: 0x26, 108: 0x28, 105: 0x25, 106: 0x27, 127: 0x5D,
          99: 0x2C, 119: 0x13, 113: 0xAD, 114: 0xAE, 115: 0xAF, 164: 0xB3, 163: 0xB0, 165: 0xB1}
for _i, _c in enumerate("1234567890"):
    _EV2VK[2 + _i] = ord(_c)
for _row, _start in (("QWERTYUIOP", 16), ("ASDFGHJKL", 30), ("ZXCVBNM", 44)):
    for _i, _c in enumerate(_row):
        _EV2VK[_start + _i] = ord(_c)
for _i in range(10):
    _EV2VK[59 + _i] = 0x70 + _i            # F1..F10
_EV2VK[87], _EV2VK[88] = 0x7A, 0x7B       # F11, F12
for _i in range(12):
    _EV2VK[183 + _i] = 0x7C + _i          # F13..F24
_VK2EV = {}
for _k, _v in _EV2VK.items():
    _VK2EV.setdefault(_v, _k)
_VK2EV.update({0x11: 29, 0x12: 56, 0x10: 42})      # generic ctrl/alt/shift -> left keys
BTN = {0x110: "l", 0x111: "r", 0x112: "m"}


def ev_to_vk(code: int) -> int:
    return _EV2VK.get(code, 0x100 + code)


def vk_to_ev(vk: int) -> int | None:
    return _VK2EV.get(vk)


# ------------------------------------------------------------------ capability checks
def evdev_ok() -> bool:
    if importlib.util.find_spec("evdev") is None:
        return False
    try:
        return any(os.access(os.path.join("/dev/input", n), os.R_OK)
                   for n in os.listdir("/dev/input") if n.startswith("event"))
    except OSError:
        return False


def uinput_ok() -> bool:
    if importlib.util.find_spec("evdev") is None:
        return False
    return os.access("/dev/uinput", os.W_OK)


def xrecord_ok() -> bool:
    if is_wayland() or not os.environ.get("DISPLAY"):
        return False
    try:
        from Xlib import display
        d = display.Display()
        ok = d.has_extension("RECORD")
        d.close()
        return ok
    except Exception:  # noqa: BLE001
        return False


def listen_backend() -> str:
    """'evdev', 'xrecord' or '' (nothing can see global input)."""
    if os.environ.get("CLAUDEBUDDY_INPUT") in ("evdev", "xrecord", "none"):
        b = os.environ["CLAUDEBUDDY_INPUT"]
        return "" if b == "none" else b
    if evdev_ok():
        return "evdev"
    if xrecord_ok():
        return "xrecord"
    return ""


def inject_backend() -> str:
    """'xtest', 'uinput' or ''."""
    if not is_wayland() and os.environ.get("DISPLAY"):
        return "xtest"
    if uinput_ok():
        return "uinput"
    return ""


# ------------------------------------------------------------------ listeners
class EvdevSource:
    """Reads every keyboard / mouse / touchpad. cb(kind, *args) is called on this thread:
       ("key", vk, down, injected) ("move", dx, dy, injected) ("button", 'l'|'r'|'m'|'wheel', down, injected)"""

    def __init__(self, cb):
        self.cb = cb
        self.devs: dict = {}
        self._stop = threading.Event()
        self._abs: dict = {}
        threading.Thread(target=self._run, daemon=True, name="evdev").start()

    def _scan(self):
        import evdev
        from evdev import ecodes as e
        for path in evdev.list_devices():
            if path in self.devs:
                continue
            try:
                d = evdev.InputDevice(path)
                caps = d.capabilities()
            except OSError:
                continue
            keys = set(caps.get(e.EV_KEY, []))
            rel = set(caps.get(e.EV_REL, []))
            absx = dict(caps.get(e.EV_ABS, []))
            useful = (e.KEY_A in keys and e.KEY_LEFTCTRL in keys) or e.REL_X in rel or \
                     (e.ABS_X in absx and e.BTN_TOUCH in keys)
            if not useful:
                d.close()
                continue
            self.devs[path] = d
            if e.ABS_X in absx:
                ax = absx[e.ABS_X]
                span = max(1, ax.max - ax.min)
                self._abs[d.fd] = {"scale": 1600.0 / span, "x": None, "y": None, "touch": False}
            log.info("input device: %s (%s)", d.name, path)

    def _run(self):
        from evdev import ecodes as e
        last_scan = 0.0
        while not self._stop.is_set():
            if time.monotonic() - last_scan > 3:
                try:
                    self._scan()
                except Exception as ex:  # noqa: BLE001
                    log.warning("device scan failed: %s", ex)
                last_scan = time.monotonic()
            fds = {d.fd: (p, d) for p, d in self.devs.items()}
            if not fds:
                time.sleep(1)
                continue
            try:
                r, _, _ = select.select(list(fds), [], [], 1.0)
            except (OSError, ValueError):
                r = []
            for fd in r:
                path, d = fds[fd]
                injected = d.name == VIRTUAL_NAME
                try:
                    events = list(d.read())
                except OSError:
                    self.devs.pop(path, None)
                    continue
                dx = dy = 0
                st = self._abs.get(fd)
                for ev in events:
                    try:
                        if ev.type == e.EV_KEY:
                            if ev.code in BTN:
                                if ev.value in (0, 1):
                                    self.cb("button", BTN[ev.code], ev.value == 1, injected)
                            elif ev.code == e.BTN_TOUCH and st is not None:
                                st["touch"] = ev.value == 1
                                st["x"] = st["y"] = None
                            elif ev.code < 0x100 and ev.value in (0, 1):
                                self.cb("key", ev_to_vk(ev.code), ev.value == 1, injected)
                        elif ev.type == e.EV_REL:
                            if ev.code == e.REL_X:
                                dx += ev.value
                            elif ev.code == e.REL_Y:
                                dy += ev.value
                            elif ev.code in (e.REL_WHEEL, e.REL_HWHEEL):
                                self.cb("button", "wheel", True, injected)
                        elif ev.type == e.EV_ABS and st is not None and st["touch"]:
                            if ev.code == e.ABS_X:
                                if st["x"] is not None:
                                    dx += (ev.value - st["x"]) * st["scale"]
                                st["x"] = ev.value
                            elif ev.code == e.ABS_Y:
                                if st["y"] is not None:
                                    dy += (ev.value - st["y"]) * st["scale"]
                                st["y"] = ev.value
                    except Exception:  # noqa: BLE001
                        continue
                if dx or dy:
                    self.cb("move", dx, dy, injected)

    def close(self):
        self._stop.set()
        for d in list(self.devs.values()):
            try:
                d.close()
            except OSError:
                pass


class XRecordSource:
    """X11 RECORD: all key/button/motion events with real root coordinates.
       cb: ("key", vk, down, False) ("pos", x, y, False) ("button", kind, down, False, x, y)"""

    def __init__(self, cb):
        self.cb = cb
        self.ctx = None
        self._ctl = None
        threading.Thread(target=self._run, daemon=True, name="xrecord").start()

    def _run(self):
        from Xlib import X, display
        from Xlib.ext import record
        from Xlib.protocol import rq
        self._ctl = display.Display()
        data_d = display.Display()
        self.ctx = self._ctl.record_create_context(0, [record.AllClients], [{
            "core_requests": (0, 0), "core_replies": (0, 0), "ext_requests": (0, 0, 0, 0),
            "ext_replies": (0, 0, 0, 0), "delivered_events": (0, 0),
            "device_events": (X.KeyPress, X.MotionNotify), "errors": (0, 0),
            "client_started": False, "client_died": False}])
        self._ctl.sync()

        def handler(reply):
            if reply.category != record.FromServer or reply.client_swapped or not len(reply.data) \
                    or reply.data[0] < 2:
                return
            data = reply.data
            while len(data):
                ev, data = rq.EventField(None).parse_binary_value(data, data_d.display, None, None)
                try:
                    if ev.type in (X.KeyPress, X.KeyRelease):
                        self.cb("key", ev_to_vk(ev.detail - 8), ev.type == X.KeyPress, False)
                    elif ev.type == X.MotionNotify:
                        self.cb("pos", ev.root_x, ev.root_y, False)
                    elif ev.type in (X.ButtonPress, X.ButtonRelease):
                        kind = {1: "l", 2: "m", 3: "r"}.get(ev.detail, "wheel")
                        if kind == "wheel" and ev.type == X.ButtonRelease:
                            continue
                        self.cb("button", kind, ev.type == X.ButtonPress, False, ev.root_x, ev.root_y)
                except Exception:  # noqa: BLE001
                    continue

        try:
            data_d.record_enable_context(self.ctx, handler)
        except Exception as e:  # noqa: BLE001
            log.warning("xrecord stopped: %s", e)

    def close(self):
        try:
            if self._ctl is not None and self.ctx is not None:
                self._ctl.record_disable_context(self.ctx)
                self._ctl.flush()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ injectors
class InjectError(RuntimeError):
    pass


class XTestInjector:
    def __init__(self):
        from Xlib import display
        self.d = display.Display()
        if not self.d.has_extension("XTEST"):
            raise InjectError("the X server has no XTEST extension")

    def _fake(self, typ, detail, x=None, y=None):
        from Xlib.ext import xtest
        if x is None:
            xtest.fake_input(self.d, typ, detail)
        else:
            xtest.fake_input(self.d, typ, x=int(x), y=int(y))

    def move(self, x, y):
        from Xlib import X
        self._fake(X.MotionNotify, 0, x, y)
        self.d.sync()

    def button(self, b: str, down: bool):
        from Xlib import X
        self._fake(X.ButtonPress if down else X.ButtonRelease, {"l": 1, "m": 2, "r": 3}[b])
        self.d.sync()

    def wheel(self, clicks: int, horizontal=False):
        from Xlib import X
        btn = (6 if clicks > 0 else 7) if horizontal else (4 if clicks > 0 else 5)
        for _ in range(abs(int(clicks))):
            self._fake(X.ButtonPress, btn)
            self._fake(X.ButtonRelease, btn)
        self.d.sync()

    def key_ev(self, ev_code: int, down: bool):
        from Xlib import X
        self._fake(X.KeyPress if down else X.KeyRelease, ev_code + 8)
        self.d.sync()

    def close(self):
        try:
            self.d.close()
        except Exception:  # noqa: BLE001
            pass


class UInputInjector:
    def __init__(self):
        from evdev import AbsInfo, UInput
        from evdev import ecodes as e
        from ._winutil_linux import desktop_bounds
        self.bounds = desktop_bounds()
        _, _, w, h = self.bounds
        keys = [k for k in range(1, 249)] + [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]
        caps = {e.EV_KEY: keys, e.EV_REL: [e.REL_WHEEL, e.REL_HWHEEL],
                e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, max(1, w - 1), 0, 0, 0)),
                           (e.ABS_Y, AbsInfo(0, 0, max(1, h - 1), 0, 0, 0))]}
        try:
            self.ui = UInput(caps, name=VIRTUAL_NAME)
        except Exception as ex:  # noqa: BLE001
            raise InjectError(f"can't create a virtual input device: {ex}") from ex
        self.e = e
        time.sleep(0.25)     # the compositor needs a moment to pick up a new device

    def move(self, x, y):
        bl, bt, _, _ = self.bounds
        self.ui.write(self.e.EV_ABS, self.e.ABS_X, int(x - bl))
        self.ui.write(self.e.EV_ABS, self.e.ABS_Y, int(y - bt))
        self.ui.syn()

    def button(self, b: str, down: bool):
        code = {"l": self.e.BTN_LEFT, "r": self.e.BTN_RIGHT, "m": self.e.BTN_MIDDLE}[b]
        self.ui.write(self.e.EV_KEY, code, 1 if down else 0)
        self.ui.syn()

    def wheel(self, clicks: int, horizontal=False):
        self.ui.write(self.e.EV_REL, self.e.REL_HWHEEL if horizontal else self.e.REL_WHEEL, int(clicks))
        self.ui.syn()

    def key_ev(self, ev_code: int, down: bool):
        self.ui.write(self.e.EV_KEY, ev_code, 1 if down else 0)
        self.ui.syn()

    def close(self):
        try:
            self.ui.close()
        except Exception:  # noqa: BLE001
            pass


_inj = None


def injector():
    """The process-wide injector (created on first use)."""
    global _inj
    if _inj is None:
        b = inject_backend()
        if b == "xtest":
            _inj = XTestInjector()
        elif b == "uinput":
            _inj = UInputInjector()
        else:
            raise InjectError("Buddy can't press keys or click on this Wayland desktop yet: run the installer's "
                              "'full control' step (it lets Buddy use a virtual keyboard and mouse), then log out "
                              "and back in.")
    return _inj


# ------------------------------------------------------------------ clipboard
def set_clipboard(text: str) -> bool:
    for argv in ((["wl-copy"] if is_wayland() else []), ["xclip", "-selection", "clipboard"],
                 ["xsel", "--clipboard", "--input"]):
        if argv and shutil.which(argv[0]):
            try:
                subprocess.run(argv, input=text.encode("utf-8"), timeout=5, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def get_clipboard() -> str | None:
    for argv in ((["wl-paste", "--no-newline"] if is_wayland() else []),
                 ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
        if argv and shutil.which(argv[0]):
            try:
                p = subprocess.run(argv, capture_output=True, timeout=5)
                if p.returncode == 0:
                    return p.stdout.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                continue
    return None
