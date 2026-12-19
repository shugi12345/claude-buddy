"""Explainer "sketch tab": a small floating whiteboard window where the diagram is sketched by hand,
piece by piece, in sync with speech.

- Opens in the middle of the screen you're on, big enough to read, sized to the diagram; drag it by the top bar,
  resize from the bottom-right corner, double-click the top bar (or ⤢) to make it big.
- Never takes keyboard focus, so you can keep working while it explains.
- Excluded from screenshots (Buddy never sees its own drawings).
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen, QTextOption)
from PySide6.QtWidgets import QWidget

from . import layout as L
from . import sketch as S
from . import winutil, zorder
from .binding import WindowBinding

# ------------------------------------------------------------------ look
PAPER = QColor(252, 249, 243)
PAPER2 = QColor(246, 241, 232)
INK = QColor(40, 38, 35)
INK_SOFT = QColor(98, 91, 84)
ACCENT = QColor(232, 89, 12)            # marker used for the "this one" circle
FILLS = {"primary": QColor(255, 216, 186), "info": QColor(203, 226, 255), "good": QColor(205, 240, 210),
         "warn": QColor(255, 208, 204), "muted": QColor(234, 230, 223), "": QColor(255, 233, 189)}
NOTE = QColor(255, 241, 150)
CHROME = QColor(36, 33, 30)

HAND = ["Ink Free", "Segoe Print", "Comic Neue", "Comic Sans MS", "Comic Relief"]


def _font(size: float, bold=False, hand=True) -> QFont:
    f = QFont()
    f.setFamilies(HAND if hand else ["Segoe UI"])
    f.setPixelSize(int(size))
    if bold:
        f.setWeight(QFont.Bold)
    return f


F_LABEL = _font(25, bold=True)
F_SUB = _font(18)
F_ICON = QFont()
F_ICON.setFamilies(["Segoe UI Emoji", "Noto Color Emoji", "Apple Color Emoji"])
F_ICON.setPixelSize(24)
F_GROUP = _font(20, bold=True)
F_EDGE = _font(17)
F_NOTE = _font(18)
F_TITLE = _font(25, bold=True)
F_CAPTION = _font(17, hand=False)
F_BTN = _font(17, hand=False)

SHADOW = 18          # transparent margin around the card for the shadow
HEADER = 54
PAD = 30
RADIUS = 18


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def ease_pen(t: float) -> float:
    """A pen speeds up then slows into the end of a stroke."""
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def ease_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c = 1.4
    return 1 + (c + 1) * (t - 1) ** 3 + c * (t - 1) ** 2


def limits(g) -> tuple[float, float]:
    """The biggest the tab gets by itself on a screen (available geometry)."""
    return min(g.width() * 0.62, 1500), g.height() * 0.80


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


WRAP_W = 240.0


def measure(node: dict) -> tuple[float, float]:
    """Real text measurement for the layout engine (canvas units)."""
    label, sub = str(node.get("label", "")), str(node.get("sub", "") or "")
    fl, fs = QFontMetricsF(F_LABEL), QFontMetricsF(F_SUB)
    lr = fl.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, label)
    sr = fs.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, sub) if sub else QRectF()
    icon = 36 if node.get("icon") else 0
    w = max(lr.width() + icon, sr.width()) + 52
    h = lr.height() + (sr.height() + 4 if sub else 0) + 36
    return max(150.0, w), max(72.0, h)


def _mirror(lay: L.Layout):
    """Right-to-left reading order for Hebrew diagrams."""
    W = lay.width
    for d in (lay.nodes, lay.groups):
        for k, r in d.items():
            d[k] = L.Rect(W - r.x - r.w, r.y, r.w, r.h)
    for e in lay.edges:
        e.p1 = (W - e.p1[0], e.p1[1])
        e.p2 = (W - e.p2[0], e.p2[1])
        if e.via:
            e.via = (W - e.via[0], e.via[1])


def _qr(r: L.Rect) -> QRectF:
    return QRectF(r.x, r.y, r.w, r.h)


def edge_path(e: L.EdgeGeom) -> QPainterPath:
    a, b = QPointF(*e.p1), QPointF(*e.p2)
    path = QPainterPath(a)
    if e.via and e.loop:
        v = QPointF(*e.via)
        if e.vertical:
            path.cubicTo(QPointF(v.x(), a.y()), QPointF(v.x(), b.y()), b)
        else:
            path.cubicTo(QPointF(a.x(), v.y()), QPointF(b.x(), v.y()), b)
    elif e.via:
        v = QPointF(*e.via)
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


class Sketch:
    """Pre-computed hand-drawn strokes for one laid-out scene."""

    def __init__(self, lay: L.Layout):
        self.lay = lay
        self.shapes: dict[str, dict] = {}
        for gid, r in lay.groups.items():
            self.shapes[gid] = {"strokes": S.rect(_qr(r), gid, rough=1.2, double=False)}
        for nid, r in lay.nodes.items():
            self.shapes[nid] = {"strokes": S.rect(_qr(r), nid), "fill": S.fill_poly(_qr(r), nid)}
        self.label_boxes: dict[str, QRectF] = {}
        node_rects = [_qr(r).adjusted(-6, -6, 6, 6) for r in lay.nodes.values()]
        for e in lay.edges:
            path = edge_path(e)
            body = S.curve(path, e.id, rough=1.1, double=e.style != "dashed")
            tip = path.pointAtPercent(1)
            ang = math.radians(-path.angleAtPercent(0.995))
            heads = S.arrowhead(tip, ang, e.id)
            if e.both:
                heads += S.arrowhead(path.pointAtPercent(0), math.radians(-path.angleAtPercent(0.005)) + math.pi,
                                     e.id + "b")
            self.shapes[e.id] = {"strokes": body, "heads": heads}
            if e.label:
                fm = QFontMetricsF(F_EDGE)
                w, h = fm.horizontalAdvance(e.label) + 14, fm.height() + 4
                box = None
                for t in (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.2, 0.8):
                    m = path.pointAtPercent(t)
                    cand = QRectF(m.x() - w / 2, m.y() - h / 2, w, h)
                    if not any(cand.intersects(r) for r in node_rects) and \
                            not any(cand.intersects(b) for b in self.label_boxes.values()):
                        box = cand
                        break
                if box is None:
                    m = path.pointAtPercent(0.5)
                    box = QRectF(m.x() - w / 2, m.y() - h / 2, w, h)
                self.label_boxes[e.id] = box
        self.full_ids = {id(v) for sh in self.shapes.values() for k, v in sh.items() if k in ("strokes", "heads")}


class ExplainCanvas(QWidget):
    closed = Signal()
    replay = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.lay: L.Layout | None = None
        self.sk: Sketch | None = None
        self.old: tuple | None = None          # (sketch, visible, t, scale, off) fading out
        self.visible: dict[str, float] = {}    # id -> time it appeared
        self.focus_id = ""
        self.focus_t = 0.0
        self.notes: list[tuple[str, str, float]] = []
        self.caption = ""
        self.hint = ""
        self.title = ""
        self.scale = 1.0
        self.off = QPointF(0, 0)
        self.scene_t = 0.0
        self.big = False
        self.user_geom: QRect | None = None    # where the user dragged/resized it to
        self.screen_ = None
        self.btns: dict[str, QRectF] = {}
        self.hover = ""
        self._drag = None
        self._resize = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        self._native = False
        self._paths: dict[int, tuple] = {}      # finished strokes -> cached QPainterPath
        self._anim = QPropertyAnimation(self, b"geometry", self)
        self._anim.setDuration(320)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._last_change = time.monotonic()
        zorder.register(zorder.SKETCH, lambda: self)
        self.is_open = False
        # The tab belongs to the program you asked about: hidden while another program is in front.
        self.binding = WindowBinding()
        self._bvis = 1.0
        self._bwant = 1.0
        self._bcheck = 0.0
        self._btick = time.monotonic()

    def _tick(self):
        """Repaint only while something is moving (smooth, and idle when the picture is finished)."""
        now = time.monotonic()
        if not self._follow_program(now):
            return
        latest = max([self._last_change, self.scene_t, self.focus_t] + list(self.visible.values())
                     + [t for _n, _t, t in self.notes]) if self.lay else self._last_change
        if now - latest < 1.6 or self.old or self._anim.state() == QPropertyAnimation.Running:
            self.update()

    # ------------------------------------------------------------ open/close
    def open_on(self, screen):
        self.screen_ = screen
        self.lay, self.sk, self.old = None, None, None
        self.visible, self.notes, self.focus_id, self.caption, self.title = {}, [], "", "", ""
        self.big = False
        self._paths = {}
        self._anim.stop()
        self.is_open = True
        self.binding.bind()
        self._bvis = self._bwant = 1.0
        self._place(QRectF(0, 0, 760, 520), animate=False)
        self.setWindowOpacity(0.0)
        self.show()
        self._fade_in()
        zorder.request()
        if not self._native:
            winutil.exclude_from_capture(int(self.winId()))
            self._native = True
        self.timer.start()

    def _follow_program(self, now: float) -> bool:
        """Hide while another program is in front, come back with it, close if it closes."""
        dt = min(0.1, now - self._btick)
        self._btick = now
        if now - self._bcheck >= 0.1:
            self._bcheck = now
            ok = self.binding.check()
            if ok is None:
                self.close_canvas()
                return False
            self._bwant = 1.0 if ok else 0.0
        if self._bvis != self._bwant:
            step = dt / 0.15
            self._bvis = min(1.0, self._bvis + step) if self._bwant > self._bvis else max(0.0, self._bvis - step)
            if self._bvis <= 0 and self.isVisible():
                self.hide()
            elif self._bvis > 0 and not self.isVisible():
                self.show()
                zorder.request()
            self.setWindowOpacity(self._bvis)
        return self.isVisible()

    def _fade_in(self):
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(220)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._fade.start()

    def close_canvas(self):
        if self.is_open:
            self.is_open = False
            self.binding.clear()
            self._anim.stop()
            self.hide()
            self.setWindowOpacity(1.0)
            self.timer.stop()
            self.closed.emit()

    def _card(self) -> QRectF:
        return QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)

    def _caption_h(self) -> float:
        if not self.caption:
            return 0.0
        fm = QFontMetricsF(F_CAPTION)
        w = self._card().width() - 2 * PAD
        return fm.boundingRect(QRectF(0, 0, w, 400), Qt.TextWordWrap, self.caption).height() + 18

    def _place(self, content: QRectF | None = None, animate: bool = True):
        """Size the tab to the diagram (unless the user sized it) and keep it on screen. Size changes
        glide instead of jumping."""
        scr = self.screen_ or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        if self.big:
            w, h = int(g.width() * 0.9), int(g.height() * 0.9)
            geo = QRect(g.x() + (g.width() - w) // 2, g.y() + (g.height() - h) // 2, w, h)
        elif self.user_geom is not None:
            geo = QRect(self.user_geom)
        else:
            cw = content.width() if content else 760
            ch = content.height() if content else 520
            mw, mh = limits(g)
            w = int(min(mw, max(720, cw + 2 * PAD + 2 * SHADOW)))
            h = int(min(mh, max(520, ch + 2 * PAD + HEADER + 90 + 2 * SHADOW)))
            geo = QRect(g.x() + (g.width() - w) // 2, g.y() + (g.height() - h) // 2, w, h)   # centred
        geo.moveLeft(max(g.left() - SHADOW, min(geo.left(), g.right() - geo.width() + SHADOW)))
        geo.moveTop(max(g.top() - SHADOW, min(geo.top(), g.bottom() - geo.height() + SHADOW)))
        if animate and self.isVisible() and self._drag is None and self._resize is None and geo != self.geometry():
            self._anim.stop()
            self._anim.setStartValue(self.geometry())
            self._anim.setEndValue(geo)
            self._anim.start()
        else:
            self._anim.stop()
            self.setGeometry(geo)
        self._fit()

    def toggle_big(self):
        self.big = not self.big
        self._place(QRectF(0, 0, self.lay.width, self.lay.height) if self.lay else None)

    # ------------------------------------------------------------ content
    def set_scene(self, scene: dict):
        if self.sk is not None:
            self.old = (self.sk, dict(self.visible), time.monotonic(), self.scale, QPointF(self.off))
        self.lay = self._best_layout(scene)
        texts = [str(v.get("label", "")) for v in self.lay.info.values() if isinstance(v, dict)]
        self.title = str(scene.get("title", "") or "")
        if _rtl(" ".join(texts) + " " + self.title):
            _mirror(self.lay)
        self.sk = Sketch(self.lay)
        self._paths = {}
        self.visible, self.notes, self.focus_id = {}, [], ""
        self.scene_t = time.monotonic()
        self._place(QRectF(0, 0, self.lay.width, self.lay.height))

    def _best_layout(self, scene: dict) -> L.Layout:
        """Top-down and left-right versions of a layered diagram: keep whichever reads bigger in the tab."""
        lay = L.layout(scene, measure)
        kind = str(scene.get("layout", "layers")).lower()
        if kind not in ("layers", "flow") or not scene.get("edges"):
            return lay
        alt = L.layout(dict(scene, layout="flow" if kind == "layers" else "layers"), measure)
        scr = self.screen_ or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        mw, mh = limits(g)
        mw, mh = mw - 2 * PAD - 2 * SHADOW, mh - 2 * PAD - HEADER - 90 - 2 * SHADOW

        def score(x):       # how big it can be drawn; wide shapes suit a small tab better
            return min(mw / max(1, x.width), mh / max(1, x.height)) * (1.25 if x.width >= x.height else 1.0)
        return alt if score(alt) > score(lay) * 1.05 else lay

    def show_ids(self, ids: list[str]):
        if not self.lay:
            return
        now = time.monotonic()
        for k, i in enumerate(ids):
            if i in self.lay.groups or i in self.lay.nodes or any(e.id == i for e in self.lay.edges):
                if i in self.lay.nodes:
                    g = self.lay.info[i].get("in")
                    if g:
                        self.visible.setdefault(g, now)
                self.visible.setdefault(i, now + k * 0.18)

    def show_all(self):
        if not self.lay:
            return
        ids = list(self.lay.groups) + list(self.lay.nodes) + [e.id for e in self.lay.edges]
        self.show_ids([i for i in ids if i not in self.visible])

    def focus(self, nid: str):
        if self.lay and (nid in self.lay.nodes or nid in self.lay.groups):
            self.show_ids([nid])
            if nid != self.focus_id:
                self.focus_id, self.focus_t = nid, time.monotonic()

    def unfocus(self):
        self.focus_id = ""

    def note(self, near: str, text: str):
        if self.lay and near in self.lay.nodes:
            self.notes.append((near, text, time.monotonic()))

    def set_caption(self, text: str):
        new = text.strip()
        if new != self.caption:
            self.caption = new
            self.caption_t = time.monotonic()
            self._last_change = self.caption_t
            self._fit()

    def node_center(self, nid: str) -> QPointF | None:
        """Global logical point near the node's lower-right, for the buddy cursor to point at."""
        if not self.lay:
            return None
        r = self.lay.nodes.get(nid) or self.lay.groups.get(nid)
        if not r:
            return None
        p = self._map(QPointF(r.x + r.w * 0.82, r.y + r.h * 0.72))
        return QPointF(self.geometry().topLeft()) + p

    # ------------------------------------------------------------ geometry
    def _body(self) -> QRectF:
        c = self._card()
        return QRectF(c.left() + PAD, c.top() + HEADER + PAD * 0.6, c.width() - 2 * PAD,
                      c.height() - HEADER - PAD * 1.4 - self._caption_h())

    def _fit(self):
        if not self.lay or self.lay.width <= 0:
            return
        b = self._body()
        self.scale = max(0.3, min(1.6, b.width() / self.lay.width, b.height() / self.lay.height))
        dw, dh = self.lay.width * self.scale, self.lay.height * self.scale
        self.off = QPointF(b.left() + (b.width() - dw) / 2, b.top() + (b.height() - dh) / 2)

    def _map(self, p: QPointF, scale=None, off=None) -> QPointF:
        s = self.scale if scale is None else scale
        o = self.off if off is None else off
        return QPointF(o.x() + p.x() * s, o.y() + p.y() * s)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._fit()
        self._last_change = time.monotonic()

    # ------------------------------------------------------------ input
    def _corner(self, p: QPointF) -> bool:
        c = self._card()
        return c.right() - 22 <= p.x() <= c.right() + 4 and c.bottom() - 22 <= p.y() <= c.bottom() + 4

    def mousePressEvent(self, e):  # noqa: N802
        p = e.position()
        for name, r in self.btns.items():
            if r.contains(p):
                if name == "close":
                    self.close_canvas()
                elif name == "replay":
                    self.replay.emit()
                elif name == "big":
                    self.toggle_big()
                return
        self._anim.stop()
        if self._corner(p):
            self._resize = (e.globalPosition(), self.geometry())
        elif p.y() < SHADOW + HEADER:
            self._drag = e.globalPosition() - QPointF(self.geometry().topLeft())

    def mouseMoveEvent(self, e):  # noqa: N802
        p = e.position()
        if self._drag is not None:
            self.move((e.globalPosition() - self._drag).toPoint())
            return
        if self._resize is not None:
            start, geo = self._resize
            d = e.globalPosition() - start
            self.resize(max(480, int(geo.width() + d.x())), max(360, int(geo.height() + d.y())))
            return
        hov = next((n for n, r in self.btns.items() if r.contains(p)), "")
        if self._corner(p):
            self.setCursor(Qt.SizeFDiagCursor)
        elif hov:
            self.setCursor(Qt.PointingHandCursor)
        elif p.y() < SHADOW + HEADER:
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        if hov != self.hover:
            self.hover = hov
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._drag is not None or self._resize is not None:
            if not self.big:
                self.user_geom = self.geometry()
        self._drag = self._resize = None

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.position().y() < SHADOW + HEADER:
            self.toggle_big()

    # ------------------------------------------------------------ painting
    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setRenderHint(QPainter.TextAntialiasing)
        now = time.monotonic()
        card = self._card()
        # shadow + paper
        qp.setPen(Qt.NoPen)
        for i in range(SHADOW, 0, -2):
            qp.setBrush(QColor(0, 0, 0, int(30 * (1 - i / SHADOW) ** 2)))
            qp.drawRoundedRect(card.adjusted(-i, -i + 5, i, i + 5), RADIUS + i, RADIUS + i)
        grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        grad.setColorAt(0, PAPER)
        grad.setColorAt(1, PAPER2)
        qp.setBrush(grad)
        qp.setPen(QPen(QColor(0, 0, 0, 34), 1))
        qp.drawRoundedRect(card, RADIUS, RADIUS)
        self._draw_dots(qp, card)
        qp.save()
        clip = QPainterPath()
        clip.addRoundedRect(card, RADIUS, RADIUS)
        qp.setClipPath(clip)
        if self.old:
            sk, vis, t0, sc, off = self.old
            a = 1 - ease_out((now - t0) / 0.4)
            if a <= 0.001:
                self.old = None
            else:
                qp.save()
                qp.setOpacity(a)
                self._draw_sketch(qp, sk, {k: -10 for k in vis}, now, sc, off, "")
                qp.restore()
        if self.sk:
            qp.save()
            qp.setOpacity(ease_out((now - self.scene_t) / 0.4) if self.old else 1.0)
            self._draw_sketch(qp, self.sk, self.visible, now, self.scale, self.off, self.focus_id)
            qp.restore()
            self._draw_notes(qp, now)
        qp.restore()
        self._draw_chrome(qp, card)
        qp.end()

    def _draw_dots(self, qp, card):
        qp.setPen(QPen(QColor(0, 0, 0, 16), 1.8, Qt.SolidLine, Qt.RoundCap))
        step = 26
        y = card.top() + HEADER + 12
        while y < card.bottom() - 6:
            x = card.left() + 12
            while x < card.right() - 6:
                qp.drawPoint(QPointF(x, y))
                x += step
            y += step

    def _ink(self, qp, strokes, pen: QPen):
        qp.setPen(pen)
        qp.setBrush(Qt.NoBrush)
        c = self._paths.get(id(strokes))
        if c is not None and c[0] is strokes:
            qp.drawPath(c[1])
            return
        path = S.to_path(strokes)
        if self.sk is not None and id(strokes) in self.sk.full_ids:
            self._paths[id(strokes)] = (strokes, path)     # finished shapes are drawn from this cache
        qp.drawPath(path)

    def _draw_sketch(self, qp, sk: Sketch, vis: dict, now, scale, off, focus):
        lay = sk.lay

        def prog(i, dur):
            t = vis.get(i)
            if t is None or now < t:
                return 0.0
            return ease_pen((now - t) / dur)

        qp.save()
        qp.translate(off)
        qp.scale(scale, scale)
        dim = bool(focus)
        # groups: dashed pencil frame + label
        for gid, r in lay.groups.items():
            p = prog(gid, 0.5)
            if p <= 0:
                continue
            qp.save()
            qp.setOpacity(qp.opacity() * (1.0 if not dim or focus == gid else 0.6))
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(120, 110, 100, int(14 * p)))
            qp.drawRoundedRect(_qr(r), 10, 10)
            self._ink(qp, S.partial(sk.shapes[gid]["strokes"], p),
                      QPen(INK_SOFT, 1.7, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin))
            lab = str(lay.info[gid].get("label", gid))
            qp.setFont(F_GROUP)
            qp.setPen(INK_SOFT)
            qp.setOpacity(qp.opacity() * min(1.0, p * 1.6))
            qp.drawText(_qr(r).adjusted(14, 6, -14, 0), lab, _opt(lab, center=False))
            qp.restore()
        # edges: drawn once both ends are visible
        later = []
        for e in lay.edges:
            ta = vis.get(e.id)
            ts, td = vis.get(e.src), vis.get(e.dst)
            if ta is None and ts is not None and td is not None:
                ta = max(ts, td) + 0.35
            if ta is None or now < ta:
                continue
            p = ease_pen((now - ta) / 0.6)
            faded = dim and focus not in (e.src, e.dst)
            qp.save()
            qp.setOpacity(qp.opacity() * (0.4 if faded else 1.0))
            sh = sk.shapes[e.id]
            style = Qt.DashLine if e.style == "dashed" else Qt.SolidLine
            self._ink(qp, S.partial(sh["strokes"], min(1.0, p / 0.85)),
                      QPen(INK, 1.8, style, Qt.RoundCap, Qt.RoundJoin))
            if p > 0.85:
                self._ink(qp, S.partial(sh["heads"], (p - 0.85) / 0.15),
                          QPen(INK, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            qp.restore()
            if p >= 1 and e.label:
                later.append((e, faded))
        # nodes: fill, pencil outline, then text
        for nid, r in lay.nodes.items():
            p = prog(nid, 0.6)
            if p <= 0:
                continue
            info = lay.info[nid]
            faded = dim and focus != nid
            qp.save()
            qp.setOpacity(qp.opacity() * (0.45 if faded else 1.0))
            t0 = vis.get(nid, now)
            pop = 0.94 + 0.06 * ease_back((now - t0) / 0.5)       # a little settle as it lands
            if pop != 1.0:
                c = QPointF(r.x + r.w / 2, r.y + r.h / 2)
                qp.translate(c)
                qp.scale(pop, pop)
                qp.translate(-c)
            sh = sk.shapes[nid]
            fill = QColor(FILLS.get(str(info.get("style", "")).lower(), FILLS[""]))
            a = min(1.0, p * 1.5)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(60, 45, 30, int(26 * a)))
            qp.drawPolygon(sh["fill"].translated(4, 5))           # soft shadow under the card
            fill.setAlpha(int(240 * a))
            qp.setBrush(fill)
            qp.drawPolygon(sh["fill"])
            self._ink(qp, S.partial(sh["strokes"], p), QPen(INK, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if p > 0.35:
                qp.setOpacity(qp.opacity() * min(1.0, (p - 0.35) / 0.4))
                self._node_text(qp, info, r)
            qp.restore()
        # edge labels on a scrap of paper
        for e, faded in later:
            box = sk.label_boxes.get(e.id)
            if not box:
                continue
            qp.save()
            qp.setOpacity(qp.opacity() * (0.45 if faded else 1.0))
            qp.setPen(QPen(QColor(0, 0, 0, 28), 1))
            qp.setBrush(QColor(PAPER.red(), PAPER.green(), PAPER.blue(), 240))
            qp.drawRoundedRect(box, 8, 8)
            qp.setFont(F_EDGE)
            qp.setPen(INK_SOFT)
            qp.drawText(box, Qt.AlignCenter, e.label)
            qp.restore()
        # the "this one" marker circle
        if focus:
            r = lay.nodes.get(focus) or lay.groups.get(focus)
            if r is not None:
                p = ease_pen((now - self.focus_t) / 0.5)
                pad = 12 if focus in lay.nodes else 8
                loop = S.ellipse(_qr(r).adjusted(-pad, -pad * 0.9, pad, pad * 0.9), focus + "o")
                pen = QPen(ACCENT, 3.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                self._ink(qp, S.partial(loop, p), pen)
        qp.restore()

    def _node_text(self, qp, info, r: L.Rect):
        inner = QRectF(r.x, r.y, r.w, r.h).adjusted(24, 16, -24, -16)
        label, sub, icon = str(info.get("label", "")), str(info.get("sub", "") or ""), str(info.get("icon", "") or "")
        fl, fs = QFontMetricsF(F_LABEL), QFontMetricsF(F_SUB)
        lr = fl.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, label)
        sh = fs.boundingRect(QRectF(0, 0, WRAP_W, 1000), Qt.TextWordWrap, sub).height() + 2 if sub else 0
        y = inner.top() + (inner.height() - lr.height() - sh) / 2
        x = inner.left() + (inner.width() - lr.width() - (36 if icon else 0)) / 2
        if icon:
            qp.setFont(F_ICON)
            qp.setPen(INK)
            qp.drawText(QRectF(x, y, 34, lr.height()), Qt.AlignCenter, icon)
            x += 36
        qp.setFont(F_LABEL)
        qp.setPen(INK)
        qp.drawText(QRectF(x, y, lr.width() + 2, lr.height()), label, _opt(label))
        if sub:
            qp.setFont(F_SUB)
            qp.setPen(INK_SOFT)
            qp.drawText(QRectF(inner.left() - 6, y + lr.height() + 2, inner.width() + 12, sh + 4), sub, _opt(sub))

    def _draw_notes(self, qp, now):
        if not self.lay:
            return
        body = self._body()
        placed: list[QRectF] = []
        for k, (near, text, t0) in enumerate(self.notes):
            r = self.lay.nodes.get(near)
            if not r:
                continue
            a = min(1.0, (now - t0) / 0.3)
            qp.save()
            qp.setOpacity(a)
            qp.setFont(F_NOTE)
            fm = QFontMetricsF(F_NOTE)
            br = fm.boundingRect(QRectF(0, 0, 210, 400), Qt.TextWordWrap, text)
            w, h = br.width() + 22, br.height() + 16
            box = self._note_box(k, r, w, h, body, placed)
            placed.append(box)
            c = box.center()
            qp.translate(c)
            qp.rotate(-2.5 if k % 2 == 0 else 2)
            qp.translate(-c)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(0, 0, 0, 30))
            qp.drawRect(box.translated(2, 3))
            qp.setBrush(NOTE)
            qp.drawRect(box)
            qp.setPen(INK)
            qp.drawText(box.adjusted(11, 8, -11, -8), text, _opt(text, center=False))
            qp.restore()

    def _obstacles(self) -> list[QRectF]:
        """Everything a note shouldn't cover, in widget coordinates (boxes, groups' titles, arrows, labels)."""
        key = (id(self.sk), round(self.scale, 3), round(self.off.x()), round(self.off.y()))
        if getattr(self, "_obs_key", None) == key:
            return self._obs
        obs = []
        lay, sk = self.lay, self.sk
        for r in lay.nodes.values():
            a, b = self._map(QPointF(r.x, r.y)), self._map(QPointF(r.x + r.w, r.y + r.h))
            obs.append(QRectF(a, b).adjusted(-8, -8, 8, 8))
        for r in lay.groups.values():                       # the group's title line
            a = self._map(QPointF(r.x, r.y))
            obs.append(QRectF(a.x(), a.y(), r.w * self.scale, 30 * self.scale))
        if sk:
            for e in lay.edges:
                pts = sk.shapes[e.id]["strokes"][0]
                for p in pts[::2]:
                    q = self._map(p)
                    obs.append(QRectF(q.x() - 6, q.y() - 6, 12, 12))
            for box in sk.label_boxes.values():
                a, b = self._map(box.topLeft()), self._map(box.bottomRight())
                obs.append(QRectF(a, b))
        self._obs_key, self._obs = key, obs
        return obs

    def _note_box(self, k: int, r, w: float, h: float, body: QRectF, placed: list[QRectF]) -> QRectF:
        """Try spots around the box and keep the one that covers the least (boxes, arrows, other notes)."""
        cache = getattr(self, "_note_cache", {})
        ck = (k, id(self.sk), round(self.scale, 3), round(self.off.x()), round(self.off.y()), round(w), round(h))
        if ck in cache:
            return cache[ck]
        tl, br_ = self._map(QPointF(r.x, r.y)), self._map(QPointF(r.x + r.w, r.y + r.h))
        cx = (tl.x() + br_.x()) / 2
        g = 12
        cands = [QRectF(br_.x() + g, tl.y() - 10, w, h),            # right
                 QRectF(tl.x() - g - w, tl.y() - 10, w, h),         # left
                 QRectF(cx - w / 2, tl.y() - g - h, w, h),          # above
                 QRectF(cx - w / 2, br_.y() + g, w, h),             # below
                 QRectF(br_.x() + g, br_.y() - h + 10, w, h),       # right, lower
                 QRectF(tl.x() - g - w, br_.y() - h + 10, w, h),    # left, lower
                 QRectF(br_.x() - w * 0.3, tl.y() - g - h, w, h),   # above right
                 QRectF(tl.x() - w * 0.7, br_.y() + g, w, h)]       # below left
        area = body.adjusted(-PAD * 0.5, -4, PAD * 0.5, 4)
        obs = self._obstacles() + placed

        def cost(c: QRectF) -> float:
            out = c.width() * c.height() - c.intersected(area).width() * c.intersected(area).height()
            hit = sum(c.intersected(o).width() * c.intersected(o).height() for o in obs if c.intersects(o))
            return out * 4 + hit
        best = min(enumerate(cands), key=lambda ic: (cost(ic[1]), ic[0]))[1]
        if cost(best) > 0:                                        # nothing clean: keep it on the paper at least
            best.moveLeft(max(area.left(), min(best.left(), area.right() - w)))
            best.moveTop(max(area.top(), min(best.top(), area.bottom() - h)))
        cache[ck] = best
        self._note_cache = cache
        return best

    def _draw_chrome(self, qp, card: QRectF):
        # top bar: title + buttons
        btn = 38
        x = card.right() - 12
        self.btns = {}
        for name, glyph in (("close", "✕"), ("big", "⤢" if not self.big else "⤡"), ("replay", "↻")):
            r = QRectF(x - btn, card.top() + (HEADER - btn) / 2 + 2, btn, btn)
            self.btns[name] = r
            if self.hover == name:
                qp.setPen(Qt.NoPen)
                qp.setBrush(QColor(232, 89, 12, 40) if name == "close" else QColor(0, 0, 0, 20))
                qp.drawEllipse(r)
            qp.setFont(F_BTN)
            qp.setPen(INK_SOFT)
            qp.drawText(r, Qt.AlignCenter, glyph)
            x -= btn + 4
        # a small marker dot before the title
        qp.setPen(Qt.NoPen)
        qp.setBrush(ACCENT)
        qp.drawEllipse(QPointF(card.left() + 26, card.top() + HEADER / 2 + 2), 6, 6)
        title = self.title or "Explaining…"
        qp.setFont(F_TITLE)
        qp.setPen(INK)
        tr = QRectF(card.left() + 42, card.top() + 4, x - card.left() - 50, HEADER - 4)
        fm = QFontMetricsF(F_TITLE)
        qp.drawText(tr, Qt.AlignVCenter | (Qt.AlignRight if _rtl(title) else Qt.AlignLeft),
                    fm.elidedText(title, Qt.ElideRight, tr.width()))
        # pencil underline below the header
        qp.save()
        key = (round(card.width()), round(card.height()))
        if getattr(self, "_under_key", None) != key:
            self._under_key = key
            self._under = S.to_path(S.line(QPointF(card.left() + 18, card.top() + HEADER),
                                           QPointF(card.right() - 18, card.top() + HEADER),
                                           "header", rough=0.8, double=False))
        qp.setPen(QPen(QColor(0, 0, 0, 40), 1.4, Qt.SolidLine, Qt.RoundCap))
        qp.setBrush(Qt.NoBrush)
        qp.drawPath(self._under)
        qp.restore()
        # caption (what Buddy is saying)
        if self.caption:
            ch = self._caption_h()
            box = QRectF(card.left() + 14, card.bottom() - ch - 10, card.width() - 28, ch)
            a = ease_out((time.monotonic() - getattr(self, "caption_t", 0)) / 0.25)
            qp.save()
            qp.setOpacity(0.35 + 0.65 * a)
            qp.setPen(Qt.NoPen)
            qp.setBrush(CHROME)
            qp.drawRoundedRect(box, 12, 12)
            qp.setBrush(ACCENT)
            qp.drawRoundedRect(QRectF(box.left() + 8, box.top() + 9, 4, box.height() - 18), 2, 2)
            qp.setFont(F_CAPTION)
            qp.setPen(QColor(248, 243, 238))
            qp.drawText(box.adjusted(PAD - 6, 9 + (1 - a) * 4, -(PAD - 10), -9), self.caption, _opt(self.caption))
            qp.restore()
        # resize grip
        qp.setPen(QPen(QColor(0, 0, 0, 60), 1.4, Qt.SolidLine, Qt.RoundCap))
        for d in (6, 11):
            qp.drawLine(QPointF(card.right() - d, card.bottom() - 4), QPointF(card.right() - 4, card.bottom() - d))
