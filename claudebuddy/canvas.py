"""Explainer canvas: dims the screen and draws a fresh diagram that builds up in sync with speech.

The window is opaque (a darkened snapshot of the screen is its background), which keeps 30 fps
animation cheap. It's excluded from screenshots, accepts clicks (click = close, or the corner buttons).
"""
from __future__ import annotations

import math
import time

import mss
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPolygonF,
                           QTextOption)
from PySide6.QtWidgets import QWidget

from . import layout as L
from . import winutil
from .overlay import screen_phys_rect

ACCENT = QColor(217, 119, 87)
ACCENT2 = QColor(240, 178, 122)
CARD = QColor(36, 32, 29)
TEXT = QColor(246, 241, 236)
SUB = QColor(190, 178, 168)
STYLE_COLORS = {"primary": ACCENT, "muted": QColor(120, 110, 102), "warn": QColor(226, 92, 80),
                "good": QColor(96, 184, 122), "info": QColor(98, 156, 226)}

F_LABEL = QFont("Segoe UI", 15)
F_LABEL.setWeight(QFont.DemiBold)
F_SUB = QFont("Segoe UI", 11)
F_ICON = QFont("Segoe UI Emoji", 16)
F_GROUP = QFont("Segoe UI", 11)
F_GROUP.setWeight(QFont.Bold)
F_TITLE = QFont("Segoe UI", 22)
F_TITLE.setWeight(QFont.DemiBold)
F_CAPTION = QFont("Segoe UI", 15)
F_EDGE = QFont("Segoe UI", 10)
F_BTN = QFont("Segoe UI", 11)


def _rtl(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and sum("\u0590" <= c <= "\u05ff" for c in letters) / len(letters) > 0.3


def _opt(text: str, center=True) -> QTextOption:
    o = QTextOption()
    o.setWrapMode(QTextOption.WordWrap)
    rtl = _rtl(text)
    o.setTextDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
    o.setAlignment(Qt.AlignHCenter if center else (Qt.AlignRight if rtl else Qt.AlignLeft))
    return o


WRAP_W = 230.0


def measure(node: dict) -> tuple[float, float]:
    """Real text measurement for the layout engine (in canvas units = px at scale 1)."""
    label, sub = str(node.get("label", "")), str(node.get("sub", "") or "")
    fl, fs = QFontMetricsF(F_LABEL), QFontMetricsF(F_SUB)
    lr = fl.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, label)
    sr = fs.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, sub) if sub else QRectF()
    icon = 34 if node.get("icon") else 0
    w = max(lr.width() + icon, sr.width()) + 40
    h = lr.height() + (sr.height() + 4 if sub else 0) + 28
    return max(130.0, w), max(58.0, h)


def _mirror(lay: L.Layout):
    """Right-to-left reading order for Hebrew diagrams."""
    W = lay.width
    for d in (lay.nodes, lay.groups):
        for k, r in d.items():
            d[k] = L.Rect(W - r.x - r.w, r.y, r.w, r.h)
    for e in lay.edges:
        e.p1 = (W - e.p1[0], e.p1[1])
        e.p2 = (W - e.p2[0], e.p2[1])


class ExplainCanvas(QWidget):
    closed = Signal()
    replay = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setCursor(Qt.ArrowCursor)
        self.bg: QImage | None = None
        self.lay: L.Layout | None = None
        self.old: tuple | None = None          # (layout, visible, t) for cross-fade between scenes
        self.visible: dict[str, float] = {}    # id -> time it appeared
        self.focus_id = ""
        self.focus_t = 0.0
        self.notes: list[tuple[str, str, float]] = []
        self.caption = ""
        self.hint = ""
        self.scale = 1.0
        self.off = QPointF(0, 0)
        self.scene_t = 0.0
        self.btn_replay = QRectF()
        self.btn_close = QRectF()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.update)
        self._native = False

    # ------------------------------------------------------------ open/close
    def open_on(self, screen):
        l, t, w, h = screen_phys_rect(screen)
        try:
            with mss.mss() as sct:
                raw = sct.grab({"left": l, "top": t, "width": w, "height": h})
            img = QImage(raw.bgra, raw.width, raw.height, QImage.Format_RGB32).copy()
            small = img.scaled(max(1, img.width() // 10), max(1, img.height() // 10), Qt.IgnoreAspectRatio,
                               Qt.SmoothTransformation)
            img = small.scaled(img.width(), img.height(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            img.setDevicePixelRatio(screen.devicePixelRatio())
            self.bg = img
        except Exception:  # noqa: BLE001
            self.bg = None
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.lay, self.old = None, None
        self.visible, self.notes, self.focus_id, self.caption = {}, [], "", ""
        self.show()
        self.raise_()
        if not self._native:
            winutil.exclude_from_capture(int(self.winId()))
            self._native = True
        self.timer.start()

    def close_canvas(self):
        if self.isVisible():
            self.hide()
            self.timer.stop()
            self.closed.emit()

    # ------------------------------------------------------------ content
    def set_scene(self, scene: dict):
        if self.lay is not None:
            self.old = (self.lay, dict(self.visible), time.monotonic(), self.scale, QPointF(self.off))
        self.lay = L.layout(scene, measure)
        texts = [str(v.get("label", "")) for v in self.lay.info.values() if isinstance(v, dict)]
        if _rtl(" ".join(texts) + " " + str(scene.get("title", ""))):
            _mirror(self.lay)
        self.visible, self.notes, self.focus_id = {}, [], ""
        self.scene_t = time.monotonic()
        self._fit()

    def show_ids(self, ids: list[str]):
        if not self.lay:
            return
        now = time.monotonic()
        for k, i in enumerate(ids):
            if i in self.lay.groups or i in self.lay.nodes or any(e.id == i for e in self.lay.edges):
                self.visible.setdefault(i, now + k * 0.12)
                if i in self.lay.nodes:
                    g = self.lay.info[i].get("in")
                    if g:
                        self.visible.setdefault(g, now)

    def show_all(self):
        if not self.lay:
            return
        ids = list(self.lay.groups) + list(self.lay.nodes) + [e.id for e in self.lay.edges]
        self.show_ids([i for i in ids if i not in self.visible])

    def focus(self, nid: str):
        if self.lay and (nid in self.lay.nodes or nid in self.lay.groups):
            self.show_ids([nid])
            self.focus_id, self.focus_t = nid, time.monotonic()

    def unfocus(self):
        self.focus_id = ""

    def note(self, near: str, text: str):
        if self.lay and near in self.lay.nodes:
            self.notes.append((near, text, time.monotonic()))

    def set_caption(self, text: str):
        self.caption = text.strip()

    def node_center(self, nid: str) -> QPointF | None:
        """Global logical point at the node's top-right-ish edge, for the buddy to point at."""
        if not self.lay:
            return None
        r = self.lay.nodes.get(nid) or self.lay.groups.get(nid)
        if not r:
            return None
        p = self._map(QPointF(r.x + r.w * 0.82, r.y + r.h * 0.72))
        return QPointF(self.geometry().topLeft()) + p

    # ------------------------------------------------------------ geometry
    def _fit(self):
        if not self.lay or self.lay.width <= 0:
            return
        W, H = self.width(), self.height()
        top, bottom = 110, 130
        sx = (W * 0.88) / self.lay.width
        sy = (H - top - bottom) / self.lay.height
        self.scale = max(0.45, min(1.45, sx, sy))
        dw, dh = self.lay.width * self.scale, self.lay.height * self.scale
        self.off = QPointF((W - dw) / 2, top + max(0, (H - top - bottom - dh) / 2))

    def _map(self, p: QPointF, scale=None, off=None) -> QPointF:
        s = self.scale if scale is None else scale
        o = self.off if off is None else off
        return QPointF(o.x() + p.x() * s, o.y() + p.y() * s)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    # ------------------------------------------------------------ input
    def mousePressEvent(self, e):  # noqa: N802
        p = e.position()
        if self.btn_replay.contains(p):
            self.replay.emit()
            return
        self.close_canvas()

    # ------------------------------------------------------------ painting
    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setRenderHint(QPainter.TextAntialiasing)
        now = time.monotonic()
        if self.bg is not None:
            qp.drawImage(QRectF(self.rect()), self.bg)
        else:
            qp.fillRect(self.rect(), QColor(20, 18, 17))
        qp.fillRect(self.rect(), QColor(12, 11, 10, 228))
        # old scene fading out
        if self.old:
            lay, vis, t0, sc, off = self.old
            a = 1 - (now - t0) / 0.35
            if a <= 0:
                self.old = None
            else:
                qp.save()
                qp.setOpacity(a)
                self._draw_layout(qp, lay, {k: -10 for k in vis}, now, sc, off, title=False)
                qp.restore()
        if self.lay:
            fade = min(1.0, (now - self.scene_t) / 0.35) if self.old else 1.0
            qp.save()
            qp.setOpacity(fade)
            self._draw_layout(qp, self.lay, self.visible, now, self.scale, self.off, title=True)
            qp.restore()
        self._draw_chrome(qp)
        qp.end()

    def _draw_layout(self, qp, lay: L.Layout, vis: dict, now, scale, off, title=True):
        def appear(i, dur=0.28):
            t = vis.get(i)
            if t is None or now < t:
                return 0.0
            return min(1.0, (now - t) / dur)

        if title and lay.info.get("__title__"):
            qp.setFont(F_TITLE)
            qp.setPen(TEXT)
            t = lay.info["__title__"]
            qp.drawText(QRectF(40, 34, self.width() - 80, 50), t, _opt(t))
            qp.setPen(QPen(ACCENT, 3, Qt.SolidLine, Qt.RoundCap))
            qp.drawLine(QPointF(self.width() / 2 - 40, 86), QPointF(self.width() / 2 + 40, 86))
        focus = self.focus_id if lay is self.lay else ""
        dim_others = bool(focus)
        # groups
        for gid, r in lay.groups.items():
            a = appear(gid, 0.35)
            if a <= 0:
                continue
            rr = QRectF(self._map(QPointF(r.x, r.y), scale, off), self._map(QPointF(r.x + r.w, r.y + r.h), scale, off))
            qp.save()
            qp.setOpacity(qp.opacity() * a * (1.0 if not dim_others or focus == gid else 0.75))
            qp.setBrush(QColor(255, 255, 255, 12))
            pen = QPen(QColor(150, 120, 100, 170), 1.6, Qt.DashLine)
            if focus == gid:
                pen = QPen(ACCENT2, 2.4)
            qp.setPen(pen)
            qp.drawRoundedRect(rr, 18 * scale, 18 * scale)
            qp.setFont(F_GROUP)
            qp.setPen(ACCENT2)
            lab = str(lay.info[gid].get("label", gid)).upper() if not _rtl(str(lay.info[gid].get("label", ""))) \
                else str(lay.info[gid].get("label", gid))
            qp.drawText(rr.adjusted(16 * scale, 9 * scale, -16 * scale, 0), lab, _opt(lab, center=False))
            qp.restore()
        # edges
        labels = []
        for e in lay.edges:
            ta = vis.get(e.id)
            ts, td = vis.get(e.src), vis.get(e.dst)
            if ta is None and ts is not None and td is not None:
                ta = max(ts, td) + 0.25          # auto-draw once both ends are visible
            if ta is None or now < ta:
                continue
            prog = min(1.0, (now - ta) / 0.45)
            self._draw_edge(qp, e, prog, scale, off, dim=dim_others and focus not in (e.src, e.dst))
            if prog >= 1 and e.label:
                labels.append((e, dim_others and focus not in (e.src, e.dst)))
        # nodes
        for nid, r in lay.nodes.items():
            a = appear(nid)
            if a <= 0:
                continue
            self._draw_node(qp, lay.info[nid], r, a, scale, off, focus == nid, dim_others and focus != nid, now)
        for e, dim in labels:
            self._edge_label(qp, lay, e, scale, off, dim)
        # notes
        for near, text, t0 in (self.notes if lay is self.lay else []):
            r = lay.nodes.get(near)
            if not r:
                continue
            a = min(1.0, (now - t0) / 0.3)
            p = self._map(QPointF(r.x + r.w + 14, r.y), scale, off)
            qp.save()
            qp.setOpacity(qp.opacity() * a)
            qp.setFont(F_SUB)
            fm = QFontMetricsF(F_SUB)
            br = fm.boundingRect(QRectF(0, 0, 260, 400), Qt.TextWordWrap, text)
            box = QRectF(p.x(), p.y(), br.width() + 22, br.height() + 14)
            if box.right() > self.width() - 10:
                box.moveRight(self._map(QPointF(r.x - 14, r.y), scale, off).x())
            qp.setBrush(QColor(60, 48, 40, 235))
            qp.setPen(QPen(ACCENT2, 1.2))
            qp.drawRoundedRect(box, 9, 9)
            qp.setPen(TEXT)
            qp.drawText(box.adjusted(11, 7, -11, -7), text, _opt(text, center=False))
            qp.restore()

    def _draw_node(self, qp, info, r, a, scale, off, focused, dimmed, now):
        p1 = self._map(QPointF(r.x, r.y), scale, off)
        rr = QRectF(p1.x(), p1.y(), r.w * scale, r.h * scale)
        k = 0.9 + 0.1 * (1 - (1 - a) ** 3)
        c = rr.center()
        qp.save()
        qp.setOpacity(qp.opacity() * a * (0.55 if dimmed else 1.0))
        qp.translate(c)
        qp.scale(k, k)
        qp.translate(-c)
        color = STYLE_COLORS.get(str(info.get("style", "")).lower(), ACCENT)
        if focused:
            pulse = 0.5 + 0.5 * math.sin(now * 4)
            for w, al in ((16, 30), (9, 60)):
                qp.setPen(QPen(QColor(color.red(), color.green(), color.blue(), int(al + 40 * pulse)), w))
                qp.setBrush(Qt.NoBrush)
                qp.drawRoundedRect(rr, 14 * scale, 14 * scale)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(0, 0, 0, 90))
        qp.drawRoundedRect(rr.translated(0, 4 * scale), 14 * scale, 14 * scale)
        qp.setBrush(CARD)
        qp.setPen(QPen(color, 2.2 if focused else 1.6))
        qp.drawRoundedRect(rr, 14 * scale, 14 * scale)
        # accent strip
        qp.setPen(Qt.NoPen)
        qp.setBrush(color)
        strip = QRectF(rr.left() + 14 * scale, rr.top(), rr.width() - 28 * scale, 3 * scale)
        qp.drawRoundedRect(strip, 1.5 * scale, 1.5 * scale)
        # text (laid out at scale 1 then scaled, so wrapping matches the measurement)
        qp.translate(rr.topLeft())
        qp.scale(scale, scale)
        inner = QRectF(0, 0, r.w, r.h).adjusted(18, 13, -18, -12)
        label, sub, icon = str(info.get("label", "")), str(info.get("sub", "") or ""), str(info.get("icon", "") or "")
        fl = QFontMetricsF(F_LABEL)
        lr = fl.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, label)
        y = inner.top() + (inner.height() - lr.height() - (QFontMetricsF(F_SUB).boundingRect(
            QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, sub).height() + 4 if sub else 0)) / 2
        x = inner.left() + (inner.width() - lr.width() - (34 if icon else 0)) / 2
        if icon:
            qp.setFont(F_ICON)
            qp.setPen(TEXT)
            qp.drawText(QRectF(x, y - 2, 32, lr.height() + 4), Qt.AlignCenter, icon)
            x += 34
        qp.setFont(F_LABEL)
        qp.setPen(TEXT)
        qp.drawText(QRectF(x, y, lr.width() + 2, lr.height()), label, _opt(label))
        if sub:
            qp.setFont(F_SUB)
            qp.setPen(SUB)
            qp.drawText(QRectF(inner.left(), y + lr.height() + 4, inner.width(), 400), sub, _opt(sub))
        qp.restore()

    def _draw_edge(self, qp, e: L.EdgeGeom, prog, scale, off, dim=False):
        a = self._map(QPointF(*e.p1), scale, off)
        path = self._edge_path(e, scale, off)
        n = 40
        pts = [path.pointAtPercent(i / n * prog) for i in range(n + 1)]
        part = QPainterPath(pts[0])
        for p in pts[1:]:
            part.lineTo(p)
        qp.save()
        qp.setOpacity(qp.opacity() * (0.45 if dim else 1.0))
        style = Qt.DashLine if e.style == "dashed" else Qt.SolidLine
        qp.setPen(QPen(QColor(217, 119, 87, 60), 7, Qt.SolidLine, Qt.RoundCap))
        qp.drawPath(part)
        qp.setPen(QPen(ACCENT2, 2.4, style, Qt.RoundCap))
        qp.drawPath(part)
        tip = pts[-1]
        ang = math.radians(-path.angleAtPercent(max(0.0, min(1.0, prog - 0.001))))
        self._arrow(qp, tip, ang)
        if e.both and prog >= 1:
            self._arrow(qp, a, math.radians(-path.angleAtPercent(0.001)) + math.pi)
        qp.restore()

    def _edge_path(self, e, scale, off):
        a = self._map(QPointF(*e.p1), scale, off)
        b = self._map(QPointF(*e.p2), scale, off)
        path = QPainterPath(a)
        via = getattr(e, "via", None)
        if via:
            v = self._map(QPointF(*via), scale, off)
            if e.vertical:
                path.cubicTo(QPointF(a.x(), (a.y() + v.y()) / 2), QPointF(v.x(), (a.y() + v.y()) / 2), v)
                path.cubicTo(QPointF(v.x(), (v.y() + b.y()) / 2), QPointF(b.x(), (v.y() + b.y()) / 2), b)
            else:
                path.cubicTo(QPointF((a.x() + v.x()) / 2, a.y()), QPointF((a.x() + v.x()) / 2, v.y()), v)
                path.cubicTo(QPointF((v.x() + b.x()) / 2, v.y()), QPointF((v.x() + b.x()) / 2, b.y()), b)
        elif e.vertical:
            my = (a.y() + b.y()) / 2
            path.cubicTo(QPointF(a.x(), my), QPointF(b.x(), my), b)
        else:
            mx = (a.x() + b.x()) / 2
            path.cubicTo(QPointF(mx, a.y()), QPointF(mx, b.y()), b)
        return path

    def _edge_label(self, qp, lay, e, scale, off, dim):
        qp.save()
        qp.setOpacity(qp.opacity() * (0.45 if dim else 1.0))
        path = self._edge_path(e, scale, off)
        qp.setFont(F_EDGE)
        fm = QFontMetricsF(F_EDGE)
        w = fm.horizontalAdvance(e.label) + 18
        rects = []
        for r in lay.nodes.values():
            tl = self._map(QPointF(r.x, r.y), scale, off)
            rects.append(QRectF(tl.x() - 4, tl.y() - 4, r.w * scale + 8, r.h * scale + 8))
        box = None
        for t in (0.5, 0.4, 0.6, 0.3, 0.7, 0.22, 0.78, 0.15, 0.85):
            mid = path.pointAtPercent(t)
            cand = QRectF(mid.x() - w / 2, mid.y() - 12, w, 24)
            if not any(cand.intersects(r) for r in rects):
                box = cand
                break
        if box is None:
            mid = path.pointAtPercent(0.5)
            box = QRectF(mid.x() - w / 2, mid.y() - 12, w, 24)
        qp.setPen(QPen(QColor(217, 119, 87, 150), 1))
        qp.setBrush(QColor(28, 25, 23, 240))
        qp.drawRoundedRect(box, 12, 12)
        qp.setPen(SUB)
        qp.drawText(box, Qt.AlignCenter, e.label)
        qp.restore()

    def _arrow(self, qp, tip: QPointF, ang: float):
        s = 11
        l = QPointF(tip.x() - s * math.cos(ang) + s * 0.55 * math.sin(ang), tip.y() - s * math.sin(ang) - s * 0.55 * math.cos(ang))
        r = QPointF(tip.x() - s * math.cos(ang) - s * 0.55 * math.sin(ang), tip.y() - s * math.sin(ang) + s * 0.55 * math.cos(ang))
        qp.setPen(Qt.NoPen)
        qp.setBrush(ACCENT2)
        qp.drawPolygon(QPolygonF([tip, l, r]))

    def _draw_chrome(self, qp):
        W, H = self.width(), self.height()
        if self.caption:
            qp.setFont(F_CAPTION)
            fm = QFontMetricsF(F_CAPTION)
            br = fm.boundingRect(QRectF(0, 0, min(1100, W - 160), 400), Qt.TextWordWrap, self.caption)
            box = QRectF((W - br.width()) / 2 - 22, H - 70 - br.height(), br.width() + 44, br.height() + 22)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(0, 0, 0, 150))
            qp.drawRoundedRect(box, 12, 12)
            qp.setPen(TEXT)
            qp.drawText(box.adjusted(22, 11, -22, -11), self.caption, _opt(self.caption))
        qp.setFont(F_BTN)
        fm = QFontMetricsF(F_BTN)
        x = W - 24
        for attr, label in (("btn_close", "✕  Close"), ("btn_replay", "↻  Replay")):
            w = fm.horizontalAdvance(label) + 28
            r = QRectF(x - w, 22, w, 34)
            setattr(self, attr, r)
            qp.setPen(QPen(QColor(255, 255, 255, 60), 1))
            qp.setBrush(QColor(40, 36, 33, 220))
            qp.drawRoundedRect(r, 17, 17)
            qp.setPen(TEXT)
            qp.drawText(r, Qt.AlignCenter, label)
            x -= w + 10
        if self.hint:
            qp.setPen(QColor(255, 255, 255, 110))
            qp.drawText(QRectF(0, H - 34, W - 24, 24), Qt.AlignRight | Qt.AlignVCenter, self.hint)
