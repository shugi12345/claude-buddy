"""The floating chat panel."""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QKeyEvent, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QSizeGrip, QTextBrowser, QVBoxLayout, QWidget)

from . import winutil
from .annotations import visible_text

CSS = """
#card { background: #1f1d1b; border: 1px solid #3a3531; border-radius: 14px; }
QLabel { color: #e8e2dc; }
#title { font-weight: 600; font-size: 13px; }
#chip { color: #d97757; border: 1px solid #5a4134; border-radius: 8px; padding: 1px 7px; font-size: 11px; }
#status { color: #b8aca2; font-size: 12px; }
#hint { color: #8d827a; font-size: 11px; }
QTextBrowser { background: transparent; border: none; color: #ece6e0; font-size: 14px;
               selection-background-color: #d97757; }
QPlainTextEdit { background: #2a2724; border: 1px solid #3f3934; border-radius: 10px; color: #f3eee9;
                 font-size: 14px; padding: 6px; selection-background-color: #d97757; }
QPlainTextEdit:focus { border-color: #d97757; }
QPushButton { background: #2d2926; color: #e8e2dc; border: 1px solid #423b35; border-radius: 9px;
              padding: 5px 9px; font-size: 13px; }
QPushButton:hover { background: #3a3430; }
QPushButton:disabled { color: #6b625b; }
QPushButton#send { background: #d97757; color: white; border: none; font-weight: 600; padding: 5px 14px; }
QPushButton#send:hover { background: #e2896b; }
QPushButton#stop { background: #5b2f2a; border-color: #7a3c35; }
QPushButton#flat { background: transparent; border: none; padding: 3px 6px; font-size: 14px; }
QPushButton#flat:hover { background: #34302c; }
QPushButton#flat:checked { color: #d97757; }
QCheckBox { color: #b8aca2; font-size: 12px; }
QScrollBar:vertical { background: transparent; width: 8px; }
QScrollBar::handle:vertical { background: #4a433d; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""

WELCOME = """### Hi! I'm your screen buddy.

Press **{ask}** anywhere and I'll look at the screen you're on, then ask me anything about it.

- **{region}** - drag a box around just one part of the screen
- **{voice}** - same as {ask} but you can talk (Windows voice typing)
- **{clear}** - clear my drawings from the screen

I can point at things, draw boxes and arrows, and walk you through steps.
Uses your Claude membership through Claude Code - no API key.
"""


class InputBox(QPlainTextEdit):
    submit = Signal()
    escape = Signal()

    def keyPressEvent(self, e: QKeyEvent):  # noqa: N802
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
            self.submit.emit()
            return
        if e.key() == Qt.Key_Escape:
            self.escape.emit()
            return
        super().keyPressEvent(e)


class Panel(QWidget):
    send = Signal(str)
    stop = Signal()
    new_chat = Signal()
    open_settings = Signal()
    pick_region = Signal()
    retake = Signal()
    voice = Signal()
    speak_last = Signal()
    sign_in = Signal()
    clear_drawings = Signal()

    def __init__(self, settings):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.settings = settings
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(CSS)
        self.setWindowTitle("Claude Buddy")
        self.messages: list[dict] = []
        self.streaming = ""
        self._drag: QPoint | None = None
        self._busy_since = 0.0
        self._render_pending = False
        self.resize(settings.panel_width, settings.panel_height)
        self.setMinimumSize(340, 300)
        self.setWindowOpacity(settings.panel_opacity)

        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 8, 12, 10)
        lay.setSpacing(8)

        # header
        head = QHBoxLayout()
        self.title = QLabel("✳  Claude Buddy")
        self.title.setObjectName("title")
        self.chip = QLabel(settings.model)
        self.chip.setObjectName("chip")
        head.addWidget(self.title)
        head.addWidget(self.chip)
        head.addStretch(1)
        self.btn_clear = self._flat("⌫", "Clear drawings from the screen", self.clear_drawings.emit)
        self.btn_new = self._flat("＋", "New conversation", self.new_chat.emit)
        self.btn_speak = self._flat("🔊", "Read the last answer aloud", self.speak_last.emit)
        self.btn_copy = self._flat("⧉", "Copy the last answer", self._copy_last)
        self.btn_settings = self._flat("⚙", "Settings", self.open_settings.emit)
        self.btn_pin = self._flat("📌", "Keep on top", self._toggle_pin)
        self.btn_pin.setCheckable(True)
        self.btn_pin.setChecked(True)
        self.btn_close = self._flat("✕", "Hide (Esc)", self.hide)
        for b in (self.btn_clear, self.btn_new, self.btn_speak, self.btn_copy, self.btn_settings, self.btn_pin,
                  self.btn_close):
            head.addWidget(b)
        self.header = QWidget()
        self.header.setLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.header)

        # transcript
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setFrameShape(QFrame.NoFrame)
        self.view.document().setDefaultStyleSheet(
            "a { color: #e39a7c; } code { background: #2c2825; color: #f0c9b6; } "
            "pre { background: #161412; color: #e7dfd8; padding: 8px; } "
            "blockquote { color: #cfc4bb; } hr { color: #3a3531; }")
        lay.addWidget(self.view, 1)

        # sign-in banner (hidden unless needed)
        self.banner = QFrame()
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(8, 6, 8, 6)
        self.banner.setStyleSheet("QFrame { background: #3b2a22; border-radius: 9px; }")
        self.banner_text = QLabel("")
        self.banner_text.setWordWrap(True)
        self.banner_btn = QPushButton("Sign in")
        self.banner_btn.setObjectName("send")
        self.banner_btn.clicked.connect(self.sign_in.emit)
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(self.banner_btn)
        self.banner.hide()
        lay.addWidget(self.banner)

        # screenshot strip
        strip = QHBoxLayout()
        self.thumb = QLabel()
        self.thumb.setFixedHeight(46)
        self.thumb.setStyleSheet("border: 1px solid #3f3934; border-radius: 6px;")
        self.shot_label = QLabel("No screenshot attached")
        self.shot_label.setObjectName("hint")
        self.btn_retake = self._flat("📷", "Take a fresh screenshot of the screen under the mouse", self.retake.emit)
        self.btn_region = self._flat("⬚", "Select an area of the screen", self.pick_region.emit)
        self.btn_drop = self._flat("🗙", "Don't send the screenshot", self._drop_shot)
        self.auto_shot = QCheckBox("Fresh screenshot each message")
        self.auto_shot.setChecked(settings.attach_screen_on_followups)
        self.auto_shot.setToolTip("When on, every message includes what's on your screen right now.")
        strip.addWidget(self.thumb)
        strip.addWidget(self.shot_label, 1)
        strip.addWidget(self.btn_retake)
        strip.addWidget(self.btn_region)
        strip.addWidget(self.btn_drop)
        lay.addLayout(strip)
        lay.addWidget(self.auto_shot)

        # status
        st = QHBoxLayout()
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setObjectName("stop")
        self.btn_stop.clicked.connect(self.stop.emit)
        self.btn_stop.hide()
        st.addWidget(self.status, 1)
        st.addWidget(self.btn_stop)
        lay.addLayout(st)

        # input row
        row = QHBoxLayout()
        self.input = InputBox()
        self.input.setPlaceholderText("Ask about your screen…   (Enter to send, Shift+Enter = new line)")
        self.input.setFixedHeight(64)
        self.input.submit.connect(self._submit)
        self.input.escape.connect(self.hide)
        self.btn_mic = QPushButton("🎤")
        self.btn_mic.setToolTip("Talk instead of typing (Windows voice typing, Win+H)")
        self.btn_mic.clicked.connect(self.voice.emit)
        self.btn_send = QPushButton("Send")
        self.btn_send.setObjectName("send")
        self.btn_send.clicked.connect(self._submit)
        col = QVBoxLayout()
        col.addWidget(self.btn_send)
        col.addWidget(self.btn_mic)
        row.addWidget(self.input, 1)
        row.addLayout(col)
        lay.addLayout(row)

        grip_row = QHBoxLayout()
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        grip_row.addWidget(self.hint, 1)
        grip_row.addWidget(QSizeGrip(self), 0, Qt.AlignRight | Qt.AlignBottom)
        lay.addLayout(grip_row)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(60)
        self._render_timer.timeout.connect(self.render)
        self.has_shot = False
        self.set_welcome()

    # ------------------------------------------------------------- helpers
    def _flat(self, text, tip, slot):
        b = QPushButton(text)
        b.setObjectName("flat")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda *_: slot())
        return b

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        winutil.exclude_from_capture(int(self.winId()))

    def _toggle_pin(self):
        on = self.btn_pin.isChecked()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()

    def set_hotkey_hint(self, text: str):
        self.hint.setText(text)

    def set_welcome(self):
        s = self.settings
        self.view.setMarkdown(WELCOME.format(ask=s.hotkey_ask or "(no hotkey)", region=s.hotkey_region or "-",
                                             voice=s.hotkey_voice or "-", clear=s.hotkey_clear or "-"))

    def show_near_cursor(self):
        pos = QCursor.pos()
        scr = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        avail = scr.availableGeometry()
        w, h = self.width(), self.height()
        x = pos.x() + 24
        y = pos.y() - h // 3
        if x + w > avail.right() - 8:
            x = pos.x() - w - 24
        x = max(avail.left() + 8, min(x, avail.right() - w - 8))
        y = max(avail.top() + 8, min(y, avail.bottom() - h - 8))
        if not self.isVisible() or not scr.geometry().intersects(self.frameGeometry()):
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    # ------------------------------------------------------------- screenshot strip
    def set_shot(self, png: bytes | None, desc: str = ""):
        self.has_shot = bool(png)
        if png:
            pm = QPixmap()
            pm.loadFromData(png)
            self.thumb.setPixmap(pm.scaledToHeight(44, Qt.SmoothTransformation))
            self.thumb.show()
            self.shot_label.setText(desc or "Screenshot attached")
            self.btn_drop.show()
        else:
            self.thumb.clear()
            self.thumb.hide()
            self.shot_label.setText("No screenshot - text only" if not self.auto_shot.isChecked()
                                    else "A fresh screenshot is taken when you send")
            self.btn_drop.hide()

    def _drop_shot(self):
        self.auto_shot.setChecked(False)
        self.set_shot(None)

    # ------------------------------------------------------------- transcript
    def add_user(self, text: str, with_shot: bool):
        self.messages.append({"role": "user", "text": text, "shot": with_shot})
        self.render()

    def begin_answer(self):
        self.streaming = ""
        self.set_busy(True)

    def append_delta(self, chunk: str):
        self.streaming += chunk
        if not self._render_timer.isActive():
            self._render_timer.start()

    def end_answer(self, full: str, note: str = ""):
        text = visible_text(full) or "_(Claude didn't write anything - maybe it only drew on the screen.)_"
        self.messages.append({"role": "assistant", "text": text + (f"\n\n_{note}_" if note else "")})
        self.streaming = ""
        self.set_busy(False)
        self.render()

    def add_error(self, text: str):
        self.messages.append({"role": "error", "text": text})
        self.streaming = ""
        self.set_busy(False)
        self.render()

    def add_note(self, text: str):
        self.messages.append({"role": "note", "text": text})
        self.render()

    def clear_chat(self):
        self.messages = []
        self.streaming = ""
        self.set_busy(False)
        self.set_welcome()

    def last_answer(self) -> str:
        for m in reversed(self.messages):
            if m["role"] == "assistant":
                return m["text"]
        return ""

    def _copy_last(self):
        t = self.last_answer()
        if t:
            QApplication.clipboard().setText(t)
            self.status.setText("Copied.")

    def render(self):
        sb = self.view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 30
        parts = []
        for m in self.messages:
            if m["role"] == "user":
                cam = " 📷" if m.get("shot") else ""
                q = m["text"].replace("\n", "\n> ")
                parts.append(f"> **You{cam}:** {q}")
            elif m["role"] == "assistant":
                parts.append(m["text"])
            elif m["role"] == "error":
                parts.append(f"**⚠ {m['text']}**")
            else:
                parts.append(f"*{m['text']}*")
        if self.streaming or self.btn_stop.isVisible():
            parts.append(visible_text(self.streaming) + " ▍")
        if not parts:
            self.set_welcome()
            return
        self.view.setMarkdown("\n\n---\n\n".join(parts))
        if at_bottom or self.streaming:
            sb.setValue(sb.maximum())

    # ------------------------------------------------------------- state
    def set_busy(self, busy: bool):
        self.btn_stop.setVisible(busy)
        self.btn_send.setEnabled(not busy)
        if busy:
            self._busy_since = time.monotonic()
            self._timer.start()
            self._tick()
        else:
            self._timer.stop()
            self.status.setText("")

    def _tick(self):
        s = int(time.monotonic() - self._busy_since)
        word = "Looking at your screen" if not self.streaming else "Answering"
        extra = "  (first answer after starting can take a bit)" if s > 12 and not self.streaming else ""
        self.status.setText(f"{word}… {s}s{extra}")

    def set_status(self, text: str):
        self.status.setText(text)

    def show_banner(self, text: str, button: str = "Sign in"):
        self.banner_text.setText(text)
        self.banner_btn.setText(button)
        self.banner.show()

    def hide_banner(self):
        self.banner.hide()

    def _submit(self):
        t = self.input.toPlainText().strip()
        if not t or self.btn_stop.isVisible():
            return
        self.input.clear()
        self.send.emit(t)

    # ------------------------------------------------------------- dragging
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and e.position().y() < 44:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self.settings.panel_width, self.settings.panel_height = self.width(), self.height()


def make_icon_pixmap(size: int = 64, busy: bool = False) -> QPixmap:
    pm = QPixmap(QSize(size, size))
    pm.fill(Qt.transparent)
    qp = QPainter(pm)
    qp.setRenderHint(QPainter.Antialiasing)
    qp.setBrush(QColor("#d97757") if not busy else QColor("#e9a23b"))
    qp.setPen(Qt.NoPen)
    qp.drawEllipse(2, 2, size - 4, size - 4)
    # little cursor in the middle
    s = size / 64
    path = QPainterPath()
    pts = [(22, 14), (22, 46), (30, 38), (36, 50), (41, 48), (35, 36), (46, 36)]
    path.moveTo(pts[0][0] * s, pts[0][1] * s)
    for x, y in pts[1:]:
        path.lineTo(x * s, y * s)
    path.closeSubpath()
    qp.setBrush(QColor("white"))
    qp.drawPath(path)
    qp.end()
    return pm
