"""Make Claude's pointing precise: snap approximate points to real UI elements.

Vision models give coordinates that are often a little off. Windows UI Automation knows
the exact rectangle of buttons, menu items, links, tabs... so we look near the point Claude
gave for an element whose name matches the text Claude said is on the target, and snap to it.
Everything here is best-effort with a hard time budget; failure just means "no snap".
"""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
from difflib import SequenceMatcher

log = logging.getLogger(__name__)

try:
    import ctypes.wintypes as wt

    import uiautomation as auto
    auto.SetGlobalSearchTimeout(1)
except Exception:  # noqa: BLE001
    auto = None


def _norm(s: str) -> str:
    s = s.replace("&", "").lower()
    s = re.sub(r"[\u2026.:…\"'`*()\[\]]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def name_matches(name: str, target: str) -> float:
    """0..1 similarity between a UI element's name and the text Claude said is on it."""
    n, t = _norm(name), _norm(target)
    if not n or not t:
        return 0.0
    if n == t:
        return 1.0
    if len(t) >= 3 and (n.startswith(t) or t in n.split(" ")):
        return 0.9
    if len(t) >= 4 and t in n and len(n) <= len(t) * 3:
        return 0.8
    if len(n) >= 3 and n in t and len(t) <= len(n) * 2:
        return 0.75
    r = SequenceMatcher(None, n, t).ratio()
    return r if r >= 0.78 else 0.0


def _ok_size(rect, screen_area):
    l, t, r, b = rect
    w, h = r - l, b - t
    return 6 <= w and 6 <= h and w * h <= screen_area * 0.2


def snap(px: float, py: float, text: str, screen_area: float, radius: float = 260, budget: float = 1.5):
    """Return (left, top, right, bottom) in physical pixels, or None. Never takes longer than the budget:
    a query into an app that doesn't answer can't be interrupted, so it's left behind on its own thread."""
    if auto is None:
        return _snap_linux(px, py, text, screen_area, radius) if sys.platform.startswith("linux") else None
    return _within(budget, _snap_win, px, py, text, screen_area, radius, time.monotonic() + budget)


def name_at(x: float, y: float, budget: float = 0.4) -> str:
    """Name (or kind) of the element under a point, "" if unknown."""
    if auto is None:
        return ""

    def work(out):
        from .uia_tree import ROLE, _uia
        ia, m = _uia(*TIMEOUTS_MS)
        e = ia.ElementFromPointBuildCache(wt.POINT(int(x), int(y)), _requests(ia, m)[0])
        out["found"] = (e.CachedName or ROLE.get(e.CachedControlType, "")) if e else ""
    return _within(budget, work) or ""


def _within(budget: float, fn, *args):
    """Run fn(*args, out) on a thread and return out["found"] as it stands when done or out of time."""
    out: dict = {}

    def work():
        try:
            fn(*args, out)
        except Exception:  # noqa: BLE001
            log.debug("snap failed", exc_info=True)
    th = threading.Thread(target=work, daemon=True, name="snap")
    th.start()
    th.join(max(0.0, budget))
    return out.get("found")


TIMEOUTS_MS = (600, 1500)       # connect, query: how long a left-behind thread can linger per call
# button, menu item, link, tab, checkbox, list item, tree item, radio, edit, combo
CLICKABLE = {50000, 50011, 50005, 50019, 50002, 50007, 50024, 50013, 50004, 50003}


def _requests(ia, m):
    """Cache requests for (one element, its children): names and rectangles come with the same call."""
    one = ia.CreateCacheRequest()
    for pid in (m.UIA_NamePropertyId, m.UIA_BoundingRectanglePropertyId, m.UIA_ControlTypePropertyId,
                m.UIA_NativeWindowHandlePropertyId):
        one.AddProperty(pid)
    one.TreeFilter = ia.RawViewCondition
    one.TreeScope = 1
    kids = one.Clone()
    kids.TreeScope = 2
    return one, kids


def _rect(e):
    r = e.CachedBoundingRectangle
    return r.left, r.top, r.right, r.bottom


def _children(e, kids):
    arr = e.BuildUpdatedCache(kids).GetCachedChildren()
    return [arr.GetElement(i) for i in range(arr.Length)] if arr else []


def _top_window(ia, walker, one, e):
    """The top-level window that e is in (or None)."""
    while e:
        h = e.CachedNativeWindowHandle
        if h:
            top = ctypes.windll.user32.GetAncestor(h, 2)
            return ia.ElementFromHandleBuildCache(top, one) if top else None
        e = walker.GetParentElementBuildCache(e, one)
    return None


def _snap_win(px, py, text, screen_area, radius, deadline, out):
    from .uia_tree import _uia
    ia, m = _uia(*TIMEOUTS_MS)
    one, kids = _requests(ia, m)
    walker = ia.RawViewWalker
    under = ia.ElementFromPointBuildCache(wt.POINT(int(px), int(py)), one)
    if not under:
        return
    if not text:
        # no text: snap to a small clickable element directly under the point
        c = under
        for _ in range(2):
            if not c:
                break
            rect = _rect(c)
            if c.CachedControlType in CLICKABLE and _ok_size(rect, screen_area * 0.1):
                out["found"] = rect
                return
            c = walker.GetParentElementBuildCache(c, one)
        return
    # 1) the element right under the point (or an ancestor) carries the expected text
    c = under
    try:
        for _ in range(5):
            if not c:
                break
            rect = _rect(c)
            if name_matches(c.CachedName or "", text) >= 0.75 and _ok_size(rect, screen_area):
                out["found"] = rect
                return
            c = walker.GetParentElementBuildCache(c, one)
    except Exception:  # noqa: BLE001
        pass
    # 2) search the surrounding window for a matching name near the point
    top = under
    try:
        top = _top_window(ia, walker, one, under) or under
    except Exception:  # noqa: BLE001
        pass
    _search(top, lambda e: _children(e, kids), px, py, text, screen_area, radius, deadline, out)


def _search(top, children, px, py, text, screen_area, radius, deadline, out):
    """Best name match near the point, kept up to date in out["found"]. One call into the app per element that
    has the point nearby (rather than several per child), so it can stop at the deadline in between."""
    best_score, visited = 0.0, 0
    stack = [(top, 0)]
    while stack and time.monotonic() < deadline and visited < 2500:
        node, depth = stack.pop()
        visited += 1
        try:
            rect = _rect(node)
            l, t, r, b = rect
            if r <= l or b <= t:
                continue
            # prune subtrees far away from the point
            if not (l - radius <= px <= r + radius and t - radius <= py <= b + radius):
                continue
            nm = node.CachedName or ""
            if nm and _ok_size(rect, screen_area):
                s = name_matches(nm, text)
                if s:
                    cx, cy = (l + r) / 2, (t + b) / 2
                    dist = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
                    if dist <= radius:
                        score = s - dist / (radius * 4)
                        if score > best_score:
                            best_score, out["found"] = score, rect
            if depth < 25:
                stack.extend((ch, depth + 1) for ch in children(node))
        except Exception:  # noqa: BLE001
            continue


def _snap_linux(px, py, text, screen_area, radius):
    """Linux: match the accessibility tree of the active window (positions are only valid on X11)."""
    if not text:
        return None
    try:
        from . import xwin
        from .atspi_tree import Tree, coords_reliable
        if not coords_reliable():
            return None
        best, best_score = None, 0.0
        for n in Tree()._snapshot(xwin.active_window()):
            sc = name_matches(n.name, text)
            if sc < 0.75 or not _ok_size(n.rect, screen_area):
                continue
            cx, cy = n.center
            d = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
            if d > radius:
                continue
            score = sc - d / (radius * 4)
            if score > best_score:
                best, best_score = n.rect, score
        return best
    except Exception as e:  # noqa: BLE001
        log.info("linux snap failed: %s", e)
        return None
