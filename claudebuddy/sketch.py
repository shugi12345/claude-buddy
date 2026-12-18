"""Hand-drawn ("sketchy") shapes for the explainer, in the spirit of whiteboard sketches.

Every shape is a list of strokes; a stroke is a polyline (list of QPointF). Randomness is seeded from the
element id, so a shape looks the same in every frame (no flicker) and between replays. Drawing a prefix of
the strokes gives the "being sketched" animation.
"""
from __future__ import annotations

import math
import random

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainterPath, QPolygonF

Stroke = list  # list[QPointF]


def rng_for(key: str) -> random.Random:
    h = 2166136261
    for ch in key:
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return random.Random(h)


def _bowed(p1: QPointF, p2: QPointF, r: random.Random, rough: float, steps: int = 14) -> Stroke:
    """A slightly curved, slightly wobbly line from p1 to p2 (ends jittered a little)."""
    L = math.hypot(p2.x() - p1.x(), p2.y() - p1.y()) or 1.0
    j = min(rough * 1.6, L * 0.05)
    a = QPointF(p1.x() + r.uniform(-j, j), p1.y() + r.uniform(-j, j))
    b = QPointF(p2.x() + r.uniform(-j, j), p2.y() + r.uniform(-j, j))
    nx, ny = -(b.y() - a.y()) / L, (b.x() - a.x()) / L
    bow = r.uniform(-1, 1) * min(rough * 2.2, L * 0.03)
    wob = r.uniform(0, math.tau)
    pts = []
    for i in range(steps + 1):
        t = i / steps
        off = bow * 4 * t * (1 - t) + 0.35 * rough * math.sin(wob + t * math.pi * 2.2) * min(1.0, L / 80)
        pts.append(QPointF(a.x() + (b.x() - a.x()) * t + nx * off, a.y() + (b.y() - a.y()) * t + ny * off))
    return pts


def line(p1: QPointF, p2: QPointF, key: str, rough: float = 1.4, double: bool = True) -> list[Stroke]:
    r = rng_for(key)
    out = [_bowed(p1, p2, r, rough)]
    if double:
        out.append(_bowed(p1, p2, r, rough * 0.8))
    return out


def rect(rc: QRectF, key: str, rough: float = 1.5, double: bool = True) -> list[Stroke]:
    """Four sides drawn as separate strokes that slightly overshoot the corners, like a quick pen box."""
    r = rng_for(key)
    o = min(6.0, rough * 3)
    tl, tr = rc.topLeft(), rc.topRight()
    br, bl = rc.bottomRight(), rc.bottomLeft()
    sides = [(QPointF(tl.x() - o * r.random(), tl.y()), QPointF(tr.x() + o * r.random(), tr.y())),
             (QPointF(tr.x(), tr.y() - o * r.random()), QPointF(br.x(), br.y() + o * r.random())),
             (QPointF(br.x() + o * r.random(), br.y()), QPointF(bl.x() - o * r.random(), bl.y())),
             (QPointF(bl.x(), bl.y() + o * r.random()), QPointF(tl.x(), tl.y() - o * r.random()))]
    out = [_bowed(a, b, r, rough) for a, b in sides]
    if double:
        out += [_bowed(a, b, r, rough * 0.7) for a, b in sides]
    return out


def ellipse(rc: QRectF, key: str, rough: float = 1.5, turns: float = 1.08) -> list[Stroke]:
    """A hand-drawn loop around rc (ends overlap a little, like a quick circle with a pen)."""
    r = rng_for(key)
    cx, cy, rx, ry = rc.center().x(), rc.center().y(), rc.width() / 2, rc.height() / 2
    start = r.uniform(0, math.tau)
    n = 48
    pts = []
    k1, k2 = r.uniform(0.02, 0.05), r.uniform(0, math.tau)
    for i in range(int(n * turns) + 1):
        t = start + math.tau * i / n
        s = 1 + k1 * math.sin(2 * t + k2) + r.uniform(-0.006, 0.006) * rough
        grow = 1 + 0.04 * (i / n)              # the second pass drifts outward a little
        pts.append(QPointF(cx + rx * s * grow * math.cos(t), cy + ry * s * grow * math.sin(t)))
    return [pts]


def curve(path: QPainterPath, key: str, rough: float = 1.2, double: bool = True, steps: int = 40) -> list[Stroke]:
    """Sample a smooth path and add a gentle hand wobble."""
    r = rng_for(key)
    out = []
    for pas in range(2 if double else 1):
        ph, amp = r.uniform(0, math.tau), rough * (0.9 if pas == 0 else 0.6)
        pts = []
        for i in range(steps + 1):
            t = i / steps
            p = path.pointAtPercent(t)
            ang = math.radians(-path.angleAtPercent(min(0.999, max(0.001, t))))
            off = amp * math.sin(ph + t * math.pi * 3) * 4 * t * (1 - t) * 1.6
            pts.append(QPointF(p.x() - math.sin(ang) * off, p.y() + math.cos(ang) * off))
        out.append(pts)
    return out


def arrowhead(tip: QPointF, ang: float, key: str, size: float = 13) -> list[Stroke]:
    """Two short strokes forming an open arrowhead (ang = direction of travel, radians)."""
    r = rng_for(key + "h")
    out = []
    for side in (1, -1):
        a = ang + math.pi + side * math.radians(26 + r.uniform(-4, 4))
        s = size * r.uniform(0.9, 1.1)
        end = QPointF(tip.x() + s * math.cos(a), tip.y() + s * math.sin(a))
        out.append(_bowed(end, tip, r, 0.5, steps=5))
    return out


def fill_poly(rc: QRectF, key: str) -> QPolygonF:
    """A slightly off-register filled shape under the outline (like a marker fill)."""
    r = rng_for(key + "f")
    d = 3.0
    pts = [QPointF(rc.left() + r.uniform(-d, d) + 2, rc.top() + r.uniform(-d, d) + 2),
           QPointF(rc.right() + r.uniform(-d, d) - 1, rc.top() + r.uniform(-d, d) + 3),
           QPointF(rc.right() + r.uniform(-d, d) - 2, rc.bottom() + r.uniform(-d, d) - 1),
           QPointF(rc.left() + r.uniform(-d, d) + 3, rc.bottom() + r.uniform(-d, d) - 2)]
    return QPolygonF(pts)


def length(stroke: Stroke) -> float:
    return sum(math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(stroke, stroke[1:]))


def partial(strokes: list[Stroke], frac: float) -> list[Stroke]:
    """The first `frac` (0..1) of the total ink, for the drawing-on animation."""
    if frac >= 1:
        return strokes
    if frac <= 0:
        return []
    lens = [length(s) for s in strokes]
    budget = sum(lens) * frac
    out = []
    for s, L in zip(strokes, lens):
        if budget <= 0:
            break
        if L <= budget:
            out.append(s)
            budget -= L
            continue
        acc, part = 0.0, [s[0]]
        for a, b in zip(s, s[1:]):
            seg = math.hypot(b.x() - a.x(), b.y() - a.y())
            if acc + seg >= budget:
                t = (budget - acc) / (seg or 1)
                part.append(QPointF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t))
                break
            acc += seg
            part.append(b)
        out.append(part)
        break
    return out


def to_path(strokes: list[Stroke]) -> QPainterPath:
    p = QPainterPath()
    for s in strokes:
        if len(s) < 2:
            continue
        p.moveTo(s[0])
        for q in s[1:]:
            p.lineTo(q)
    return p
