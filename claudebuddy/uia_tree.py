"""Compact, token-cheap text view of a window via UI Automation, with stable element ids and diffs.

look() gives something like:
    window "Settings" (SystemSettings) 2560x1392 · focus e2
    e1 btn "Back" | e2 edit "Find a setting"=""
    e3 item "Home" | e4 item "System" | e5 item* "Personalization"
    ...
Each eN maps to a cached live UIA element so actions can find it again (even after it moves).
changes() returns only what's new / gone / different since the previous look.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)
user32 = ctypes.windll.user32

_tls = threading.local()


user32.GetForegroundWindow.restype = ctypes.c_void_p

CONNECT_MS, QUERY_MS = 2000, 6000       # one call into an app that doesn't answer gives up after this long
HUNG_S = 10.0                           # a look keeps trying a busy app (e.g. one still starting) this long


class NotResponding(RuntimeError):
    pass


def patient(fn):
    """fn(), tried again while the app is too busy to answer, for up to HUNG_S."""
    end = time.monotonic() + HUNG_S
    while True:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if not is_timeout(e):
                raise
            if time.monotonic() >= end:
                raise NotResponding("that app isn't responding right now - wait a bit and look again, or tell "
                                    "the user") from None


def is_timeout(e: BaseException) -> bool:
    """The app on the other side didn't answer in time (UIA_E_TIMEOUT)."""
    return isinstance(e, NotResponding) or (getattr(e, "hresult", 0) or 0) & 0xFFFFFFFF == 0x80131505


def _uia(connect_ms: int = CONNECT_MS, query_ms: int = QUERY_MS):
    """Per-thread IUIAutomation + the comtypes module with the UIA constants. (The timeouts count for the
    thread's first call.) CUIAutomation8 has timeouts; the older class waits as long as the app hangs."""
    if getattr(_tls, "ia", None) is None:
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass                     # this thread already has COM (main thread)
        m = comtypes.client.GetModule("UIAutomationCore.dll")
        try:
            ia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=m.IUIAutomation2)
            ia.ConnectionTimeout, ia.TransactionTimeout = connect_ms, query_ms
        except Exception as e:  # noqa: BLE001 - Windows 7
            log.warning("no UI Automation timeouts: %s", e)
            ia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=m.IUIAutomation)
        _tls.ia, _tls.mod = ia, m
    return _tls.ia, _tls.mod


# UIA control type id -> short role name used in the text view
ROLE = {50000: "btn", 50001: "cal", 50002: "chk", 50003: "combo", 50004: "edit", 50005: "link", 50006: "img",
        50007: "item", 50008: "list", 50009: "menu", 50010: "menubar", 50011: "menu", 50012: "progress",
        50013: "radio", 50014: "scroll", 50015: "slider", 50016: "spin", 50017: "status", 50018: "tabs",
        50019: "tab", 50020: "text", 50021: "toolbar", 50022: "tip", 50023: "tree", 50024: "tree", 50025: "custom",
        50026: "group", 50027: "thumb", 50028: "grid", 50029: "cell", 50030: "doc", 50031: "split",
        50032: "window", 50033: "pane", 50034: "header", 50035: "hdr", 50036: "table", 50037: "title",
        50038: "sep", 50039: "semantic", 50040: "appbar"}
ACTIONABLE = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50015, 50016, 50019, 50024, 50029,
              50030, 50031, 50035}
TEXTUAL = {50020, 50037, 50034}
MAYBE = {50025, 50026, 50033}          # custom / group / pane: only if they can be toggled or selected
KEEP = ACTIONABLE | TEXTUAL | MAYBE
SKIP_ALWAYS = {50014, 50027, 50038, 50022, 50012}
MAX_ITEMS = 160
NAME_MAX = 48
TEXT_MAX = 90


@dataclass
class Node:
    id: str
    role: str
    ctype: int
    name: str
    value: str
    rect: tuple            # physical px (l, t, r, b)
    enabled: bool
    password: bool
    state: str             # "*" selected, "[x]" checked, "[-]"/"[+]" collapsed/expanded
    elem: object = field(repr=False, default=None)
    key: tuple = ()

    @property
    def center(self):
        return ((self.rect[0] + self.rect[2]) / 2, (self.rect[1] + self.rect[3]) / 2)

    def text(self) -> str:
        nm = self.name.replace("\n", " ").strip()
        if len(nm) > (TEXT_MAX if self.ctype in TEXTUAL else NAME_MAX):
            nm = nm[:(TEXT_MAX if self.ctype in TEXTUAL else NAME_MAX) - 1] + "…"
        s = f'{self.id} {self.role}{self.state}'
        if nm:
            s += f' "{nm}"'
        if self.ctype in (50004, 50003, 50030, 50015, 50016):
            v = "••••" if self.password else self.value.replace("\n", "⏎")
            if len(v) > 40:
                v = v[:39] + "…"
            s += f'="{v}"'
        if not self.enabled:
            s += " (off)"
        return s


def window_title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, b, n + 1)
    return b.value


def window_process(hwnd) -> str:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid.value)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(520)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.splitext(os.path.basename(buf.value))[0]
    finally:
        k.CloseHandle(h)
    return ""


def window_rect(hwnd) -> tuple:
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def top_windows(limit: int = 10, skip_pids: tuple = ()) -> list:
    """Visible, titled top-level windows in z-order: [(hwnd, title, process)]."""
    out = []
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, _):
        if user32.IsWindowVisible(h) and not user32.IsIconic(h) and user32.GetWindow(h, 4) == 0:
            t = window_title(h)
            ex = user32.GetWindowLongW(h, -20)
            if t and not ex & 0x80:            # skip tool windows (our overlays etc.)
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value not in skip_pids:
                    out.append((h, t, window_process(h)))
        return len(out) < limit * 3

    user32.EnumWindows(EnumProc(cb), 0)
    seen, res = set(), []
    for h, t, p in out:
        if (t, p) in seen or p in ("TextInputHost", "ShellExperienceHost") or t == "Program Manager":
            continue
        seen.add((t, p))
        res.append((h, t, p))
    return res[:limit]


class Tree:
    """Keeps ids stable across looks for one task."""

    def __init__(self):
        self.nodes: dict[str, Node] = {}
        self.by_key: dict[tuple, str] = {}
        self.next_id = 1
        self.last_hwnd = 0
        self.last_title = ""
        self.last_view: dict[str, str] = {}      # id -> rendered text at last look
        self.last_list: list[str] = []
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ snapshot
    def _snapshot(self, hwnd) -> list[Node]:
        return patient(lambda: self._query(hwnd))

    def _query(self, hwnd) -> list[Node]:
        ia, m = _uia()
        root = ia.ElementFromHandle(hwnd)
        cr = ia.CreateCacheRequest()
        for pid in (m.UIA_NamePropertyId, m.UIA_ControlTypePropertyId, m.UIA_BoundingRectanglePropertyId,
                    m.UIA_IsEnabledPropertyId, m.UIA_IsOffscreenPropertyId, m.UIA_IsPasswordPropertyId,
                    m.UIA_AutomationIdPropertyId, m.UIA_ValueValuePropertyId, m.UIA_IsValuePatternAvailablePropertyId,
                    m.UIA_ToggleToggleStatePropertyId, m.UIA_SelectionItemIsSelectedPropertyId,
                    m.UIA_ExpandCollapseExpandCollapseStatePropertyId, m.UIA_HasKeyboardFocusPropertyId,
                    m.UIA_IsTogglePatternAvailablePropertyId, m.UIA_IsSelectionItemPatternAvailablePropertyId,
                    m.UIA_IsExpandCollapsePatternAvailablePropertyId):
            cr.AddProperty(pid)
        cr.TreeScope = 1            # just the element: FindAll already returns every descendant
        arr = root.FindAllBuildCache(4, ia.CreateTrueCondition(), cr)
        wl, wt_, wr, wb = window_rect(hwnd)
        nodes, counts = [], {}
        self.focus_id = ""
        for i in range(arr.Length):
            e = arr.GetElement(i)
            try:
                ct = e.CachedControlType
                if ct in SKIP_ALWAYS or e.CachedIsOffscreen:
                    continue
                r = e.CachedBoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
                if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                    continue
                if rect[2] < wl or rect[0] > wr or rect[3] < wt_ or rect[1] > wb:
                    continue
                if ct not in KEEP:
                    continue
                name = e.CachedName or ""
                if ct not in ACTIONABLE and not (ct in TEXTUAL and name.strip()):
                    if not (ct in MAYBE and name.strip() and
                            (e.GetCachedPropertyValue(m.UIA_IsTogglePatternAvailablePropertyId) or
                             e.GetCachedPropertyValue(m.UIA_IsSelectionItemPatternAvailablePropertyId))):
                        continue
                val = ""
                if e.GetCachedPropertyValue(m.UIA_IsValuePatternAvailablePropertyId):
                    val = str(e.GetCachedPropertyValue(m.UIA_ValueValuePropertyId) or "")
                st = ""
                if e.GetCachedPropertyValue(m.UIA_IsTogglePatternAvailablePropertyId):
                    tsv = e.GetCachedPropertyValue(m.UIA_ToggleToggleStatePropertyId)
                    st = "[x]" if tsv == 1 else ("[~]" if tsv == 2 else "[ ]")
                elif e.GetCachedPropertyValue(m.UIA_IsSelectionItemPatternAvailablePropertyId) and \
                        e.GetCachedPropertyValue(m.UIA_SelectionItemIsSelectedPropertyId):
                    st = "*"
                if ct in (50003, 50011, 50024, 50031) and \
                        e.GetCachedPropertyValue(m.UIA_IsExpandCollapsePatternAvailablePropertyId):
                    ec = e.GetCachedPropertyValue(m.UIA_ExpandCollapseExpandCollapseStatePropertyId)
                    st += "[+]" if ec == 1 else ("[>]" if ec == 0 else "")
                if ct in (50000, 50005, 50007, 50011, 50019) and not name.strip() and not val:
                    continue                # nameless buttons/items are useless as text
                aid = e.CachedAutomationId or ""
                base = (ct, name[:60], aid)
                counts[base] = counts.get(base, 0) + 1
                key = base + (counts[base],)
                nid = self.by_key.get(key)
                if nid is None:
                    nid = f"e{self.next_id}"
                    self.next_id += 1
                    self.by_key[key] = nid
                n = Node(nid, ROLE.get(ct, "el"), ct, name, val, rect, bool(e.CachedIsEnabled),
                         bool(e.CachedIsPassword), st, e, key)
                if e.GetCachedPropertyValue(m.UIA_HasKeyboardFocusPropertyId):
                    self.focus_id = nid
                nodes.append(n)
            except Exception:  # noqa: BLE001 - elements vanish while we read them
                continue
        # drop text that just repeats an actionable element's name in the same spot
        act = {}
        for n in nodes:
            if n.ctype in ACTIONABLE:
                act.setdefault(n.name, []).append(n.rect)
        return [n for n in nodes if not (n.ctype in TEXTUAL and any(_inside(n.rect, r) for r in act.get(n.name, ())))]

    # ------------------------------------------------------------------ public
    def look(self, hwnd=None, own_pids=(), _nodes=None) -> str:
        with self.lock:
            hwnd = hwnd or user32.GetForegroundWindow()
            t0 = time.perf_counter()
            nodes = self._snapshot(hwnd) if _nodes is None else _nodes
            dt = (time.perf_counter() - t0) * 1000
            self.last_hwnd = hwnd
            self.last_title = window_title(hwnd)
            self.nodes = {n.id: n for n in nodes}
            wl, wt_, wr, wb = window_rect(hwnd)
            head = (f'window "{self.last_title[:80]}" ({window_process(hwnd)}) {wr - wl}x{wb - wt_}'
                    + (f" · focus {self.focus_id}" if self.focus_id else ""))
            others = [f'{p} "{t[:40]}"' for h, t, p in top_windows(8, own_pids) if h != hwnd]
            lines = [head]
            if others:
                lines.append("other windows: " + " · ".join(others[:6]))
            body, shown = self._render(nodes)
            lines += body
            if len(nodes) > shown:
                lines.append(f"(+{len(nodes) - shown} more items: use find(text) or scroll)")
            self.last_view = {n.id: n.text() for n in nodes[:shown]}
            self.last_list = [n.id for n in nodes]
            log.info("look: %d items in %.0f ms", len(nodes), dt)
            return "\n".join(lines)

    def changes(self, own_pids=()) -> str:
        """What changed since the last look (or a full look if the window changed / most things changed)."""
        with self.lock:
            hwnd = user32.GetForegroundWindow()
            if hwnd != self.last_hwnd or not self.last_view:
                return "Now in a different window:\n" + self.look(hwnd, own_pids)
            title = window_title(hwnd)
            nodes = self._snapshot(hwnd)
            self.nodes = {n.id: n for n in nodes}
            new_view = {n.id: n.text() for n in nodes[:MAX_ITEMS]}
            old = self.last_view
            added = [i for i in new_view if i not in old]
            gone = [i for i in old if i not in new_view]
            changed = [i for i in new_view if i in old and new_view[i] != old[i]]
            total = max(1, len(old))
            if (len(added) + len(gone)) / total > 0.55 or len(added) > 60:
                return ("The page changed a lot:\n" if title == self.last_title else
                        f'Title is now "{title[:80]}":\n') + self.look(hwnd, own_pids, nodes)
            out = []
            if title != self.last_title:
                out.append(f'title: "{title[:80]}"')
            if self.focus_id:
                out.append(f"focus {self.focus_id}")
            for i in added[:40]:
                out.append("+ " + new_view[i])
            if len(added) > 40:
                out.append(f"+ …{len(added) - 40} more")
            if gone:
                out.append("- gone: " + " ".join(gone[:30]) + (" …" if len(gone) > 30 else ""))
            for i in changed[:25]:
                out.append("~ " + new_view[i])
            self.last_title = title
            self.last_view = new_view
            return "\n".join(out) if out else "no visible change"

    def find(self, text: str, limit: int = 12) -> str:
        """Search the whole window (including items scrolled out of view)."""
        with self.lock:
            ia, m = _uia()
            hwnd = user32.GetForegroundWindow()
            cr = ia.CreateCacheRequest()
            for pid in (m.UIA_NamePropertyId, m.UIA_ControlTypePropertyId, m.UIA_BoundingRectanglePropertyId,
                        m.UIA_IsEnabledPropertyId, m.UIA_IsOffscreenPropertyId, m.UIA_AutomationIdPropertyId):
                cr.AddProperty(pid)
            arr = patient(lambda: ia.ElementFromHandle(hwnd).FindAllBuildCache(4, ia.CreateTrueCondition(), cr))
            low = text.lower()
            hits = []
            for i in range(arr.Length):
                e = arr.GetElement(i)
                try:
                    nm = e.CachedName or ""
                    if low not in nm.lower():
                        continue
                    ct = e.CachedControlType
                    if ct in SKIP_ALWAYS:
                        continue
                    r = e.CachedBoundingRectangle
                    key = (ct, nm[:60], e.CachedAutomationId or "", 1)
                    nid = self.by_key.get(key)
                    if nid is None:
                        nid = f"e{self.next_id}"
                        self.next_id += 1
                        self.by_key[key] = nid
                    n = Node(nid, ROLE.get(ct, "el"), ct, nm, "", (r.left, r.top, r.right, r.bottom),
                             bool(e.CachedIsEnabled), False, "", e, key)
                    self.nodes[nid] = n
                    hits.append(n.text() + (" (scrolled out of view)" if e.CachedIsOffscreen else ""))
                    if len(hits) >= limit:
                        break
                except Exception:  # noqa: BLE001
                    continue
            return "\n".join(hits) if hits else f'nothing named like "{text}" in this window'

    def get(self, nid: str) -> Node | None:
        return self.nodes.get(nid)

    @staticmethod
    def read_text(n: Node, limit: int) -> str:
        _, m = _uia()
        try:
            pat = n.elem.GetCurrentPattern(m.UIA_TextPatternId)
            if pat:
                t = pat.QueryInterface(m.IUIAutomationTextPattern).DocumentRange.GetText(limit)
                if t:
                    return t
        except Exception:  # noqa: BLE001
            pass
        try:
            pat = n.elem.GetCurrentPattern(m.UIA_ValuePatternId)
            if pat:
                return pat.QueryInterface(m.IUIAutomationValuePattern).CurrentValue or ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    # ------------------------------------------------------------------ rendering
    @staticmethod
    def _render(nodes: list[Node]):
        """Reading order rows: items whose centers are within ~14 px vertically share a line."""
        shown = nodes[:MAX_ITEMS]
        rows: list[list[Node]] = []
        for n in sorted(shown, key=lambda n: (n.center[1], n.center[0])):
            if rows and abs(rows[-1][0].center[1] - n.center[1]) <= 14:
                rows[-1].append(n)
            else:
                rows.append([n])
        lines = [" | ".join(x.text() for x in sorted(r, key=lambda n: n.center[0])) for r in rows]
        return lines, len(shown)


def _inside(a, b, slack=4):
    return a[0] >= b[0] - slack and a[1] >= b[1] - slack and a[2] <= b[2] + slack and a[3] <= b[3] + slack
