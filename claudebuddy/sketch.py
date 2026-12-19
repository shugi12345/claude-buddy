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


# ------------------------------------------------------------------ more shapes
def polygon(pts: list[QPointF], key: str, rough: float = 1.4, double: bool = True) -> list[Stroke]:
    """A closed shape drawn side by side, each side slightly overshooting (like rect())."""
    r = rng_for(key)
    out = []
    n = len(pts)
    for pas in range(2 if double else 1):
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % n]
            dx, dy = b.x() - a.x(), b.y() - a.y()
            L = math.hypot(dx, dy) or 1.0
            o = min(5.0, rough * 2.5) * r.random()
            a2 = QPointF(a.x() - dx / L * o, a.y() - dy / L * o)
            b2 = QPointF(b.x() + dx / L * o * 0.5, b.y() + dy / L * o * 0.5)
            out.append(_bowed(a2, b2, r, rough * (1 if pas == 0 else 0.7)))
    return out


def closed_curve(pts: list[QPointF], key: str, rough: float = 1.2, double: bool = True) -> list[Stroke]:
    """A wobbly loop through dense outline points (circles, clouds, rounded boxes)."""
    r = rng_for(key)
    out = []
    n = len(pts)
    for pas in range(2 if double else 1):
        ph = r.uniform(0, math.tau)
        amp = rough * (0.8 if pas == 0 else 0.55)
        start = r.randrange(n)
        seq = []
        over = int(n * (1.04 if pas == 0 else 1.0))
        for i in range(over + 1):
            p = pts[(start + i) % n]
            q = pts[(start + i + 1) % n]
            dx, dy = q.x() - p.x(), q.y() - p.y()
            L = math.hypot(dx, dy) or 1.0
            off = amp * math.sin(ph + i * 0.35)
            seq.append(QPointF(p.x() - dy / L * off, p.y() + dx / L * off))
        out.append(seq)
    return out


def outline(shape: str, rc: QRectF) -> list[QPointF]:
    """Dense outline points of a node shape (also used as its fill)."""
    cx, cy, w, h = rc.center().x(), rc.center().y(), rc.width(), rc.height()
    if shape == "circle":
        return [QPointF(cx + w / 2 * math.cos(t), cy + h / 2 * math.sin(t))
                for t in (math.tau * i / 64 for i in range(64))]
    if shape == "cloud":
        pts = []
        for i in range(96):
            t = math.tau * i / 96
            bump = 1 + 0.09 * abs(math.sin(4.5 * t))
            pts.append(QPointF(cx + w / 2 * 0.92 * bump * math.cos(t), cy + h / 2 * 0.9 * bump * math.sin(t)))
        return pts
    if shape == "round":
        rad = min(h / 2, 30)
        path = QPainterPath()
        path.addRoundedRect(rc, rad, rad)
        return [path.pointAtPercent(i / 80) for i in range(80)]
    if shape == "diamond":
        return [QPointF(cx, rc.top()), QPointF(rc.right(), cy), QPointF(cx, rc.bottom()), QPointF(rc.left(), cy)]
    if shape == "doc":
        f = min(26.0, w * 0.18)
        return [rc.topLeft(), QPointF(rc.right() - f, rc.top()), QPointF(rc.right(), rc.top() + f),
                rc.bottomRight(), rc.bottomLeft()]
    if shape == "db":
        e = min(24.0, h * 0.22)
        top = [QPointF(cx + w / 2 * math.cos(t), rc.top() + e / 2 + e / 2 * math.sin(t))
               for t in (math.pi + math.pi * i / 24 for i in range(25))]
        bot = [QPointF(cx + w / 2 * math.cos(t), rc.bottom() - e / 2 + e / 2 * math.sin(t))
               for t in (math.pi * i / 24 for i in range(25))]
        return top + bot
    return [rc.topLeft(), rc.topRight(), rc.bottomRight(), rc.bottomLeft()]


def shape(shape: str, rc: QRectF, key: str) -> tuple[list[Stroke], QPolygonF]:
    """(pen strokes, fill polygon) for a node of the given shape."""
    pts = outline(shape, rc)
    fill = QPolygonF(pts)
    if shape in ("circle", "cloud", "round"):
        return closed_curve(pts, key, rough=1.1), fill
    if shape == "diamond":
        return polygon(pts, key), fill
    if shape == "doc":
        f = min(26.0, rc.width() * 0.18)
        corner = QPointF(rc.right() - f, rc.top() + f)
        fold = line(QPointF(rc.right() - f, rc.top()), corner, key + "f1", double=False) + \
            line(corner, QPointF(rc.right(), rc.top() + f), key + "f2", double=False)
        return polygon(pts, key) + fold, fill
    if shape == "db":
        e = min(24.0, rc.height() * 0.22)
        cx, w = rc.center().x(), rc.width()
        ring = [QPointF(cx + w / 2 * math.cos(t), rc.top() + e / 2 + e / 2 * math.sin(t))
                for t in (math.tau * i / 48 for i in range(48))]
        bottom = [QPointF(cx + w / 2 * math.cos(t), rc.bottom() - e / 2 + e / 2 * math.sin(t))
                  for t in (math.pi * i / 24 for i in range(25))]
        sides = line(QPointF(rc.left(), rc.top() + e / 2), QPointF(rc.left(), rc.bottom() - e / 2), key + "l") + \
            line(QPointF(rc.right(), rc.top() + e / 2), QPointF(rc.right(), rc.bottom() - e / 2), key + "r")
        return closed_curve(ring, key + "t", rough=0.8) + sides + [list(reversed(bottom))], fill
    return rect(rc, key), fill_poly(rc, key)


def hatch(rc: QRectF, key: str, gap: float = 9.0) -> list[Stroke]:
    """Diagonal pencil hatching inside rc (for chart bars): lines x + y = const, clipped to the box."""
    r = rng_for(key + "x")
    out = []
    x0, y0, x1, y1 = rc.left(), rc.top(), rc.right(), rc.bottom()
    s = x0 + y0 + gap / 2
    while s < x1 + y1:
        ylo, yhi = max(y0, s - x1), min(y1, s - x0)
        if yhi - ylo > 3:
            a = QPointF(s - yhi + r.uniform(-0.8, 0.8), yhi)
            b = QPointF(s - ylo + r.uniform(-0.8, 0.8), ylo)
            out.append(_bowed(a, b, r, 0.45, steps=4))
        s += gap
    return out
