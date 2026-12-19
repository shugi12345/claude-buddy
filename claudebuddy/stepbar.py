"""Small 'Step 2 - Click Personalization  [Next] [Stop]' pill shown at the top of the screen in guide mode.
Takes clicks but never steals focus from the app you're working in."""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from . import fade, winutil, zorder
from .plat import phys_scale

CSS = """
#pill { background: rgba(28,25,23,240); border: 1px solid #d97757; border-radius: 18px; }
QLabel { color: #f3eee9; font-size: 14px; }
#step { color: #d97757; font-weight: 700; }
QPushButton { background: #2d2926; color: #e8e2dc; border: 1px solid #4a423c; border-radius: 12px;
              padding: 4px 12px; font-size: 13px; }
QPushButton:hover { background: #3a3430; }
QPushButton#next { background: #d97757; color: white; border: none; font-weight: 600; }
"""


class StepBar(QWidget):
    next = Signal()
    back = Signal()
    repeat = Signal()
    stop = Signal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        zorder.register(zorder.BARS, lambda: self)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(CSS)
        pill = QFrame(self)
        pill.setObjectName("pill")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(pill)
        lay = QHBoxLayout(pill)
        lay.setContentsMargins(16, 7, 8, 7)
        lay.setSpacing(8)
        self.step = QLabel("")
        self.step.setObjectName("step")
        self.text = QLabel("")
        self.text.setMaximumWidth(560)
        lay.addWidget(self.step)
        lay.addWidget(self.text, 1)
        for name, label, sig, tip in (("back", "↶", self.back, "Previous step"),
                                      ("repeat", "↻", self.repeat, "Say it again"),
                                      ("next", "Next", self.next, "I did it / skip ahead"),
                                      ("stop", "✕", self.stop, "Stop the guide")):
            b = QPushButton(label)
            b.setObjectName(name)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(sig.emit)
            lay.addWidget(b)
        self._native = False

    def show_step(self, n: int, text: str, screen=None):
        self.step.setText(f"Step {n}" if n else "")
        self.set_text(text)
        self._place(screen)

    def set_text(self, text: str):
        self.text.setText(text)
        self.adjustSize()

    def _place(self, screen=None):
        scr = screen or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        self.adjustSize()
        self.move(g.x() + (g.width() - self.width()) // 2, g.y() + 14)
        fade.cancel(self)
        if not self.isVisible():
            fade.fade_in(self)
        zorder.request()
        if not self._native:
            winutil.exclude_from_capture(int(self.winId()))
            self._native = True

    def phys_rect(self) -> tuple[int, int, int, int] | None:
        """Our own window rect in physical pixels, so clicks on it aren't counted as guide actions."""
        if not self.isVisible():
            return None
        if sys.platform == "win32":
            return winutil.window_rect(int(self.winId()))
        g, dpr = self.frameGeometry(), phys_scale(self.devicePixelRatioF())
        return round(g.left() * dpr), round(g.top() * dpr), round((g.right() + 1) * dpr), round((g.bottom() + 1) * dpr)
