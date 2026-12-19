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
from PySide6.QtGui import (QColor, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen)
from PySide6.QtWidgets import QWidget

from . import layout as L
from . import rich
from . import sketch as S
from . import fade, winutil, zorder
from .binding import WindowBinding

from .sketchstyle import (  # noqa: F401  (re-exported)
    PAPER, PAPER2, INK, INK_SOFT, ACCENT, FILLS, NOTE, CHROME, F_LABEL, F_SUB, F_ICON, F_GROUP, F_EDGE, F_NOTE, F_TITLE, F_CAPTION, F_BTN, _rtl, _opt)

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


WRAP_W = 240.0


def measure(node: dict) -> tuple[float, float]:
    """Real text measurement for the layout engine (canvas units): tables, lists, charts and shapes too."""
    return rich.measure(node, _box_measure)


def _box_measure(node: dict) -> tuple[float, float]:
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
    if e.via and getattr(e, "arc", False):
        v = QPointF(*e.via)
        path.quadTo(QPointF(2 * v.x() - (a.x() + b.x()) / 2, 2 * v.y() - (a.y() + b.y()) / 2), b)
    elif e.via and e.loop:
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
            self.shapes[nid] = rich.build(lay.info[nid], _qr(r), nid)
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
        ids = set()
        for sh in self.shapes.values():
            for k in ("strokes", "heads"):
                if k in sh:
                    ids.add(id(sh[k]))
            for part in sh.get("parts", []):
                ids.add(id(part["strokes"]))
                if "hatch" in part:
                    ids.add(id(part["hatch"]))
        self.full_ids = ids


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
        self.focus_part = 0                     # table row / list item / bar being talked about (1-based)
        self.focus_t = 0.0
        # camera: zoomed in enough that the writing stays readable, following what's being explained
        self.manual = False                     # the user zoomed/panned: stop following until "Follow along"
        self._cam_s: float | None = None
        self._cam_c = QPointF(0, 0)
        self._tgt_s = 1.0
        self._tgt_c = QPointF(0, 0)
        self._cam_moving = False
        self._pan = None
        self._mini = None                       # (rect on screen, extent, scale) of the overview map
        self._follow_r = QRectF()
        self._note_cache: dict = {}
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
        if not self.is_open or not self._follow_program(now):
            return
        dt = min(0.1, now - getattr(self, "_cam_tick", now)) or 0.016
        self._cam_tick = now
        moving = self._step_cam(dt)
        latest = max([self._last_change, self.scene_t, self.focus_t] + list(self.visible.values())
                     + [t for _n, _t, t in self.notes]) if self.lay else self._last_change
        if moving or now - latest < 1.6 or self.old or self._anim.state() == QPropertyAnimation.Running:
            self.update()

    # ------------------------------------------------------------ open/close
    def open_on(self, screen):
        self.screen_ = screen
        self.lay, self.sk, self.old = None, None, None
        self.visible, self.notes, self.focus_id, self.caption, self.title = {}, [], "", "", ""
        self.big = False
        self._paths = {}
        self._anim.stop()
        fade.cancel(self)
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

    def close_canvas(self, animate: bool = True):
        if self.is_open:
            self.is_open = False
            self.binding.clear()
            self._anim.stop()

            def gone():
                if not self.is_open:
                    self.timer.stop()
            if animate:
                fade.fade_out(self, 220, then=gone)
            else:
                self.hide()
                self.setWindowOpacity(1.0)
                gone()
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
        self._note_cache = {}
        self.visible, self.notes, self.focus_id, self.focus_part = {}, [], "", 0
        self.scene_t = time.monotonic()
        self.manual = False
        self._cam_s = None                       # the camera jumps (not glides) to a new scene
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
        if self.big or self.user_geom is not None:     # the tab's size is fixed: judge by the room it has
            b = self._body()
            mw, mh = b.width(), b.height()
        else:
            mw, mh = limits(g)
            mw, mh = mw - 2 * PAD - 2 * SHADOW, mh - 2 * PAD - HEADER - 90 - 2 * SHADOW

        def score(x):       # how big it can be drawn; wide shapes suit a small tab better
            return min(mw / max(1, x.width), mh / max(1, x.height)) * (1.25 if x.width >= x.height else 1.0)
        return alt if score(alt) > score(lay) * 1.05 else lay

    def show_ids(self, ids: list[str]):
        """Reveal things in order. A table/list/chart reveals its rows one by one; "id.3" reveals up to part 3."""
        if not self.lay:
            return
        now = time.monotonic()
        t = now
        for i in ids:
            base, _, k = str(i).partition(".")
            if k.isdigit() and base in self.lay.nodes:
                t = self._reveal(base, int(k), t)
                continue
            if i in self.lay.groups or i in self.lay.nodes or any(e.id == i for e in self.lay.edges):
                if i in self.lay.nodes:
                    g = self.lay.info[i].get("in")
                    if g:
                        self.visible.setdefault(g, t)
                self.visible.setdefault(i, t)
                n = L.parts(self.lay.info[i]) if i in self.lay.nodes else 0
                if n:
                    t = self._reveal(i, n, t)
                else:
                    t += 0.18
        self._last_change = now

    def _reveal(self, nid: str, k: int, t: float) -> float:
        g = self.lay.info[nid].get("in")
        if g:
            self.visible.setdefault(g, t)
        self.visible.setdefault(nid, t)
        start = max(t, self.visible[nid] + 0.35)
        for j in range(1, min(k, L.parts(self.lay.info[nid])) + 1):
            key = f"{nid}.{j}"
            if key not in self.visible:
                self.visible[key] = start
                start += 0.22
        return start

    def show_all(self):
        if not self.lay:
            return
        ids = list(self.lay.groups) + list(self.lay.nodes) + [e.id for e in self.lay.edges]
        self.show_ids([i for i in ids if i not in self.visible])

    def focus(self, nid: str):
        if not self.lay:
            return
        base, _, k = str(nid).partition(".")
        if k.isdigit() and base in self.lay.nodes and L.parts(self.lay.info[base]):
            self.show_ids([nid])
            if (base, int(k)) != (self.focus_id, self.focus_part):
                self.focus_id, self.focus_part, self.focus_t = base, int(k), time.monotonic()
            return
        if nid in self.lay.nodes or nid in self.lay.groups:
            self.show_ids([nid])
            if nid != self.focus_id or self.focus_part:
                self.focus_id, self.focus_part, self.focus_t = nid, 0, time.monotonic()

    def unfocus(self):
        self.focus_id, self.focus_part = "", 0

    def note(self, near: str, text: str):
        near = str(near).partition(".")[0]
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
        """Global logical point near the node's lower-right (or the row/bar), for the buddy cursor."""
        if not self.lay:
            return None
        rc = self._rect_of(nid)
        if rc is None:
            return None
        p = self._map(QPointF(rc.left() + rc.width() * 0.82, rc.top() + rc.height() * 0.72))
        return QPointF(self.geometry().topLeft()) + p

    # ------------------------------------------------------------ geometry
    def _body(self) -> QRectF:
        c = self._card()
        return QRectF(c.left() + PAD, c.top() + HEADER + PAD * 0.6, c.width() - 2 * PAD,
                      c.height() - HEADER - PAD * 1.4 - self._caption_h())

    READ_MIN = 0.74      # below this zoom the hand-writing gets hard to read: follow along instead
    READ_GOOD = 0.95

    def _rect_of(self, key: str) -> QRectF | None:
        """Diagram-space rectangle of a node, group, edge or part ("table.3")."""
        lay = self.lay
        if not lay:
            return None
        base, _, k = str(key).partition(".")
        if k.isdigit() and base in lay.nodes and self.sk:
            parts = self.sk.shapes[base].get("parts", [])
            if 0 < int(k) <= len(parts):
                return QRectF(parts[int(k) - 1]["rect"])
        r = lay.nodes.get(key) or lay.groups.get(key)
        if r is not None:
            return _qr(r)
        for e in lay.edges:
            if e.id == key:
                return _qr(lay.nodes[e.src]).united(_qr(lay.nodes[e.dst]))
        return None

    def _extent(self) -> QRectF:
        ext = QRectF(0, 0, max(1.0, self.lay.width), max(1.0, self.lay.height))
        for b in self._note_rects():
            ext = ext.united(b)
        return ext

    def _fit_scale(self, ext: QRectF | None = None) -> float:
        b = self._body()
        e = ext or self._extent()
        return max(0.2, min(1.6, b.width() / max(1.0, e.width()), b.height() / max(1.0, e.height())))

    def _interest(self) -> QRectF:
        """What the camera should keep in view: the thing in focus and whatever just appeared."""
        now = time.monotonic()
        if self.focus_id:                   # the thing being talked about wins
            r = self._rect_of(f"{self.focus_id}.{self.focus_part}" if self.focus_part else self.focus_id)
            if r is not None:
                return r.adjusted(-40, -40, 40, 40)
        # otherwise the newest things, as many of them as fit on screen at a readable size
        b = self._body()
        maxw, maxh = b.width() / self.READ_MIN - 60, b.height() / self.READ_MIN - 60
        order = sorted(((t, k) for k, t in self.visible.items() if t <= now + 0.8), reverse=True)
        out = None
        for t, k in order:
            r = self._rect_of(k)
            if r is None:
                continue
            if out is None:
                out = r
                continue
            if now - t > 2.5:
                break
            u = out.united(r)
            if u.width() > maxw or u.height() > maxh:
                break
            out = u
        if out is None and self.lay.nodes:
            out = _qr(next(iter(self.lay.nodes.values())))
        return out.adjusted(-24, -24, 24, 24)

    def _clamp_center(self, c: QPointF, s: float, ext: QRectF) -> QPointF:
        b = self._body()
        hw, hh, m = b.width() / 2 / s, b.height() / 2 / s, 24 / s
        x = ext.center().x() if ext.width() <= 2 * hw else min(max(c.x(), ext.left() + hw - m), ext.right() - hw + m)
        y = ext.center().y() if ext.height() <= 2 * hh else min(max(c.y(), ext.top() + hh - m), ext.bottom() - hh + m)
        return QPointF(x, y)

    def _auto_target(self) -> tuple[float, QPointF]:
        ext = self._extent()
        fit = self._fit_scale(ext)
        if fit >= self.READ_MIN:
            return fit, ext.center()              # everything fits and is readable: show it all
        b = self._body()
        roi = self._interest()
        s = min(self.READ_GOOD, b.width() / max(1.0, roi.width()), b.height() / max(1.0, roi.height()))
        s = min(1.6, max(fit, self.READ_MIN, s))
        return s, self._clamp_center(roi.center(), s, ext)

    def _fit(self):
        if not self.lay or self.lay.width <= 0:
            return
        if self.manual:
            ext = self._extent()
            lo = min(self._fit_scale(ext) * 0.9, self.READ_MIN)
            self._tgt_s = min(2.4, max(lo, self._tgt_s))
            self._tgt_c = self._clamp_center(self._tgt_c, self._tgt_s, ext)
        else:
            self._tgt_s, self._tgt_c = self._auto_target()
        if self._cam_s is None:
            self._cam_s, self._cam_c = self._tgt_s, QPointF(self._tgt_c)
        self._apply_cam()

    def _apply_cam(self):
        b = self._body()
        s = self._cam_s or 1.0
        self.scale = s
        self.off = QPointF(b.center().x() - self._cam_c.x() * s, b.center().y() - self._cam_c.y() * s)

    def _step_cam(self, dt: float) -> bool:
        """Glide the camera toward its target. True while it's still moving."""
        if not self.lay or self._cam_s is None:
            return False
        if not self.manual and self._pan is None:
            self._tgt_s, self._tgt_c = self._auto_target()
        k = 1 - math.exp(-dt / (0.14 if self.manual else 0.34))
        ls, lt = math.log(self._cam_s), math.log(self._tgt_s)
        ds = lt - ls
        dc = self._tgt_c - self._cam_c
        if abs(ds) < 0.002 and abs(dc.x()) < 0.5 and abs(dc.y()) < 0.5:
            if self._cam_moving:
                self._cam_s, self._cam_c = self._tgt_s, QPointF(self._tgt_c)
                self._apply_cam()
                self._cam_moving = False
                return True
            return False
        self._cam_s = math.exp(ls + ds * k)
        self._cam_c = self._cam_c + dc * k
        self._apply_cam()
        self._cam_moving = True
        return True

    def zoom_at(self, pt: QPointF, factor: float):
        """Zoom around a point on the tab (mouse wheel, +/- buttons). Stops following along."""
        if not self.lay or self._cam_s is None:
            return
        ext = self._extent()
        lo = min(self._fit_scale(ext) * 0.9, self.READ_MIN)
        s0 = self._cam_s
        s1 = min(2.4, max(lo, s0 * factor))
        d = (pt - self.off) / s0
        off1 = pt - d * s1
        b = self._body()
        c = QPointF((b.center().x() - off1.x()) / s1, (b.center().y() - off1.y()) / s1)
        self.manual = True
        self._tgt_s, self._tgt_c = s1, self._clamp_center(c, s1, ext)
        self._cam_s, self._cam_c = self._tgt_s, QPointF(self._tgt_c)
        self._apply_cam()
        self.update()

    def show_whole(self):
        if not self.lay:
            return
        ext = self._extent()
        self.manual = True
        self._tgt_s, self._tgt_c = self._fit_scale(ext), ext.center()
        self.update()

    def follow(self):
        self.manual = False
        self.update()

    def wheelEvent(self, e):  # noqa: N802
        d = e.angleDelta().y() or e.pixelDelta().y()
        if d and self.lay:
            self.zoom_at(e.position(), 1.0017 ** d)
        e.accept()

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
                elif name == "zin":
                    self.zoom_at(self._body().center(), 1.25)
                elif name == "zout":
                    self.zoom_at(self._body().center(), 1 / 1.25)
                elif name == "whole":
                    self.show_whole()
                return
        if self.manual and self._follow_r.contains(p):
            self.follow()
            return
        if self._mini and self._mini[0].contains(p):
            self._mini_jump(p)
            self._pan = ("mini",)
            return
        self._anim.stop()
        if self._corner(p):
            self._resize = (e.globalPosition(), self.geometry())
        elif p.y() < SHADOW + HEADER:
            self._drag = e.globalPosition() - QPointF(self.geometry().topLeft())
        elif self.lay and self._body().contains(p) and self._cam_s:
            self._pan = (p, QPointF(self._cam_c))
            self.setCursor(Qt.ClosedHandCursor)

    def _mini_jump(self, p: QPointF):
        rect, ext, k = self._mini
        c = QPointF(ext.left() + (p.x() - rect.left()) / k, ext.top() + (p.y() - rect.top()) / k)
        self.manual = True
        self._tgt_c = self._clamp_center(c, self._tgt_s, ext)
        self.update()

    def mouseMoveEvent(self, e):  # noqa: N802
        p = e.position()
        if self._pan is not None:
            if self._pan[0] == "mini":
                self._mini_jump(p)
            else:
                start, c0 = self._pan
                c = c0 - (p - start) / (self._cam_s or 1.0)
                if (p - start).manhattanLength() > 3:
                    self.manual = True
                    self._tgt_c = self._clamp_center(c, self._cam_s, self._extent())
                    self._tgt_s = self._cam_s
                    self._cam_c = QPointF(self._tgt_c)
                    self._apply_cam()
                    self.update()
            return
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
        elif (self.manual and self._follow_r.contains(p)) or (self._mini and self._mini[0].contains(p)):
            self.setCursor(Qt.PointingHandCursor)
        elif self.lay and self._body().contains(p):
            self.setCursor(Qt.OpenHandCursor)          # drag to look around, wheel to zoom
        else:
            self.setCursor(Qt.ArrowCursor)
        if hov != self.hover:
            self.hover = hov
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._pan is not None:
            self._pan = None
            self.setCursor(Qt.OpenHandCursor)
        if self._drag is not None or self._resize is not None:
            if not self.big:
                self.user_geom = self.geometry()
        self._drag = self._resize = None

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        p = e.position()
        if p.y() < SHADOW + HEADER:
            self.toggle_big()
        elif self.lay and self._body().contains(p) and self._cam_s:
            if self._cam_s > self._fit_scale() * 1.05:
                self.show_whole()                       # zoomed in -> see everything
            else:
                self.zoom_at(p, 1.0 / self._cam_s)      # whole picture -> zoom to full size here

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
            self._draw_nav(qp)
        qp.restore()
        self._draw_chrome(qp, card)
        qp.end()

    def _draw_nav(self, qp):
        """When zoomed in: a small map of the whole drawing (click/drag it to look around), and a
        "Follow along" button after you've zoomed or panned yourself."""
        self._mini = None
        self._follow_r = QRectF()
        if not self.lay or self._cam_s is None:
            return
        b = self._body()
        ext = self._extent()
        s = self._cam_s
        if ext.width() * s > b.width() + 6 or ext.height() * s > b.height() + 6:
            k = min(190 / ext.width(), 120 / ext.height())
            mw, mh = ext.width() * k, ext.height() * k
            rect = QRectF(b.right() - mw - 6, b.bottom() - mh - 6, mw, mh)
            qp.save()
            qp.setPen(QPen(QColor(0, 0, 0, 40), 1))
            qp.setBrush(QColor(255, 253, 248, 235))
            qp.drawRoundedRect(rect.adjusted(-6, -6, 6, 6), 8, 8)
            for key, r in list(self.lay.groups.items()) + list(self.lay.nodes.items()):
                shown = key in self.visible
                qp.setPen(Qt.NoPen)
                qp.setBrush(QColor(90, 80, 70, 110 if shown else 35) if key in self.lay.nodes
                            else QColor(90, 80, 70, 18))
                qp.drawRect(QRectF(rect.left() + (r.x - ext.left()) * k, rect.top() + (r.y - ext.top()) * k,
                                   max(2.0, r.w * k), max(2.0, r.h * k)))
            vx0 = (b.left() - self.off.x()) / s
            vy0 = (b.top() - self.off.y()) / s
            view = QRectF(rect.left() + (vx0 - ext.left()) * k, rect.top() + (vy0 - ext.top()) * k,
                          b.width() / s * k, b.height() / s * k).intersected(rect.adjusted(-2, -2, 2, 2))
            qp.setPen(QPen(ACCENT, 2))
            qp.setBrush(QColor(232, 89, 12, 22))
            qp.drawRoundedRect(view, 3, 3)
            qp.restore()
            self._mini = (rect, ext, k)
        if self.manual:
            qp.save()
            text = "▶  Follow along"
            fm = QFontMetricsF(F_BTN)
            r = QRectF(b.left() + 4, b.bottom() - 40, fm.horizontalAdvance(text) + 28, 34)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(36, 33, 30, 225))
            qp.drawRoundedRect(r, 17, 17)
            qp.setFont(F_BTN)
            qp.setPen(QColor(248, 243, 238))
            qp.drawText(r, Qt.AlignCenter, text)
            qp.restore()
            self._follow_r = r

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
            if info.get("type", "box") != "box":
                rich.draw(qp, self, info, _qr(r), sh, p, lambda k, _n=nid: prog(f"{_n}.{k}", 0.45), now,
                          self.focus_part if focus == nid else 0, self.focus_t)
                qp.restore()
                continue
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
        if focus and not (self.focus_part and focus in lay.nodes):
            r = lay.nodes.get(focus) or lay.groups.get(focus)
            if r is not None:
                p = ease_pen((now - self.focus_t) / 0.5)
                pad = 12 if focus in lay.nodes else 8
                loop = S.ellipse(_qr(r).adjusted(-pad, -pad * 0.9, pad, pad * 0.9), focus + "o")
                pen = QPen(ACCENT, 3.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                self._ink(qp, S.partial(loop, p), pen)
        qp.restore()

    def _node_text(self, qp, info, r: L.Rect):
        inner = rich.text_rect(info, QRectF(r.x, r.y, r.w, r.h))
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
        if not self.lay or not self.notes:
            return
        qp.save()
        qp.translate(self.off)
        qp.scale(self.scale, self.scale)
        for k, ((near, text, t0), box) in enumerate(zip(self.notes, self._note_rects())):
            a = min(1.0, (now - t0) / 0.3)
            qp.save()
            qp.setOpacity(qp.opacity() * a)
            c = box.center()
            qp.translate(c)
            qp.rotate(-2.5 if k % 2 == 0 else 2)
            qp.translate(-c)
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(0, 0, 0, 30))
            qp.drawRect(box.translated(2, 3))
            qp.setBrush(NOTE)
            qp.drawRect(box)
            qp.setFont(F_NOTE)
            qp.setPen(INK)
            qp.drawText(box.adjusted(11, 8, -11, -8), text, _opt(text, center=False))
            qp.restore()
        qp.restore()

    def _note_rects(self) -> list[QRectF]:
        """Where each sticky note goes (diagram space, worked out once per note)."""
        if not self.lay or not self.sk:
            return []
        out: list[QRectF] = []
        fm = QFontMetricsF(F_NOTE)
        for k, (near, text, _t0) in enumerate(self.notes):
            key = (id(self.sk), k, near, text)
            box = self._note_cache.get(key)
            if box is None:
                r = self.lay.nodes.get(near)
                if r is None:
                    box = QRectF()
                else:
                    br = fm.boundingRect(QRectF(0, 0, 210, 400), Qt.TextWordWrap, text)
                    box = self._note_box(r, br.width() + 22, br.height() + 16, out)
                self._note_cache[key] = box
            out.append(box)
        return out

    def _obstacles(self) -> list[QRectF]:
        """Everything a note shouldn't cover, in diagram space (boxes, group titles, arrows, labels)."""
        if getattr(self, "_obs_sk", None) is self.sk:
            return self._obs
        obs = []
        lay, sk = self.lay, self.sk
        for r in lay.nodes.values():
            obs.append(_qr(r).adjusted(-8, -8, 8, 8))
        for r in lay.groups.values():
            obs.append(QRectF(r.x, r.y, r.w, 30))
        for e in lay.edges:
            for p in sk.shapes[e.id]["strokes"][0][::2]:
                obs.append(QRectF(p.x() - 6, p.y() - 6, 12, 12))
        obs += list(sk.label_boxes.values())
        self._obs_sk, self._obs = sk, obs
        return obs

    def _note_box(self, r, w: float, h: float, placed: list[QRectF]) -> QRectF:
        """Try spots around the box and keep the one that covers the least (boxes, arrows, other notes)."""
        tl, br_ = QPointF(r.x, r.y), QPointF(r.x + r.w, r.y + r.h)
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
        area = QRectF(-60, -50, self.lay.width + 120, self.lay.height + 100)
        obs = self._obstacles() + [p for p in placed if not p.isNull()]

        def cost(c: QRectF) -> float:
            inside = c.intersected(area)
            out = c.width() * c.height() - inside.width() * inside.height()
            hit = sum(c.intersected(o).width() * c.intersected(o).height() for o in obs if c.intersects(o))
            return out * 4 + hit
        return QRectF(min(enumerate(cands), key=lambda ic: (cost(ic[1]), ic[0]))[1])

    def _draw_chrome(self, qp, card: QRectF):
        # top bar: title + buttons
        btn = 38
        x = card.right() - 12
        self.btns = {}
        for name, glyph in (("close", "✕"), ("big", "⤢" if not self.big else "⤡"), ("replay", "↻"),
                            ("whole", "⊡"), ("zin", "+"), ("zout", "−")):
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
