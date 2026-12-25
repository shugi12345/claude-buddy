"""'Buddy is driving' visuals: a status pill (Pause/Continue/Stop, or Yes/No when asking) at the bottom of the
screen and a thin glowing border around the screen while Buddy controls the PC."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from . import fade, winutil, zorder
from .plat import phys_scale
from .plat import IS_WIN
from .stepbar import CSS

CSS2 = CSS + """
QPushButton#yes { background: #3f8f5b; color: white; border: none; font-weight: 600; }
QPushButton#no { background: #9b3b30; color: white; border: none; font-weight: 600; }
#dot { color: #d97757; font-size: 16px; }
"""


class Dot(QLabel):
    """The status dot. It pulses by repainting itself (a new style sheet per frame restyled the whole pill)."""

    def __init__(self):
        super().__init__("●")
        self.alpha = 1.0

    def set_alpha(self, a: float):
        if a != self.alpha:
            self.alpha = a
            self.update()

    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setOpacity(self.alpha)
        qp.setFont(self.font())
        qp.setPen(self.palette().color(self.foregroundRole()))
        qp.drawText(self.contentsRect(), int(self.alignment()), self.text())
        qp.end()


class DriveBar(QWidget):
    pause = Signal()
    resume = Signal()
    stop = Signal()
    yes = Signal()
    no = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        zorder.register(zorder.BARS, lambda: self)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(CSS2)
        pill = QFrame(self)
        pill.setObjectName("pill")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(pill)
        lay = QHBoxLayout(pill)
        lay.setContentsMargins(14, 7, 8, 7)
        lay.setSpacing(8)
        self.dot = Dot()
        self.dot.setObjectName("dot")
        self.dot.setFixedWidth(16)             # the dot pulses in place; it never hides (that made text jump)
        self.text = QLabel("")
        self.text.setMinimumWidth(300)         # steady pill width while the status text changes
        self.text.setMaximumWidth(620)
        lay.addWidget(self.dot)
        lay.addWidget(self.text, 1)
        self.buttons = {}
        for name, label, sig, tip in (("pause", "Pause", self.pause, "Let me take over"),
                                      ("resume", "Continue", self.resume, "Go on"),
                                      ("yes", "Yes", self.yes, "Go ahead"),
                                      ("no", "No", self.no, "Don't do it"),
                                      ("stop", "✕", self.stop, "Stop the task (Esc Esc)")):
            b = QPushButton(label)
            b.setObjectName(name)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(sig.emit)
            lay.addWidget(b)
            self.buttons[name] = b
        self._native = False
        self.mode = "run"
        self.t0 = time.monotonic()
        self.blink = QTimer(self)
        self.blink.setInterval(50)
        self.blink.timeout.connect(self._pulse)
        self._width = 0

    def _pulse(self):
        self.dot.set_alpha(0.35 + 0.65 * (0.5 + 0.5 * math.sin(time.monotonic() * 4.0)))

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if self.mode == "run":
            self.blink.start()

    def hideEvent(self, e):  # noqa: N802
        self.blink.stop()
        super().hideEvent(e)

    def set_mode(self, mode: str, text: str = ""):
        """run | paused | confirm | done"""
        self.mode = mode
        vis = {"run": ("pause", "stop"), "paused": ("resume", "stop"), "confirm": ("yes", "no"),
               "done": ("stop",)}[mode]
        for k, b in self.buttons.items():
            b.setVisible(k in vis)
        self.buttons["stop"].setText("✕")
        if text:
            self.set_text(text)
        self.dot.set_alpha(1.0)
        (self.blink.start if mode == "run" else self.blink.stop)()
        self._place()

    def set_text(self, text: str):
        text = self.text.fontMetrics().elidedText(text, Qt.ElideRight, 620)
        if text == self.text.text() and self.isVisible() and not fade.fading(self):
            return
        self.text.setText(text)
        self.adjustSize()
        if self.isVisible():
            self._place()

    def _place(self):
        scr = QGuiApplication.screenAt(self.pos()) if self.isVisible() else None
        scr = scr or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self.adjustSize()
        # only grow while visible, so the pill doesn't shrink and re-centre with every status change
        if self.isVisible() and self._width > self.width():
            self.resize(self._width, self.height())
        self._width = self.width()
        self.move(g.x() + (g.width() - self.width()) // 2, g.y() + g.height() - self.height() - 18)
        fade.cancel(self)
        if not self.isVisible():
            fade.fade_in(self)
        zorder.request()
        if not self._native:
            winutil.exclude_from_capture(int(self.winId()))
            self._native = True

    def phys_rect(self):
        if not self.isVisible():
            return None
        if IS_WIN:
            return winutil.window_rect(int(self.winId()))
        g, dpr = self.frameGeometry(), phys_scale(self.devicePixelRatioF())
        return round(g.left() * dpr), round(g.top() * dpr), round((g.right() + 1) * dpr), round((g.bottom() + 1) * dpr)


class Glow(QWidget):
    """Click-through glowing frame around each screen while Buddy drives. It's painted once; the breathing is
    the window's opacity, so a big screen isn't redrawn 20 times a second."""

    def __init__(self, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(screen.geometry())
        self.paused = False
        self._native = False
        self.t = QTimer(self)
        self.t.setInterval(50)
        self.t.timeout.connect(self._breathe)

    def _breathe(self):
        self.setWindowOpacity(0.66 + 0.34 * abs(((time.monotonic() * 0.8) % 2) - 1))

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not self._native:
            h = int(self.winId())
            winutil.make_click_through(h)
            winutil.exclude_from_capture(h)
            self._native = True
        self._breathe()
        self.t.start()

    def hideEvent(self, e):  # noqa: N802
        self.t.stop()
        super().hideEvent(e)

    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        col = QColor(140, 140, 140) if self.paused else QColor(217, 119, 87)
        for w, a in ((10, 0.18), (5, 0.35), (2, 0.9)):
            c = QColor(col)
            c.setAlphaF(0.9 * a)
            qp.setPen(QPen(c, w))
            qp.drawRoundedRect(QRectF(w / 2, w / 2, self.width() - w, self.height() - w), 8, 8)


class Glows:
    def __init__(self):
        self.ws: list[Glow] = []
        self._geos: list = []

    def show(self, paused=False):
        geos = [s.geometry() for s in QGuiApplication.screens()]
        if geos != self._geos:                 # first time, or the monitors changed since
            for w in self.ws:
                w.close()
                w.deleteLater()
            self.ws, self._geos = [Glow(s) for s in QGuiApplication.screens()], geos
        for w in self.ws:
            if w.paused != paused:
                w.paused = paused
                w.update()
            w.show()

    def hide(self):
        for w in self.ws:
            w.hide()
