"""See-through, click-through overlay that draws pointers/boxes/arrows on any monitor,
plus the drag-a-rectangle region picker."""
from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QWidget

from . import winutil, zorder
from .plat import IS_MAC, phys_scale

log = logging.getLogger(__name__)

GHOST_S = 0.3          # how long cleared drawings take to fade away

ACCENT = QColor(217, 119, 87)       # Claude orange
ACCENT2 = QColor(255, 196, 120)
INK = QColor(30, 27, 24)


# ---------------------------------------------------------------- coordinate mapping
def screen_phys_rect(screen) -> tuple[int, int, int, int]:
    """Physical-pixel rect (l, t, w, h) of a QScreen."""
    if IS_MAC:
        g = screen.geometry()
        return g.x(), g.y(), g.width(), g.height()
    name = screen.name()
    for m in winutil.monitors():
        if m["device"].lower() == name.lower():
            return m["left"], m["top"], m["width"], m["height"]
    g, dpr = screen.geometry(), phys_scale(screen.devicePixelRatio())
    pw, ph = round(g.width() * dpr), round(g.height() * dpr)
    # Qt often names screens by model ("M27Q"); Qt6 keeps each screen's native top-left, so match on that
    mons = winutil.monitors()
    for m in mons:
        if (m["left"], m["top"]) == (g.x(), g.y()) and abs(m["width"] - pw) <= 2:
            return m["left"], m["top"], m["width"], m["height"]
    if len(mons) == 1:
        m = mons[0]
        return m["left"], m["top"], m["width"], m["height"]
    return g.x(), g.y(), pw, ph


def phys_to_logical(x: float, y: float) -> QPointF:
    """Physical screen pixel -> Qt logical coordinates (handles per-monitor DPI)."""
    for s in QGuiApplication.screens():
        l, t, w, h = screen_phys_rect(s)
        if l <= x < l + w and t <= y < t + h:
            g, dpr = s.geometry(), phys_scale(s.devicePixelRatio())
            return QPointF(g.x() + (x - l) / dpr, g.y() + (y - t) / dpr)
    return QPointF(x, y)


def logical_to_phys(p) -> tuple[float, float]:
    s = QGuiApplication.screenAt(p.toPoint()) or QGuiApplication.primaryScreen()
    l, t, _w, _h = screen_phys_rect(s)
    g, dpr = s.geometry(), phys_scale(s.devicePixelRatio())
    return l + (p.x() - g.x()) * dpr, t + (p.y() - g.y()) * dpr


@dataclass
class Item:
    """An annotation in PHYSICAL screen pixels."""
    type: str
    x: float
    y: float
    w: float = 0
    h: float = 0
    x2: float = 0
    y2: float = 0
    label: str = ""
    step: int = 0
    snapped: tuple | None = None   # (l, t, r, b) of a UI element we snapped to
    appear_at: float = 0.0          # monotonic time the item becomes visible


class OverlayController:
    def __init__(self):
        self.items: list[Item] = []
        self.windows: dict[str, OverlayWindow] = {}
        self.buddy: QPointF | None = None
        self.buddy_label = ""
        self._flight: list[tuple[float, QPointF, QPointF, float, str]] = []
        self.expires_at = 0.0
        self.fade_start = 0.0
        self.ghost: list = []
        self.ghost_t = 0.0
        self.timer = QTimer()
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        self.on_cleared = None
        self.on_bound_visible = None       # callback(bool): the drawings' window was left / came back
        # Drawings belong to the window they're about: hidden while another program is in front,
        # back when it returns, moved along when it moves, gone when it closes.
        self.anchor = 0
        self.anchor_rect: tuple | None = None
        self.dx = self.dy = 0.0
        self.bound_vis = 1.0               # 0..1, fades when the window isn't in front
        self.bound_on = True
        self._last_check = 0.0
        self._last_tick = 0.0
        QGuiApplication.instance().screenAdded.connect(lambda *_: self._rebuild())
        QGuiApplication.instance().screenRemoved.connect(lambda *_: self._rebuild())
        zorder.register(zorder.DRAWINGS, lambda: list(self.windows.values()))

    def _rebuild(self):
        for w in self.windows.values():
            w.close()
            w.deleteLater()
        self.windows = {}
        if self.items:
            self._ensure_windows()

    def _ensure_windows(self):
        for s in QGuiApplication.screens():
            if s.name() not in self.windows:
                self.windows[s.name()] = OverlayWindow(self, s)
        for w in self.windows.values():
            w.sync_geometry()
            if not w.isVisible():
                w.show()
                w.apply_native()
        zorder.request()

    # ------------------------------------------------------------ binding to a window
    def _bind(self, items: list[Item], anchor: int | None):
        """Remember which window these drawings are about (the one under them, else the active one)."""
        if anchor is None:
            anchor = 0
            try:
                own = os.getpid()
                if items:
                    ax, ay = _anchor(items[0])
                    h = winutil.window_at(int(ax), int(ay))
                    if h and winutil.window_pid(h) != own:
                        anchor = h
                if not anchor:
                    h = winutil.foreground_window()
                    if h and winutil.window_pid(h) != own:
                        anchor = h
            except Exception as e:  # noqa: BLE001
                log.debug("bind failed: %s", e)
        if anchor != self.anchor:
            self.bound_vis = 1.0
        self.anchor = anchor
        self.dx = self.dy = 0.0
        st = winutil.window_state(anchor) if anchor else None
        self.anchor_rect = st[0] if st else None
        if not st:
            self.anchor = 0

    def _check_bound(self):
        """Is the drawings' window in front? Updates the move offset; clears if the window closed."""
        if not self.anchor or not self.bound_on:
            return True
        st = winutil.window_state(self.anchor)
        if st is None:
            log.info("drawings' window closed: clearing")
            self.clear(fade=False)
            return None
        rect, minimized = st
        if self.anchor_rect:
            self.dx, self.dy = rect[0] - self.anchor_rect[0], rect[1] - self.anchor_rect[1]
        if minimized:
            return False
        fg = winutil.foreground_window()
        if not fg or fg == self.anchor:
            return True
        try:
            pid = winutil.window_pid(fg)
        except Exception:  # noqa: BLE001
            return True
        if pid == os.getpid():
            return getattr(self, "_bound_target", 1.0) > 0.5   # Buddy's own windows don't change anything
        return pid == winutil.window_pid(self.anchor) and _owned_by(fg, self.anchor)

    def show_items(self, items: list[Item], seconds: int, animate: bool, start_phys: tuple[float, float],
                   anchor: int | None = None):
        self.ghost = []
        self.items = items
        now = time.monotonic()
        self._bind(items, anchor)
        self._last_check = now
        self._flight = []
        if animate and items:
            pos = QPointF(*start_phys)
            t = now
            for it in items:
                tgt = QPointF(*_anchor(it))
                dist = math.hypot(tgt.x() - pos.x(), tgt.y() - pos.y())
                dur = min(0.9, 0.35 + dist / 3000)
                self._flight.append((t, pos, tgt, dur, it.label))
                it.appear_at = t + dur * 0.8
                t += dur + 0.55
                pos = tgt
            self.buddy = QPointF(*start_phys)
        else:
            for it in items:
                it.appear_at = now
            self.buddy = None      # v2: the buddy is its own window (buddy.py)
        self.expires_at = (self._flight[-1][0] + 2 if self._flight else now) + seconds if seconds > 0 else 0
        self.fade_start = 0.0
        self._ensure_windows()
        self.timer.start()

    def drawn(self) -> list:
        """What to paint: the current items, or the ones fading away after a clear."""
        return self.items or self.ghost

    def clear(self, fade: bool = True):
        """Remove everything. With fade (the default) the drawings fade out over ~0.3 s; they stop counting
        as shown straight away, and anything new that's shown cancels the fade."""
        had = bool(self.items)
        if fade and not had and self.ghost:
            return                          # already fading out
        if fade and had and self.bound_vis > 0 and any(w.isVisible() for w in self.windows.values()):
            self.ghost, self.ghost_t = self.items, time.monotonic()
            self.items = []
            self._flight = []
            self.buddy = None
            self.anchor = 0
            self.timer.start()
            if self.on_cleared:
                self.on_cleared()
            return
        self.ghost = []
        self.items = []
        self.anchor = 0
        self.bound_vis = 1.0
        self._bound_target = 1.0
        self.dx = self.dy = 0.0
        self.buddy = None
        self._flight = []
        self.timer.stop()
        for w in self.windows.values():
            w.hide()
        if had and self.on_cleared:
            self.on_cleared()

    @property
    def active(self) -> bool:
        return bool(self.items)

    def opacity(self) -> float:
        a = self.bound_vis
        if not self.items and self.ghost:
            return a * max(0.0, 1 - (time.monotonic() - self.ghost_t) / GHOST_S)
        if self.fade_start:
            a *= max(0.0, 1 - (time.monotonic() - self.fade_start) / 0.6)
        return a

    def _tick(self):
        now = time.monotonic()
        dt = min(0.1, now - self._last_tick) if self._last_tick else 0.016
        self._last_tick = now
        if not self.items and self.ghost:
            if now - self.ghost_t >= GHOST_S:
                self.clear(fade=False)
            else:
                for w in self.windows.values():
                    w.update()
            return
        if self.anchor and now - self._last_check >= 0.1:
            self._last_check = now
            ok = self._check_bound()
            if ok is None:
                return
            want = 1.0 if ok else 0.0
            was = getattr(self, "_bound_target", 1.0) > 0.5
            self._bound_target = want
            if (want > 0.5) != was and self.on_bound_visible:
                self.on_bound_visible(want > 0.5)
        target = getattr(self, "_bound_target", 1.0)
        if self.bound_vis != target:
            step = dt / 0.15
            self.bound_vis = min(target, self.bound_vis + step) if target > self.bound_vis \
                else max(target, self.bound_vis - step)
        if self.bound_vis <= 0 and self.expires_at:
            self.expires_at += dt            # the clock doesn't run while you're in another program
        if self._flight:
            for (t0, a, b, dur, label) in self._flight:
                if now < t0:
                    break
                k = min(1.0, (now - t0) / dur)
                e = 1 - (1 - k) ** 3
                # arc: lift the path a bit so it looks like a flying cursor
                mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2 - min(160, abs(b.x() - a.x()) * 0.25 + 30))
                p = a * ((1 - e) ** 2) + mid * (2 * (1 - e) * e) + b * (e ** 2)
                self.buddy = p
                self.buddy_label = label if k >= 1 else ""
        if self.expires_at and now >= self.expires_at and not self.fade_start:
            self.fade_start = now
        if self.fade_start and self.opacity() <= 0:
            self.clear(fade=False)
            return
        for w in self.windows.values():
            w.update()


def _owned_by(win: int, owner: int) -> bool:
    """A dialog/popup of the anchored window (Windows); other OSes: same app counts."""
    try:
        import sys
        if sys.platform != "win32":
            return True
        import ctypes
        u = ctypes.WinDLL("user32")
        u.GetWindow.restype = ctypes.c_void_p
        u.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        h = win
        for _ in range(4):
            h = u.GetWindow(h, 4) or 0        # GW_OWNER
            if not h:
                return False
            if int(h) == int(owner):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _anchor(it: Item) -> tuple[float, float]:
    if it.snapped:
        l, t, r, b = it.snapped
        return (l + r) / 2, (t + b) / 2
    if it.type == "box":
        return it.x + it.w / 2, it.y + it.h / 2
    if it.type == "arrow":
        return it.x2, it.y2
    return it.x, it.y


class OverlayWindow(QWidget):
    def __init__(self, ctl: OverlayController, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.ctl = ctl
        self.scr = screen
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.sync_geometry()

    def sync_geometry(self):
        self.setScreen(self.scr)
        self.setGeometry(self.scr.geometry())
        self.phys = screen_phys_rect(self.scr)
        self.dpr = phys_scale(self.scr.devicePixelRatio())

    def apply_native(self):
        hwnd = int(self.winId())
        winutil.make_click_through(hwnd)
        winutil.exclude_from_capture(hwnd)

    def p(self, x: float, y: float) -> QPointF:
        return QPointF((x + self.ctl.dx - self.phys[0]) / self.dpr, (y + self.ctl.dy - self.phys[1]) / self.dpr)

    def paintEvent(self, _ev):  # noqa: N802
        items = self.ctl.drawn()
        if not items and not self.ctl.buddy:
            return
        if self.ctl.opacity() <= 0.001:
            return
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setOpacity(self.ctl.opacity())
        now = time.monotonic()
        pulse = (math.sin(now * 5) + 1) / 2
        self._placed: list[QRectF] = []          # labels drawn this frame (they mustn't overlap)
        self._shapes = [(id(it), self._shape_rect(it)) for it in items if now >= it.appear_at]
        for it in items:
            if now < it.appear_at:
                continue
            age = min(1.0, (now - it.appear_at) / 0.25)
            qp.save()
            qp.setOpacity(self.ctl.opacity() * age)
            self._draw_item(qp, it, pulse)
            qp.restore()
        if self.ctl.buddy is not None:
            self._draw_buddy(qp, self.p(self.ctl.buddy.x(), self.ctl.buddy.y()))
        qp.end()

    # ------------------------------------------------------------ drawing
    def _pen(self, width=3.0, color=ACCENT, alpha=255):
        c = QColor(color)
        c.setAlpha(alpha)
        pen = QPen(c, width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        return pen

    def _glow_rect(self, qp, r: QRectF, radius=8.0, pulse=0.0):
        for w, a in ((10, 40), (6, 70)):
            qp.setPen(self._pen(w + pulse * 3, ACCENT, a))
            qp.drawRoundedRect(r, radius, radius)
        qp.setPen(self._pen(2.5, ACCENT2))
        qp.drawRoundedRect(r, radius, radius)

    def _draw_item(self, qp: QPainter, it: Item, pulse: float):
        if it.snapped:
            l, t, r, b = it.snapped
            a, bb = self.p(l, t), self.p(r, b)
            rect = QRectF(a, bb).adjusted(-4, -4, 4, 4)
            self._glow_rect(qp, rect, 6, pulse)
            self._label(qp, rect.bottomLeft() + QPointF(0, 8), it, rect)
            return
        if it.type == "box":
            a, b = self.p(it.x, it.y), self.p(it.x + it.w, it.y + it.h)
            rect = QRectF(a, b)
            qp.fillRect(rect, QColor(217, 119, 87, 28))
            self._glow_rect(qp, rect, 8, pulse)
            self._label(qp, rect.bottomLeft() + QPointF(0, 8), it, rect)
        elif it.type == "circle":
            c = self.p(it.x, it.y)
            rx, ry = it.w / 2 / self.dpr, it.h / 2 / self.dpr
            for w, al in ((10, 40), (6, 70)):
                qp.setPen(self._pen(w + pulse * 3, ACCENT, al))
                qp.drawEllipse(c, rx, ry)
            qp.setPen(self._pen(2.5, ACCENT2))
            qp.drawEllipse(c, rx, ry)
            self._label(qp, c + QPointF(rx * 0.7 + 6, ry * 0.7 + 6), it, None)
        elif it.type == "arrow":
            a, b = self.p(it.x, it.y), self.p(it.x2, it.y2)
            self._arrow(qp, a, b)
            self._label(qp, a + QPointF(-10 if a.x() > b.x() else 10, 10), it, None, anchor_tail=True)
        elif it.type == "text":
            self._label(qp, self.p(it.x, it.y), it, None)
        else:  # point
            c = self.p(it.x, it.y)
            r = 14 + pulse * 10
            qp.setPen(self._pen(3, ACCENT, int(200 - pulse * 150)))
            qp.setBrush(Qt.NoBrush)
            qp.drawEllipse(c, r, r)
            qp.setBrush(QColor(217, 119, 87, 200))
            qp.setPen(self._pen(2, QColor("white")))
            qp.drawEllipse(c, 6, 6)
            qp.setBrush(Qt.NoBrush)
            self._label(qp, c + QPointF(20, 16), it, None)

    def _arrow(self, qp, a: QPointF, b: QPointF):
        dx, dy = b.x() - a.x(), b.y() - a.y()
        ln = math.hypot(dx, dy) or 1
        ux, uy = dx / ln, dy / ln
        ctrl = QPointF((a.x() + b.x()) / 2 - uy * ln * 0.18, (a.y() + b.y()) / 2 + ux * ln * 0.18)
        path = QPainterPath(a)
        end = QPointF(b.x() - ux * 6, b.y() - uy * 6)
        path.quadTo(ctrl, end)
        for w, al in ((12, 40), (7, 80)):
            qp.setPen(self._pen(w, ACCENT, al))
            qp.drawPath(path)
        qp.setPen(self._pen(4, ACCENT))
        qp.drawPath(path)
        # head along the curve's final tangent
        tx, ty = b.x() - ctrl.x(), b.y() - ctrl.y()
        tl = math.hypot(tx, ty) or 1
        tx, ty = tx / tl, ty / tl
        size = 20
        left = QPointF(b.x() - tx * size - ty * size * 0.6, b.y() - ty * size + tx * size * 0.6)
        right = QPointF(b.x() - tx * size + ty * size * 0.6, b.y() - ty * size - tx * size * 0.6)
        qp.setPen(self._pen(2, ACCENT))
        qp.setBrush(ACCENT)
        qp.drawPolygon(QPolygonF([b, left, right]))
        qp.setBrush(Qt.NoBrush)

    def _label(self, qp, at: QPointF, it: Item, avoid: QRectF | None, anchor_tail=False):
        text = it.label.strip()
        steps = sum(1 for i in self.ctl.drawn() if i.step) > 1
        if not text and not steps:
            return
        if steps:
            text = f"{it.step}  {text}".strip()
        f = QFont("Segoe UI", 11)
        f.setWeight(QFont.DemiBold)
        qp.setFont(f)
        fm = QFontMetricsF(f)
        maxw = 320
        br = fm.boundingRect(QRectF(0, 0, maxw, 400), Qt.TextWordWrap, text)
        w, h = br.width() + 20, br.height() + 12
        x, y = at.x(), at.y()
        if anchor_tail and x > self.width() / 2:
            x -= w
        # keep on screen
        x = max(6, min(x, self.width() - w - 6))
        if y + h > self.height() - 6:
            y = (avoid.top() - h - 8) if avoid is not None else (self.height() - h - 6)
        y = max(6, y)
        box = QRectF(x, y, w, h)
        box = self._free_spot(box, id(it))
        self._placed.append(box)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(0, 0, 0, 60))
        qp.drawRoundedRect(box.translated(0, 2), 9, 9)
        qp.setBrush(INK)
        qp.setPen(QPen(ACCENT, 1.5))
        qp.drawRoundedRect(box, 9, 9)
        qp.setPen(QColor("white"))
        qp.drawText(box.adjusted(10, 6, -10, -6), Qt.TextWordWrap, text)

    def _shape_rect(self, it: Item) -> QRectF:
        if it.snapped:
            l, t, r, b = it.snapped
            return QRectF(self.p(l, t), self.p(r, b)).adjusted(-8, -8, 8, 8)
        if it.type == "box":
            return QRectF(self.p(it.x, it.y), self.p(it.x + it.w, it.y + it.h)).adjusted(-6, -6, 6, 6)
        c = self.p(it.x, it.y)
        rad = max(it.w, it.h, 40) / 2 / self.dpr + 8 if it.type == "circle" else 22
        return QRectF(c.x() - rad, c.y() - rad, rad * 2, rad * 2)

    def _free_spot(self, box: QRectF, own: int = 0) -> QRectF:
        """Move a label off other labels and off the highlighted shapes (down first, then up, then sideways)."""
        def bad(b):
            return any(b.intersects(o) for o in self._placed) or \
                any(b.intersects(o) for k, o in getattr(self, "_shapes", []) if k != own)
        if not bad(box):
            return box
        step = box.height() + 6
        for dx, dy in [(0, step), (0, -step), (0, 2 * step), (0, -2 * step), (box.width() + 8, 0),
                       (-(box.width() + 8), 0), (0, 3 * step)]:
            b = box.translated(dx, dy)
            if b.left() < 4 or b.top() < 4 or b.right() > self.width() - 4 or b.bottom() > self.height() - 4:
                continue
            if not bad(b):
                return b
        for dy in [step, 2 * step, 3 * step]:                   # at least don't cover another label
            b = box.translated(0, dy)
            if b.bottom() <= self.height() - 4 and not any(b.intersects(o) for o in self._placed):
                return b
        return box

    def _draw_buddy(self, qp, c: QPointF):
        if not self.rect().adjusted(-40, -40, 40, 40).contains(c.toPoint()):
            return
        # a little orange cursor (Claude's pointer)
        poly = QPolygonF([c, c + QPointF(0, 24), c + QPointF(6.5, 18), c + QPointF(11, 27.5),
                          c + QPointF(15, 25.5), c + QPointF(10.5, 16.5), c + QPointF(18, 16.5)])
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(0, 0, 0, 70))
        qp.drawPolygon(poly.translated(2, 3))
        qp.setBrush(ACCENT)
        qp.setPen(QPen(QColor("white"), 2))
        qp.drawPolygon(poly)


# ---------------------------------------------------------------- region picker
class RegionPicker(QWidget):
    """Full-screen dim layer on one monitor; drag to select. Emits physical rect or None."""

    picked = Signal(object)

    def __init__(self, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.scr = screen
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setCursor(Qt.CrossCursor)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.phys = screen_phys_rect(screen)
        self.dpr = phys_scale(screen.devicePixelRatio())
        self.a = self.b = None
        self.done = False

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        winutil.exclude_from_capture(int(self.winId()))
        self.activateWindow()
        self.setFocus()

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self._finish(None)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.RightButton:
            self._finish(None)
            return
        self.a = self.b = e.position()
        self.update()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self.a is not None:
            self.b = e.position()
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self.a is None:
            return
        r = QRectF(self.a, e.position()).normalized()
        if r.width() < 6 or r.height() < 6:
            self.a = self.b = None
            self.update()
            return
        l, t = self.phys[0] + r.left() * self.dpr, self.phys[1] + r.top() * self.dpr
        self._finish((int(l), int(t), int(r.width() * self.dpr), int(r.height() * self.dpr)))

    def _finish(self, val):
        if self.done:
            return
        self.done = True
        self.picked.emit(val)
        self.close()

    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        dim = QColor(10, 10, 10, 110)
        full = QRectF(self.rect())
        if self.a is not None and self.b is not None:
            r = QRectF(self.a, self.b).normalized()
            path = QPainterPath()
            path.addRect(full)
            path.addRect(r)
            qp.fillPath(path, dim)
            qp.setPen(QPen(ACCENT, 2))
            qp.drawRect(r)
        else:
            qp.fillRect(full, dim)
        qp.setPen(QColor("white"))
        f = QFont("Segoe UI", 13)
        qp.setFont(f)
        qp.drawText(QRect(0, 30, self.width(), 40), Qt.AlignHCenter,
                    "Drag around what you want to ask about  -  Esc to cancel")
        qp.end()
