"""Richer sketch elements: tables, lists, bar charts and code snippets, plus the non-box node shapes.

Each element is measured here (so the layout gives it the right room), turned into hand-drawn strokes
once (build) and painted every frame (draw). Tables, lists and charts reveal one row / item / bar at a time
("parts", numbered from 1), so the drawing keeps pace with the explanation.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPen

from . import sketch as S
from .sketchstyle import (BAR_FILLS, CODE_BG, F_BAR, F_CELL, F_CODE, F_GROUP, F_HEAD, F_ITEM, FILLS, HILITE,
                          INK, INK_SOFT, _opt, _rtl)

CELL_MAX = 230.0
TITLE_H = 40.0
PLOT_H = 190.0


def _wrap(fm: QFontMetricsF, text: str, width: float) -> QRectF:
    return fm.boundingRect(QRectF(0, 0, width, 2000), Qt.TextWordWrap, text or " ")


def _title_h(node) -> float:
    return TITLE_H if node.get("_titled") else 0.0


# ------------------------------------------------------------------ measuring
def measure(node: dict, base) -> tuple[float, float]:
    """Size of a node in diagram units. `base` measures a plain box (label + sub)."""
    t = node.get("type", "box")
    if t == "table":
        return _measure_table(node)
    if t == "list":
        return _measure_list(node)
    if t == "code":
        return _measure_code(node)
    if t == "bars":
        return _measure_bars(node)
    w, h = base(node)
    sh = node.get("shape", "box")
    if sh == "circle":
        w, h = w * 1.22, max(h * 1.45, w * 0.62)
    elif sh == "diamond":
        w, h = w * 1.55, h * 1.8
    elif sh == "cloud":
        w, h = w * 1.3, h * 1.55
    elif sh == "db":
        h += 30
    elif sh == "doc":
        w += 16
    elif sh == "round":
        w += 12
    return w, h


def text_rect(node: dict, r: QRectF) -> QRectF:
    """Where a plain node's label goes inside its shape."""
    sh = node.get("shape", "box")
    if sh == "circle":
        return QRectF(r.center().x() - r.width() * 0.36, r.center().y() - r.height() * 0.33,
                      r.width() * 0.72, r.height() * 0.66)
    if sh == "cloud":
        return QRectF(r.center().x() - r.width() * 0.34, r.center().y() - r.height() * 0.3,
                      r.width() * 0.68, r.height() * 0.6)
    if sh == "diamond":
        return QRectF(r.center().x() - r.width() * 0.3, r.center().y() - r.height() * 0.28,
                      r.width() * 0.6, r.height() * 0.56)
    if sh == "db":
        return r.adjusted(18, 26, -18, -8)
    if sh == "doc":
        return r.adjusted(20, 14, -34, -14)
    return r.adjusted(24, 16, -24, -16)


def _measure_table(n):
    fc, fh = QFontMetricsF(F_CELL), QFontMetricsF(F_HEAD)
    cols, rows = n["cols"], n["rows"]
    k = max(len(cols), max((len(r) for r in rows), default=0))
    colw = []
    for j in range(k):
        tw = 0.0
        if cols:
            tw = _wrap(fh, cols[j], CELL_MAX).width()
        for r in rows:
            f = fh if (j == 0 and cols and len(r[j]) < 30) else fc      # first column is drawn bold
            tw = max(tw, _wrap(f, r[j], CELL_MAX).width())
        colw.append(max(70.0, min(CELL_MAX, tw) + 28))
    head_h = max(42.0, max((_wrap(fh, c, w - 28).height() for c, w in zip(cols, colw)), default=0) + 18) \
        if cols else 0.0
    row_h = [max(38.0, max((_wrap(fh if (j == 0 and cols and len(c) < 30) else fc, c, w - 28).height()
                            for j, (c, w) in enumerate(zip(r, colw))), default=0) + 16)
             for r in rows]
    th = _title_h(n)
    n["_g"] = {"colw": colw, "head_h": head_h, "row_h": row_h, "title_h": th}
    w = max(sum(colw), QFontMetricsF(F_GROUP).horizontalAdvance(n.get("label", "")) + 20 if th else 0)
    return w, th + head_h + sum(row_h)


def _measure_list(n):
    fi = QFontMetricsF(F_ITEM)
    hs = [_wrap(fi, it, 330).height() + 14 for it in n["items"]]
    ws = [_wrap(fi, it, 330).width() for it in n["items"]]
    th = _title_h(n)
    n["_g"] = {"item_h": hs, "title_h": th}
    tw = QFontMetricsF(F_GROUP).horizontalAdvance(n.get("label", "")) if th else 0
    return max(240.0, max(ws) + 44 + 36, tw + 40), th + sum(hs) + 26


def _measure_code(n):
    fm = QFontMetricsF(F_CODE)
    lh = fm.height() * 1.18
    th = _title_h(n)
    n["_g"] = {"line_h": lh, "title_h": th}
    w = max(fm.horizontalAdvance(ln) for ln in n["code_lines"]) + 40
    tw = QFontMetricsF(F_GROUP).horizontalAdvance(n.get("label", "")) + 40 if th else 0
    return max(260.0, w, tw), th + len(n["code_lines"]) * lh + 28


def _measure_bars(n):
    fb = QFontMetricsF(F_BAR)
    slot = max(78.0, max(fb.horizontalAdvance(b["label"]) for b in n["bars"]) + 16)
    slot = min(slot, 150.0)
    th = _title_h(n)
    n["_g"] = {"slot": slot, "title_h": th}
    tw = QFontMetricsF(F_GROUP).horizontalAdvance(n.get("label", "")) + 40 if th else 0
    return max(len(n["bars"]) * slot + 46, tw, 260.0), th + 28 + PLOT_H + 40


# ------------------------------------------------------------------ strokes (built once per scene)
def build(n: dict, r: QRectF, key: str) -> dict:
    t = n.get("type", "box")
    if t == "table":
        return _build_table(n, r, key)
    if t == "list":
        return _build_list(n, r, key)
    if t == "code":
        return _build_code(n, r, key)
    if t == "bars":
        return _build_bars(n, r, key)
    strokes, fill = S.shape(n.get("shape", "box"), r, key)
    return {"strokes": strokes, "fill": fill, "parts": []}


def _ln(a, b, key, rough=1.0):
    return S.line(a, b, key, rough=rough, double=False)


def _build_table(n, r, key):
    g = n["_g"]
    x0, x1 = r.left(), r.left() + sum(g["colw"])
    # column j's (left, width); Hebrew tables start from the right
    rtl = _rtl(" ".join(n["cols"] + [c for row in n["rows"] for c in row]))
    cols_x, x = [], (x1 if rtl else x0)
    for w in g["colw"]:
        if rtl:
            x -= w
            cols_x.append((x, w))
        else:
            cols_x.append((x, w))
            x += w
    xs = sorted({x0, x1} | {cx for cx, _ in cols_x} | {cx + w for cx, w in cols_x})
    y = r.top() + g["title_h"]
    frame = _ln(QPointF(x0, y), QPointF(x1, y), key + "top", 1.1)
    head = None
    if g["head_h"]:
        y2 = y + g["head_h"]
        frame += _ln(QPointF(x0, y), QPointF(x0, y2), key + "hl") + _ln(QPointF(x1, y), QPointF(x1, y2), key + "hr")
        frame += S.line(QPointF(x0, y2), QPointF(x1, y2), key + "hb", rough=1.1, double=True)
        for j, x in enumerate(xs[1:-1]):
            frame += _ln(QPointF(x, y), QPointF(x, y2), f"{key}hc{j}", 0.8)
        head = QRectF(x0, y, x1 - x0, g["head_h"])
        y = y2
    parts = []
    for i, h in enumerate(g["row_h"]):
        y2 = y + h
        st = _ln(QPointF(x0, y), QPointF(x0, y2), f"{key}l{i}") + _ln(QPointF(x1, y), QPointF(x1, y2), f"{key}r{i}")
        st += _ln(QPointF(x0, y2), QPointF(x1, y2), f"{key}b{i}", 0.9)
        for j, x in enumerate(xs[1:-1]):
            st += _ln(QPointF(x, y), QPointF(x, y2), f"{key}c{i}_{j}", 0.7)
        parts.append({"strokes": st, "rect": QRectF(x0, y, x1 - x0, h)})
        y = y2
    return {"strokes": frame, "fill": None, "parts": parts, "head": head, "cols_x": cols_x}


def _build_list(n, r, key):
    g = n["_g"]
    strokes, fill = S.rect(r, key, rough=1.3), S.fill_poly(r, key)
    y = r.top() + g["title_h"] + 13
    parts = []
    for i, h in enumerate(g["item_h"]):
        mc = QPointF(r.left() + 30, y + min(h, 40) / 2)
        if n.get("numbered"):
            mark = S.ellipse(QRectF(mc.x() - 13, mc.y() - 13, 26, 26), f"{key}m{i}", rough=0.9)
        else:
            mark = _ln(QPointF(mc.x() - 6, mc.y()), QPointF(mc.x() + 6, mc.y() + 1), f"{key}m{i}", 0.6)
        parts.append({"strokes": mark, "rect": QRectF(r.left() + 8, y, r.width() - 16, h), "mark": mc})
        y += h
    if g["title_h"]:
        ty = r.top() + g["title_h"]
        strokes = strokes + _ln(QPointF(r.left() + 14, ty), QPointF(r.right() - 14, ty), key + "tl", 0.7)
    return {"strokes": strokes, "fill": fill, "parts": parts}


def _build_code(n, r, key):
    strokes, fill = S.rect(r, key, rough=1.1, double=False), S.fill_poly(r, key)
    return {"strokes": strokes, "fill": fill, "parts": [], "code": True}


def _build_bars(n, r, key):
    g = n["_g"]
    left = r.left() + 34
    base = r.bottom() - 40
    top = base - PLOT_H
    frame = S.line(QPointF(left - 6, base), QPointF(r.right() - 6, base), key + "x", rough=1.0, double=True)
    frame += _ln(QPointF(left, base + 6), QPointF(left, top - 10), key + "y", 0.9)
    frame += S.arrowhead(QPointF(left, top - 12), -math.pi / 2, key + "ya", size=10)
    vmax = max(b["value"] for b in n["bars"]) or 1.0
    parts = []
    for i, b in enumerate(n["bars"]):
        x = left + 14 + i * g["slot"]
        bw = min(56.0, g["slot"] - 22)
        h = max(4.0, PLOT_H * 0.92 * b["value"] / vmax)
        rc = QRectF(x + (g["slot"] - 14 - bw) / 2, base - h, bw, h)
        parts.append({"strokes": S.rect(rc, f"{key}b{i}", rough=1.0, double=False), "hatch": S.hatch(rc, f"{key}b{i}"),
                      "bar": rc, "rect": QRectF(x - 4, top - 6, g["slot"] - 6, PLOT_H + 46),
                      "slot": QRectF(x - 4, base + 4, g["slot"] - 6, 34)})
    return {"strokes": frame, "fill": None, "parts": parts, "vmax": vmax}


# ------------------------------------------------------------------ painting (inside the diagram transform)
def draw(qp, canvas, n: dict, r: QRectF, sh: dict, p: float, part_p, now: float, focus_part: int,
         focus_t: float):
    """Paint a rich node. p = the node's own progress (0..1), part_p(k) = progress of part k (1-based)."""
    t = n.get("type")
    ink = QPen(INK, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    if t in ("list", "code"):
        fill = QColor(CODE_BG if t == "code" else FILLS.get(str(n.get("style", "")).lower(), FILLS[""]))
        a = min(1.0, p * 1.5)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(60, 45, 30, int(22 * a)))
        qp.drawPolygon(sh["fill"].translated(4, 5))
        fill.setAlpha(int((235 if t == "code" else 225) * a))
        qp.setBrush(fill)
        qp.drawPolygon(sh["fill"])
    if focus_part and 0 < focus_part <= len(sh["parts"]):      # highlighter under the text
        k = (now - focus_t) / 0.35
        rc = sh["parts"][focus_part - 1]["rect"]
        e = 1 - (1 - min(1.0, max(0.0, k))) ** 3
        qp.save()
        qp.setPen(Qt.NoPen)
        qp.setBrush(HILITE)
        rtl = _rtl(" ".join(str(c) for c in n.get("cols", []) + n.get("items", [])))
        w = rc.width() * e
        qp.drawRoundedRect(QRectF(rc.right() - w if rtl else rc.left(), rc.top() + 2, w, rc.height() - 4), 6, 6)
        qp.restore()
    _title(qp, n, r, p)
    if t == "table":
        _draw_table(qp, canvas, n, r, sh, p, part_p, ink)
    elif t == "list":
        canvas._ink(qp, S.partial(sh["strokes"], p), ink)
        _draw_list(qp, canvas, n, r, sh, part_p)
    elif t == "code":
        canvas._ink(qp, S.partial(sh["strokes"], p), QPen(INK_SOFT, 1.5, Qt.SolidLine, Qt.RoundCap))
        _draw_code(qp, n, r, p, now)
    elif t == "bars":
        canvas._ink(qp, S.partial(sh["strokes"], p), ink)
        _draw_bars(qp, canvas, n, sh, part_p)


def _title(qp, n, r, p):
    th = n.get("_g", {}).get("title_h", 0)
    if not th or p <= 0:
        return
    lab = str(n.get("label", ""))
    qp.save()
    qp.setOpacity(qp.opacity() * min(1.0, p * 1.4))
    qp.setFont(F_GROUP)
    qp.setPen(INK)
    inset = 14 if n.get("type") in ("list", "code") else 2
    qp.drawText(QRectF(r.left() + inset, r.top() + 4, r.width() - 2 * inset, th - 6), lab,
                _opt(lab, center=n.get("type") in ("table", "bars")))
    qp.restore()


def _cell(qp, text, rc, bold=False):
    qp.setFont(F_HEAD if bold else F_CELL)
    o = _opt(text, center=len(text) <= 8)
    o.setAlignment(o.alignment() | Qt.AlignVCenter)
    qp.drawText(rc.adjusted(14, 8, -14, -8), text, o)


def _draw_table(qp, canvas, n, r, sh, p, part_p, ink):
    cols_x = sh["cols_x"]

    def col_rect(j, y, h):
        cx, w = cols_x[j]
        return QRectF(cx, y, w, h)
    if sh.get("head") is not None and p > 0:
        hd = sh["head"]
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(255, 216, 186, int(200 * min(1.0, p * 1.5))))
        qp.drawRect(hd.adjusted(1, 1, -1, -1))
    for i, part in enumerate(sh["parts"]):
        a = part_p(i + 1)
        if a > 0 and i % 2 == 1:
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(120, 100, 70, int(16 * a)))
            qp.drawRect(part["rect"].adjusted(1, 1, -1, -1))
    canvas._ink(qp, S.partial(sh["strokes"], p), ink)
    soft = QPen(INK, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    qp.setPen(INK)
    if sh.get("head") is not None and p > 0.4:
        qp.save()
        qp.setOpacity(qp.opacity() * min(1.0, (p - 0.4) / 0.4))
        qp.setPen(INK)
        for j, c in enumerate(n["cols"]):
            _cell(qp, c, col_rect(j, sh["head"].top(), sh["head"].height()), bold=True)
        qp.restore()
    for i, part in enumerate(sh["parts"]):
        a = part_p(i + 1)
        if a <= 0:
            continue
        canvas._ink(qp, S.partial(part["strokes"], a), soft)
        if a > 0.3:
            qp.save()
            qp.setOpacity(qp.opacity() * min(1.0, (a - 0.3) / 0.45))
            qp.setPen(INK)
            for j, c in enumerate(n["rows"][i]):
                _cell(qp, c, col_rect(j, part["rect"].top(), part["rect"].height()), bold=(j == 0 and len(c) < 30
                                                                                          and bool(n["cols"])))
            qp.restore()


def _draw_list(qp, canvas, n, r, sh, part_p):
    rtl = _rtl(" ".join(n["items"]))
    for i, part in enumerate(sh["parts"]):
        a = part_p(i + 1)
        if a <= 0:
            continue
        mc = part["mark"]
        if rtl:
            mc = QPointF(r.right() - (mc.x() - r.left()), mc.y())
        qp.save()
        if rtl:
            qp.translate(r.left() + r.right(), 0)
            qp.scale(-1, 1)
        canvas._ink(qp, S.partial(part["strokes"], a), QPen(INK, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        qp.restore()
        qp.save()
        qp.setOpacity(qp.opacity() * min(1.0, a / 0.6))
        qp.setPen(INK)
        if n.get("numbered"):
            qp.setFont(F_HEAD)
            qp.drawText(QRectF(mc.x() - 14, mc.y() - 14, 28, 28), Qt.AlignCenter, str(i + 1))
        qp.setFont(F_ITEM)
        rc = part["rect"]
        tr = QRectF(rc.left() + 44, rc.top() + 6, rc.width() - 52, rc.height() - 8) if not rtl else \
            QRectF(rc.left() + 8, rc.top() + 6, rc.width() - 52, rc.height() - 8)
        qp.drawText(tr, n["items"][i], _opt(n["items"][i], center=False))
        qp.restore()


def _draw_code(qp, n, r, p, now):
    g = n["_g"]
    lines = n["code_lines"]
    shown = int(len(lines) * min(1.0, max(0.0, (p - 0.2) / 0.8)) + 0.999) if p < 1 else len(lines)
    qp.save()
    qp.setFont(F_CODE)
    y = r.top() + g["title_h"] + 14
    for i, ln in enumerate(lines[:shown]):
        qp.setPen(QColor(110, 104, 96) if ln.lstrip().startswith(("#", "//", "--")) else INK)
        qp.drawText(QRectF(r.left() + 20, y, r.width() - 30, g["line_h"]), Qt.AlignLeft | Qt.AlignVCenter, ln)
        y += g["line_h"]
    qp.restore()


def _draw_bars(qp, canvas, n, sh, part_p):
    unit = n.get("unit", "")
    for i, part in enumerate(sh["parts"]):
        a = part_p(i + 1)
        if a <= 0:
            continue
        b = n["bars"][i]
        bar = part["bar"]
        grow = 1 - (1 - min(1.0, a)) ** 3
        qp.save()
        qp.translate(0, bar.bottom())
        qp.scale(1, max(0.02, grow))
        qp.translate(0, -bar.bottom())
        style = str(b.get("style", "") or "").lower()
        col = QColor(FILLS[style] if style and style in FILLS else BAR_FILLS[i % len(BAR_FILLS)])
        col.setAlpha(210)
        qp.setPen(Qt.NoPen)
        qp.setBrush(col)
        qp.drawRect(bar.adjusted(1, 1, -1, 0))
        canvas._ink(qp, part["hatch"], QPen(QColor(60, 50, 40, 90), 1.1, Qt.SolidLine, Qt.RoundCap))
        canvas._ink(qp, part["strokes"], QPen(INK, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        qp.restore()
        qp.save()
        qp.setOpacity(qp.opacity() * min(1.0, a / 0.5))
        qp.setPen(INK)
        qp.setFont(F_BAR)
        v = b["value"]
        vs = (f"{v:.0f}" if abs(v - round(v)) < 1e-9 else f"{v:.1f}") + unit
        if grow > 0.9:
            qp.drawText(QRectF(bar.center().x() - 50, bar.top() - 26, 100, 22), Qt.AlignCenter, vs)
        qp.drawText(part["slot"], Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                    QFontMetricsF(F_BAR).elidedText(b["label"], Qt.ElideRight, part["slot"].width()))
        qp.restore()
