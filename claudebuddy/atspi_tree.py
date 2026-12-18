"""Linux version of uia_tree: a compact text view of the active window through the accessibility bus
(AT-SPI), with stable element ids and diffs. Same output format and API as the Windows version.

On Wayland, apps report element positions relative to their own window, so positions are marked
unreliable and actions use the element's own accessibility actions instead of mouse clicks.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from . import xwin
from .plat import is_wayland

log = logging.getLogger(__name__)

MAX_ITEMS = 160
MAX_WALK = 2500
NAME_MAX = 48
TEXT_MAX = 90


def _A():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


_roles: dict = {}


def _role_tables():
    if _roles:
        return _roles
    A = _A()
    R = A.Role
    short = {
        "PUSH_BUTTON": "btn", "TOGGLE_BUTTON": "chk", "CHECK_BOX": "chk", "RADIO_BUTTON": "radio",
        "ENTRY": "edit", "PASSWORD_TEXT": "edit", "TEXT": "edit", "SPIN_BUTTON": "spin", "COMBO_BOX": "combo",
        "LINK": "link", "MENU_ITEM": "menu", "CHECK_MENU_ITEM": "menu", "RADIO_MENU_ITEM": "menu",
        "MENU": "menu", "MENU_BAR": "menubar", "LIST_ITEM": "item", "TREE_ITEM": "item", "TABLE_CELL": "cell",
        "PAGE_TAB": "tab", "PAGE_TAB_LIST": "tabs", "SLIDER": "slider", "LABEL": "text", "STATIC": "text",
        "HEADING": "title", "PARAGRAPH": "text", "DOCUMENT_FRAME": "doc", "DOCUMENT_WEB": "doc",
        "DOCUMENT_TEXT": "doc", "TERMINAL": "doc", "ICON": "img", "IMAGE": "img", "TOOL_BAR": "toolbar",
        "STATUS_BAR": "status", "LIST": "list", "TABLE": "table", "TREE_TABLE": "table", "TREE": "tree",
        "COLUMN_HEADER": "hdr", "ROW_HEADER": "hdr", "SECTION": "group", "PANEL": "pane", "FILLER": "pane",
        "DIALOG": "window", "FRAME": "window", "ALERT": "window", "NOTIFICATION": "window",
    }
    for name, s in short.items():
        r = getattr(R, name, None)
        if r is not None:
            _roles[r] = s
    act = {"btn", "chk", "radio", "edit", "spin", "combo", "link", "menu", "item", "cell", "tab", "slider", "doc"}
    _roles["__actionable__"] = {r for r, s in _roles.items() if s in act}
    _roles["__textual__"] = {r for r, s in _roles.items() if s in ("text", "title")}
    _roles["__editable__"] = {getattr(R, n) for n in ("ENTRY", "PASSWORD_TEXT", "TEXT", "SPIN_BUTTON",
                                                       "DOCUMENT_TEXT", "TERMINAL") if hasattr(R, n)}
    _roles["__skip__"] = {getattr(R, n) for n in ("SCROLL_BAR", "SEPARATOR", "TOOL_TIP", "PROGRESS_BAR")
                          if hasattr(R, n)}
    return _roles


@dataclass
class Node:
    id: str
    role: str
    ctype: object
    name: str
    value: str
    rect: tuple
    enabled: bool
    password: bool
    state: str
    elem: object = field(repr=False, default=None)
    key: tuple = ()
    editable: bool = False

    @property
    def center(self):
        return ((self.rect[0] + self.rect[2]) / 2, (self.rect[1] + self.rect[3]) / 2)

    def text(self) -> str:
        textual = self.role in ("text", "title")
        nm = self.name.replace("\n", " ").strip()
        lim = TEXT_MAX if textual else NAME_MAX
        if len(nm) > lim:
            nm = nm[:lim - 1] + "…"
        s = f"{self.id} {self.role}{self.state}"
        if nm:
            s += f' "{nm}"'
        if self.editable or self.role in ("combo", "slider", "spin"):
            v = "••••" if self.password else self.value.replace("\n", "⏎")
            if len(v) > 40:
                v = v[:39] + "…"
            s += f'="{v}"'
        if not self.enabled:
            s += " (off)"
        return s


def window_title(w) -> str:
    return xwin.window_title(w)


def window_process(w) -> str:
    return xwin.window_process(w)


def window_rect(w) -> tuple:
    return xwin.window_rect(w)


def top_windows(limit: int = 10, skip_pids: tuple = ()) -> list:
    return xwin.top_windows(limit, skip_pids)


def coords_reliable() -> bool:
    """On Wayland apps give positions relative to their own window, so they can't be clicked by position."""
    return not is_wayland()


def _value(e, A) -> str:
    try:
        if e.get_text_iface() is not None:
            n = A.Text.get_character_count(e)
            return A.Text.get_text(e, 0, min(n, 300)) or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        if e.get_value_iface() is not None:
            return f"{A.Value.get_current_value(e):g}"
    except Exception:  # noqa: BLE001
        pass
    return ""


def _frame_for(win):
    """The AT-SPI frame for an X window id (match by pid + title) or the frame itself on Wayland."""
    A = _A()
    if win is not None and not isinstance(win, int):
        return win
    if not win:
        return xwin._atspi_active_frame()
    pid, title = xwin.window_pid(win), xwin.window_title(win)
    best = None
    desk = A.get_desktop(0)
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None:
            continue
        try:
            if pid and app.get_process_id() != pid:
                continue
            for j in range(min(app.get_child_count(), 30)):
                f = app.get_child_at_index(j)
                if f is None:
                    continue
                nm = f.get_name() or ""
                if nm == title:
                    return f
                if best is None or f.get_state_set().contains(A.StateType.ACTIVE):
                    best = f
        except Exception:  # noqa: BLE001
            continue
    return best


class Tree:
    """Keeps ids stable across looks for one task."""

    def __init__(self):
        self.nodes: dict[str, Node] = {}
        self.by_key: dict[tuple, str] = {}
        self.next_id = 1
        self.last_hwnd = None
        self.last_title = ""
        self.last_view: dict[str, str] = {}
        self.last_list: list[str] = []
        self.focus_id = ""
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ snapshot
    def _walk(self, root, want_offscreen=False):
        A = _A()
        T = _role_tables()
        out = []
        stack = [root]
        seen = 0
        while stack and seen < MAX_WALK:
            e = stack.pop()
            seen += 1
            try:
                st = e.get_state_set()
                if not want_offscreen and not st.contains(A.StateType.SHOWING) and e is not root:
                    continue
                role = e.get_role()
                if role in T["__skip__"]:
                    continue
                n = e.get_child_count()
                if n and n < 400:
                    for i in range(n - 1, -1, -1):
                        c = e.get_child_at_index(i)
                        if c is not None:
                            stack.append(c)
                if e is root:
                    continue
                out.append((e, role, st))
            except Exception:  # noqa: BLE001 - elements vanish while we read them
                continue
        return out

    def _snapshot(self, win) -> list[Node]:
        A = _A()
        T = _role_tables()
        frame = _frame_for(win)
        if frame is None:
            return []
        nodes, counts = [], {}
        self.focus_id = ""
        ok_xy = coords_reliable()
        for e, role, st in self._walk(frame):
            try:
                name = e.get_name() or ""
                actionable = role in T["__actionable__"]
                textual = role in T["__textual__"]
                if not actionable and not (textual and name.strip()):
                    continue
                editable = role in T["__editable__"] or st.contains(A.StateType.EDITABLE)
                if role not in T["__editable__"] and not name.strip() and not editable:
                    continue
                try:
                    r = e.get_extents(A.CoordType.SCREEN if ok_xy else A.CoordType.WINDOW)
                    rect = (r.x, r.y, r.x + r.width, r.y + r.height)
                except Exception:  # noqa: BLE001
                    rect = (0, 0, 0, 0)
                if ok_xy and (rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2):
                    continue
                stt = ""
                if st.contains(A.StateType.CHECKABLE) or role in (A.Role.CHECK_BOX, A.Role.TOGGLE_BUTTON):
                    stt = "[x]" if st.contains(A.StateType.CHECKED) else "[ ]"
                elif st.contains(A.StateType.SELECTED):
                    stt = "*"
                if st.contains(A.StateType.EXPANDABLE):
                    stt += "[+]" if st.contains(A.StateType.EXPANDED) else "[>]"
                val = _value(e, A) if (editable or role in (A.Role.COMBO_BOX, A.Role.SLIDER)) else ""
                base = (str(role), name[:60], e.get_accessible_id() or "")
                counts[base] = counts.get(base, 0) + 1
                key = base + (counts[base],)
                nid = self.by_key.get(key)
                if nid is None:
                    nid = f"e{self.next_id}"
                    self.next_id += 1
                    self.by_key[key] = nid
                pw = role == A.Role.PASSWORD_TEXT
                n = Node(nid, T.get(role, "el"), role, name, val, rect,
                         st.contains(A.StateType.ENABLED) or st.contains(A.StateType.SENSITIVE), pw, stt, e, key,
                         editable)
                if st.contains(A.StateType.FOCUSED):
                    self.focus_id = nid
                nodes.append(n)
            except Exception:  # noqa: BLE001
                continue
        return nodes

    # ------------------------------------------------------------------ public (same as uia_tree)
    def look(self, hwnd=None, own_pids=()) -> str:
        with self.lock:
            hwnd = hwnd or xwin.active_window()
            t0 = time.perf_counter()
            nodes = self._snapshot(hwnd)
            dt = (time.perf_counter() - t0) * 1000
            self.last_hwnd = hwnd
            self.last_title = xwin.window_title(hwnd) if hwnd else ""
            self.nodes = {n.id: n for n in nodes}
            if hwnd:
                wl, wt_, wr, wb = xwin.window_rect(hwnd)
                head = (f'window "{self.last_title[:80]}" ({xwin.window_process(hwnd)}) {wr - wl}x{wb - wt_}'
                        + (f" · focus {self.focus_id}" if self.focus_id else ""))
            else:
                head = "no active window found (the accessibility service may be off)"
            others = [f'{p} "{t[:40]}"' for h, t, p in xwin.top_windows(8, own_pids) if h != hwnd]
            lines = [head]
            if others:
                lines.append("other windows: " + " · ".join(others[:6]))
            body, shown = self._render(nodes)
            lines += body
            if len(nodes) > shown:
                lines.append(f"(+{len(nodes) - shown} more items: use find(text) or scroll)")
            if hwnd and not nodes:
                lines.append("(this app shares no element list - use screenshot)")
            self.last_view = {n.id: n.text() for n in nodes[:shown]}
            self.last_list = [n.id for n in nodes]
            log.info("look: %d items in %.0f ms", len(nodes), dt)
            return "\n".join(lines)

    def changes(self, own_pids=()) -> str:
        with self.lock:
            hwnd = xwin.active_window()
            if not _same(hwnd, self.last_hwnd) or not self.last_view:
                return "Now in a different window:\n" + self.look(hwnd, own_pids)
            title = xwin.window_title(hwnd)
            nodes = self._snapshot(hwnd)
            self.nodes = {n.id: n for n in nodes}
            new_view = {n.id: n.text() for n in nodes[:MAX_ITEMS]}
            old = self.last_view
            added = [i for i in new_view if i not in old]
            gone = [i for i in old if i not in new_view]
            changed = [i for i in new_view if i in old and new_view[i] != old[i]]
            if (len(added) + len(gone)) / max(1, len(old)) > 0.55 or len(added) > 60:
                return ("The page changed a lot:\n" if title == self.last_title else
                        f'Title is now "{title[:80]}":\n') + self.look(hwnd, own_pids)
            out = []
            if title != self.last_title:
                out.append(f'title: "{title[:80]}"')
            if self.focus_id:
                out.append(f"focus {self.focus_id}")
            out += ["+ " + new_view[i] for i in added[:40]]
            if gone:
                out.append("- gone: " + " ".join(gone[:30]) + (" …" if len(gone) > 30 else ""))
            out += ["~ " + new_view[i] for i in changed[:25]]
            self.last_title = title
            self.last_view = new_view
            return "\n".join(out) if out else "no visible change"

    def find(self, text: str, limit: int = 12) -> str:
        with self.lock:
            A = _A()
            T = _role_tables()
            frame = _frame_for(xwin.active_window())
            if frame is None:
                return f'nothing named like "{text}" in this window'
            low = text.lower()
            hits = []
            ok_xy = coords_reliable()
            for e, role, st in self._walk(frame, want_offscreen=True):
                try:
                    nm = e.get_name() or ""
                    if low not in nm.lower():
                        continue
                    try:
                        r = e.get_extents(A.CoordType.SCREEN if ok_xy else A.CoordType.WINDOW)
                        rect = (r.x, r.y, r.x + r.width, r.y + r.height)
                    except Exception:  # noqa: BLE001
                        rect = (0, 0, 0, 0)
                    key = (str(role), nm[:60], e.get_accessible_id() or "", 1)
                    nid = self.by_key.get(key)
                    if nid is None:
                        nid = f"e{self.next_id}"
                        self.next_id += 1
                        self.by_key[key] = nid
                    n = Node(nid, T.get(role, "el"), role, nm, "", rect, True, role == A.Role.PASSWORD_TEXT,
                             "", e, key, role in T["__editable__"])
                    self.nodes[nid] = n
                    hits.append(n.text() + ("" if st.contains(A.StateType.SHOWING) else " (scrolled out of view)"))
                    if len(hits) >= limit:
                        break
                except Exception:  # noqa: BLE001
                    continue
            return "\n".join(hits) if hits else f'nothing named like "{text}" in this window'

    def get(self, nid: str) -> Node | None:
        return self.nodes.get(nid)

    # ------------------------------------------------------------------ focus / text helpers for pcserver
    def focused(self) -> Node | None:
        """The element that has keyboard focus in the active window (fresh look-up)."""
        A = _A()
        T = _role_tables()
        frame = _frame_for(xwin.active_window())
        if frame is None:
            return None
        for e, role, st in self._walk(frame):
            try:
                if st.contains(A.StateType.FOCUSED):
                    return Node("", T.get(role, "el"), role, e.get_name() or "", "", (0, 0, 0, 0), True,
                                role == A.Role.PASSWORD_TEXT, "", e, (),
                                role in T["__editable__"] or st.contains(A.StateType.EDITABLE))
            except Exception:  # noqa: BLE001
                continue
        return None

    @staticmethod
    def read_text(n: Node, limit: int) -> str:
        A = _A()
        try:
            if n.elem.get_text_iface() is not None:
                return A.Text.get_text(n.elem, 0, min(A.Text.get_character_count(n.elem), limit)) or ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    # ------------------------------------------------------------------ rendering
    @staticmethod
    def _render(nodes: list[Node]):
        shown = nodes[:MAX_ITEMS]
        if not coords_reliable():
            # positions are per-window; keep the tree order, a few per line
            lines, row = [], []
            for n in shown:
                row.append(n.text())
                if len(row) == 4:
                    lines.append(" | ".join(row))
                    row = []
            if row:
                lines.append(" | ".join(row))
            return lines, len(shown)
        rows: list[list[Node]] = []
        for n in sorted(shown, key=lambda n: (n.center[1], n.center[0])):
            if rows and abs(rows[-1][0].center[1] - n.center[1]) <= 14:
                rows[-1].append(n)
            else:
                rows.append([n])
        return [" | ".join(x.text() for x in sorted(r, key=lambda n: n.center[0])) for r in rows], len(shown)


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, int) or isinstance(b, int):
        return a == b
    try:
        return a == b or (a.get_name() == b.get_name() and a.get_process_id() == b.get_process_id())
    except Exception:  # noqa: BLE001
        return False
