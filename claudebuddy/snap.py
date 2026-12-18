"""Make Claude's pointing precise: snap approximate points to real UI elements.

Vision models give coordinates that are often a little off. Windows UI Automation knows
the exact rectangle of buttons, menu items, links, tabs... so we look near the point Claude
gave for an element whose name matches the text Claude said is on the target, and snap to it.
Everything here is best-effort with a hard time budget; failure just means "no snap".
"""
from __future__ import annotations

import logging
import re
import sys
import time
from difflib import SequenceMatcher

log = logging.getLogger(__name__)

try:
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


def _rect(c):
    r = c.BoundingRectangle
    return r.left, r.top, r.right, r.bottom


def _ok_size(rect, screen_area):
    l, t, r, b = rect
    w, h = r - l, b - t
    return 6 <= w and 6 <= h and w * h <= screen_area * 0.2


def snap(px: float, py: float, text: str, screen_area: float, radius: float = 260, budget: float = 1.5):
    """Return (left, top, right, bottom) in physical pixels, or None."""
    if auto is None:
        return _snap_linux(px, py, text, screen_area, radius) if sys.platform.startswith("linux") else None
    deadline = time.monotonic() + budget
    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = auto.ControlFromPoint(int(px), int(py))
            if not ctrl:
                return None
            # 1) the element right under the point (or an ancestor) carries the expected text
            chain, c = [], ctrl
            for _ in range(5):
                if not c:
                    break
                chain.append(c)
                try:
                    c = c.GetParentControl()
                except Exception:  # noqa: BLE001
                    break
            if text:
                for c in chain:
                    try:
                        if name_matches(c.Name or "", text) >= 0.75 and _ok_size(_rect(c), screen_area):
                            return _rect(c)
                    except Exception:  # noqa: BLE001
                        continue
            # 2) search the surrounding window for a matching name near the point
            if text:
                top = ctrl
                try:
                    top = ctrl.GetTopLevelControl() or ctrl
                except Exception:  # noqa: BLE001
                    pass
                best, best_score = None, 0.0
                visited = 0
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
                        nm = node.Name or ""
                        if nm and _ok_size(rect, screen_area):
                            s = name_matches(nm, text)
                            if s:
                                cx, cy = (l + r) / 2, (t + b) / 2
                                dist = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
                                if dist <= radius:
                                    score = s - dist / (radius * 4)
                                    if score > best_score:
                                        best, best_score = rect, score
                        if depth < 25:
                            for ch in node.GetChildren():
                                stack.append((ch, depth + 1))
                    except Exception:  # noqa: BLE001
                        continue
                if best:
                    return best
            # 3) no text: snap to a small clickable element directly under the point
            if not text:
                for c in chain[:2]:
                    try:
                        if c.ControlTypeName in ("ButtonControl", "MenuItemControl", "HyperlinkControl",
                                                 "TabItemControl", "CheckBoxControl", "ListItemControl",
                                                 "TreeItemControl", "RadioButtonControl", "EditControl",
                                                 "ComboBoxControl"):
                            rect = _rect(c)
                            if _ok_size(rect, screen_area * 0.1):
                                return rect
                    except Exception:  # noqa: BLE001
                        continue
    except Exception:  # noqa: BLE001
        log.debug("snap failed", exc_info=True)
    return None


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
