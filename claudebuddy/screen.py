"""Grab screen pixels on every platform.

Windows and Linux/X11: mss (fast). Linux/Wayland: apps can't read the screen directly, so we ask the
desktop's screenshot service (xdg-desktop-portal), which is slower (~0.3-1 s) and may show a one-time
permission prompt. Windows hides Buddy's own windows from captures itself; on Linux we fade them out for
the moment of the grab.
"""
from __future__ import annotations

import contextlib
import logging
import os
import secrets
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from PIL import Image

from .plat import IS_LINUX, is_wayland

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: dict = {"t": 0.0, "img": None}


def fast() -> bool:
    """True if grabbing is cheap enough to poll many times a second."""
    return not (IS_LINUX and is_wayland())


def _mss():
    """A grabber for one use (creating it costs next to nothing, and it is tied to its thread and display)."""
    import mss
    return getattr(mss, "MSS", mss.mss)()       # mss.mss is deprecated in newer versions


def _to_image(raw) -> Image.Image:
    return Image.frombuffer("RGB", raw.size, raw.raw, "raw", "BGRX", 0, 1)


def grab_small_gray(left: int, top: int, width: int, height: int, step: int = 8) -> np.ndarray:
    """Every step-th pixel in gray, to notice changes: stepwatch.small_gray() without building an image first.
    Any thread on Windows; the GUI thread on Linux."""
    from .stepwatch import small_gray
    if fast():
        with _hidden_own(), _mss() as sct:
            raw = sct.grab({"left": int(left), "top": int(top), "width": int(width), "height": int(height)})
        return small_gray(raw.raw, raw.width, raw.height, step)
    img = grab_rect(left, top, width, height)
    return small_gray(img.tobytes("raw", "BGRX"), img.width, img.height, step)


def grab_rect(left: int, top: int, width: int, height: int) -> Image.Image:
    """RGB image of a rectangle in physical/root pixels."""
    if fast():
        with _hidden_own(), _mss() as sct:
            raw = sct.grab({"left": int(left), "top": int(top), "width": int(width), "height": int(height)})
        return _to_image(raw)
    full = _portal_full()
    from ._winutil_linux import desktop_bounds
    bl, bt, bw, bh = desktop_bounds()
    sx, sy = full.width / max(1, bw), full.height / max(1, bh)
    box = (round((left - bl) * sx), round((top - bt) * sy), round((left - bl + width) * sx),
           round((top - bt + height) * sy))
    img = full.crop(box)
    if img.size != (width, height):
        img = img.resize((max(1, int(width)), max(1, int(height))), Image.LANCZOS)
    return img


def grab_all() -> tuple[Image.Image, tuple[int, int]]:
    """The whole desktop and its top-left in physical/root pixels."""
    if fast():
        with _hidden_own(), _mss() as sct:
            m = sct.monitors[0]
            raw = sct.grab(m)
        return _to_image(raw), (m["left"], m["top"])
    from ._winutil_linux import desktop_bounds
    bl, bt, bw, bh = desktop_bounds()
    return grab_rect(bl, bt, bw, bh), (bl, bt)


# ------------------------------------------------------------------ hide our own windows (Linux)
@contextlib.contextmanager
def _hidden_own():
    if not IS_LINUX:
        yield
        return
    faded = []
    try:
        from PySide6.QtCore import QCoreApplication, QThread
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and QThread.currentThread() is app.thread():
            for w in app.topLevelWidgets():
                if w.isVisible() and w.windowOpacity() > 0:
                    faded.append((w, w.windowOpacity()))
                    w.setWindowOpacity(0.0)
            if faded:
                QCoreApplication.processEvents()
                time.sleep(0.06)
    except Exception:  # noqa: BLE001
        pass
    try:
        yield
    finally:
        for w, op in faded:
            try:
                w.setWindowOpacity(op)
            except Exception:  # noqa: BLE001
                pass


# ------------------------------------------------------------------ Wayland portal
class PortalError(RuntimeError):
    pass


def _portal_full() -> Image.Image:
    with _lock:
        if _cache["img"] is not None and time.monotonic() - _cache["t"] < 0.25:
            return _cache["img"]
        with _hidden_own():
            img = _portal_screenshot()
        _cache.update(t=time.monotonic(), img=img)
        return img


def _portal_screenshot(timeout: float = 30) -> Image.Image:
    try:
        from jeepney import DBusAddress, MatchRule, message_bus, new_method_call
        from jeepney.io.blocking import Proxy, open_dbus_connection
    except ImportError as e:
        raise PortalError("the 'jeepney' package is missing") from e
    conn = open_dbus_connection(bus="SESSION")
    try:
        token = "cb" + secrets.token_hex(6)
        sender = conn.unique_name[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request", member="Response", path=path)
        Proxy(message_bus, conn).AddMatch(rule)
        with conn.filter(rule) as q:
            addr = DBusAddress("/org/freedesktop/portal/desktop", bus_name="org.freedesktop.portal.Desktop",
                               interface="org.freedesktop.portal.Screenshot")
            msg = new_method_call(addr, "Screenshot", "sa{sv}",
                                  ("", {"handle_token": ("s", token), "interactive": ("b", False)}))
            reply = conn.send_and_get_reply(msg, timeout=timeout)
            if reply.header.message_type.name == "error":
                raise PortalError(f"screenshot service error: {reply.body}")
            sig = conn.recv_until_filtered(q, timeout=timeout)
        code, results = sig.body
        if code != 0:
            raise PortalError("the screenshot was refused (allow Claude Buddy to take screenshots)")
        uri = results.get("uri", ("s", ""))[1]
        p = unquote(urlparse(uri).path)
        img = Image.open(p).convert("RGB")
        img.load()
        _cleanup(p)
        return img
    finally:
        conn.close()


def _cleanup(path: str):
    """The portal saves a file (often in ~/Pictures); remove what it made for us."""
    try:
        base = os.path.basename(path).lower()
        if base.startswith("screenshot") and base.endswith(".png") and \
                time.time() - os.path.getmtime(path) < 120:
            os.remove(path)
    except OSError:
        pass
