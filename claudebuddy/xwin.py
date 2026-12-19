"""Linux window helpers. X11: EWMH through python-xlib. Wayland: apps can't see other windows, so the
active window / titles come from the accessibility bus (AT-SPI) and focusing a window isn't possible."""
from __future__ import annotations

import logging
import os
import time

from .plat import is_wayland

log = logging.getLogger(__name__)


def _d():
    from ._winutil_linux import xdisplay
    return xdisplay()


def _atom(d, name):
    return d.intern_atom(name)


def _prop(d, win, name, typ=None):
    from Xlib import X
    try:
        p = win.get_full_property(_atom(d, name), typ if typ is not None else X.AnyPropertyType)
        return p.value if p else None
    except Exception:  # noqa: BLE001
        return None


def _wobj(d, wid):
    return d.create_resource_object("window", int(wid))


# ------------------------------------------------------------------ X11
def window_title(wid) -> str:
    if is_wayland() or not isinstance(wid, int):
        return _atspi_title(wid)
    d = _d()
    if d is None or not wid:
        return ""
    w = _wobj(d, wid)
    v = _prop(d, w, "_NET_WM_NAME", _atom(d, "UTF8_STRING"))
    if v is None:
        v = _prop(d, w, "WM_NAME")
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v or "")


def window_pid(wid) -> int:
    d = _d()
    if d is None or not isinstance(wid, int) or not wid:
        return 0
    v = _prop(d, _wobj(d, wid), "_NET_WM_PID")
    return int(v[0]) if v is not None and len(v) else 0


def window_process(wid) -> str:
    if is_wayland() or not isinstance(wid, int):
        try:
            return (wid.get_application().get_name() or "") if wid is not None else ""
        except Exception:  # noqa: BLE001
            return ""
    pid = window_pid(wid)
    if not pid:
        d = _d()
        v = _prop(d, _wobj(d, wid), "WM_CLASS") if d is not None else None
        if isinstance(v, bytes):
            parts = [p for p in v.decode("utf-8", "replace").split("\0") if p]
            return parts[-1] if parts else ""
        return ""
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def active_window():
    if is_wayland():
        return _atspi_active_frame()
    d = _d()
    if d is None:
        return 0
    v = _prop(d, d.screen().root, "_NET_ACTIVE_WINDOW")
    return int(v[0]) if v is not None and len(v) else 0


def active_title() -> str:
    return window_title(active_window())


def window_rect(wid) -> tuple[int, int, int, int]:
    """Outer rectangle (with the title bar) in root pixels."""
    if is_wayland() or not isinstance(wid, int):
        try:
            from gi.repository import Atspi
            e = wid.get_extents(Atspi.CoordType.SCREEN)
            return e.x, e.y, e.x + e.width, e.y + e.height
        except Exception:  # noqa: BLE001
            from ._winutil_linux import monitor_at, cursor_pos
            m = monitor_at(*cursor_pos())
            return m["left"], m["top"], m["left"] + m["width"], m["top"] + m["height"]
    d = _d()
    if d is None or not wid:
        return 0, 0, 0, 0
    try:
        w = _wobj(d, wid)
        g = w.get_geometry()
        t = w.translate_coords(d.screen().root, 0, 0)
        x, y = -t.x, -t.y
        ext = _prop(d, w, "_NET_FRAME_EXTENTS")
        l, r, top, b = (list(ext) + [0, 0, 0, 0])[:4] if ext is not None else (0, 0, 0, 0)
        return x - l, y - top, x + g.width + r, y + g.height + b
    except Exception:  # noqa: BLE001
        return 0, 0, 0, 0


def top_windows(limit: int = 10, skip_pids: tuple = ()) -> list:
    """Visible, titled top-level windows, front first: [(wid, title, process)]."""
    if is_wayland():
        return _atspi_windows(limit)
    d = _d()
    if d is None:
        return []
    root = d.screen().root
    ids = _prop(d, root, "_NET_CLIENT_LIST_STACKING") or _prop(d, root, "_NET_CLIENT_LIST")
    if ids is None:
        return []
    out, seen = [], set()
    own = set(skip_pids) | {os.getpid()}
    for wid in reversed(list(ids)):
        wid = int(wid)
        w = _wobj(d, wid)
        state = _prop(d, w, "_NET_WM_STATE") or []
        if _atom(d, "_NET_WM_STATE_HIDDEN") in list(state):
            continue
        wtype = _prop(d, w, "_NET_WM_WINDOW_TYPE") or []
        if wtype is not None and len(wtype) and _atom(d, "_NET_WM_WINDOW_TYPE_NORMAL") not in list(wtype) \
                and _atom(d, "_NET_WM_WINDOW_TYPE_DIALOG") not in list(wtype):
            continue
        if window_pid(wid) in own:
            continue
        title = window_title(wid)
        if not title:
            continue
        proc = window_process(wid)
        if (title, proc) in seen:
            continue
        seen.add((title, proc))
        out.append((wid, title, proc))
        if len(out) >= limit:
            break
    return out


def focus_window(wid) -> bool:
    if is_wayland() or not isinstance(wid, int):
        return False
    d = _d()
    if d is None or not wid:
        return False
    from Xlib import X
    from Xlib.protocol import event
    root = d.screen().root
    w = _wobj(d, wid)
    try:
        desk = _prop(d, w, "_NET_WM_DESKTOP")
        if desk is not None and len(desk):
            ev = event.ClientMessage(window=root, client_type=_atom(d, "_NET_CURRENT_DESKTOP"),
                                     data=(32, [int(desk[0]), X.CurrentTime, 0, 0, 0]))
            root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        ev = event.ClientMessage(window=w, client_type=_atom(d, "_NET_ACTIVE_WINDOW"),
                                 data=(32, [2, X.CurrentTime, 0, 0, 0]))
        root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        w.map()
        d.flush()
    except Exception as e:  # noqa: BLE001
        log.info("focus failed: %s", e)
        return False
    for _ in range(25):
        if active_window() == wid:
            return True
        time.sleep(0.02)
    return active_window() == wid


# ------------------------------------------------------------------ Wayland via AT-SPI
def _atspi():
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except Exception:  # noqa: BLE001
        return None


def _frames():
    A = _atspi()
    if A is None:
        return []
    out = []
    try:
        desk = A.get_desktop(0)
        for i in range(desk.get_child_count()):
            app = desk.get_child_at_index(i)
            if app is None or app.get_process_id() == os.getpid():
                continue
            for j in range(min(app.get_child_count(), 20)):
                f = app.get_child_at_index(j)
                if f is None:
                    continue
                if f.get_role() in (A.Role.FRAME, A.Role.WINDOW, A.Role.DIALOG):
                    out.append(f)
    except Exception as e:  # noqa: BLE001
        log.debug("atspi frames: %s", e)
    return out


def _atspi_active_frame():
    A = _atspi()
    if A is None:
        return None
    for f in _frames():
        try:
            if f.get_state_set().contains(A.StateType.ACTIVE):
                return f
        except Exception:  # noqa: BLE001
            continue
    return None


def _atspi_title(f) -> str:
    try:
        return (f.get_name() or "") if f is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _atspi_windows(limit: int) -> list:
    A = _atspi()
    res = []
    act = _atspi_active_frame()
    frames = _frames()
    if act is not None:
        frames = [act] + [f for f in frames if f is not act]
    for f in frames:
        try:
            st = f.get_state_set()
            if A and not st.contains(A.StateType.SHOWING) and f is not act:
                continue
            t = f.get_name() or ""
            if t:
                res.append((f, t, f.get_application().get_name() or ""))
        except Exception:  # noqa: BLE001
            continue
        if len(res) >= limit:
            break
    return res


def window_state(wid):
    """None if the X11 window is gone, else ((l, t, r, b), minimized)."""
    d = _d()
    if d is None or not isinstance(wid, int) or not wid:
        return None
    try:
        w = _wobj(d, wid)
        w.get_geometry()
    except Exception:  # noqa: BLE001
        return None
    st = _prop(d, w, "_NET_WM_STATE")
    hidden = st is not None and _atom(d, "_NET_WM_STATE_HIDDEN") in list(st)
    return window_rect(wid), hidden
