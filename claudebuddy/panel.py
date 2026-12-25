"""The floating chat panel."""
from __future__ import annotations

import html
import re
import time

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QGuiApplication, QKeyEvent, QPainter, QPainterPath, QPixmap,
                           QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument)
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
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
QPlainTextEdit { background: #2a2724; border: 1px solid #3f3934; border-radius: 14px; color: #f3eee9;
                 font-size: 14px; padding: 6px; selection-background-color: #d97757; }
QPlainTextEdit:focus { border-color: #d97757; }
QPushButton { background: #2d2926; color: #e8e2dc; border: 1px solid #423b35; border-radius: 9px;
              padding: 5px 9px; font-size: 13px; }
QPushButton:hover { background: #3a3430; }
QPushButton:disabled { color: #6b625b; }
QPushButton#send { background: #d97757; color: white; border: none; font-weight: 700; font-size: 17px;
                   border-radius: 20px; padding: 0; }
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
        self._stale = False                     # something changed while the chat was hidden
        self._drawn: list[str] = []             # html of the finished blocks now in the view...
        self._drawn_live = ""                   # ...and of the answer still being written
        self._live_at = 0                       # where that one starts in the document
        self._html: dict[tuple, str] = {}       # message -> its html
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

        # header: title + three buttons
        head = QHBoxLayout()
        self.title = QLabel("✳  Claude Buddy")
        self.title.setObjectName("title")
        head.addWidget(self.title)
        head.addStretch(1)
        self.btn_new = self._flat("＋", "New conversation", self.new_chat.emit)
        self.btn_settings = self._flat("⚙", "Settings", self.open_settings.emit)
        self.btn_close = self._flat("✕", "Hide (Esc)", self.hide)
        for b in (self.btn_new, self.btn_settings, self.btn_close):
            head.addWidget(b)
        self.header = QWidget()
        self.header.setLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.header)

        # transcript
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setFrameShape(QFrame.NoFrame)
        self.view.document().setUndoRedoEnabled(False)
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

        # status (only while busy) + stop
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
        self.input.setPlaceholderText("Ask anything…")
        self.input.setFixedHeight(48)
        self.input.submit.connect(self._submit)
        self.input.escape.connect(self.hide)
        self.btn_send = QPushButton("↑")
        self.btn_send.setObjectName("send")
        self.btn_send.setToolTip("Send (Enter)")
        self.btn_send.setFixedSize(40, 40)
        self.btn_send.clicked.connect(self._submit)
        row.addWidget(self.input, 1)
        row.addWidget(self.btn_send, 0, Qt.AlignVCenter)
        lay.addLayout(row)

        grip_row = QHBoxLayout()
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        grip_row.addWidget(self.hint, 1)
        grip_row.addWidget(QSizeGrip(self), 0, Qt.AlignRight | Qt.AlignBottom)
        lay.addLayout(grip_row)

        # kept for compatibility, not shown (the screen is always shared; it's a setting)
        self.auto_shot = QCheckBox(self)
        self.auto_shot.setChecked(settings.attach_screen_on_followups)
        self.auto_shot.hide()
        self.thumb, self.shot_label = QLabel(self), QLabel(self)
        self.btn_retake = self._flat("", "", self.retake.emit)
        self.btn_region = self._flat("", "", self.pick_region.emit)
        self.btn_drop = self._flat("", "", self._drop_shot)
        self.btn_mic = self._flat("", "", self.voice.emit)
        for w in (self.thumb, self.shot_label, self.btn_retake, self.btn_region, self.btn_drop, self.btn_mic):
            w.setParent(self)
            w.hide()

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(40)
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
        if self._stale:
            self.render()

    def set_hotkey_hint(self, text: str):
        self.hint.setText(text)

    def set_welcome(self):
        s = self.settings
        self._stale, self._drawn, self._drawn_live = False, [], ""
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
        self.render(to_end=True)

    def begin_answer(self, kind: str = "answer"):
        self.streaming = ""
        self.stream_kind = kind
        self.set_busy(True)

    def append_delta(self, chunk: str):
        self.streaming += chunk
        if not self.isVisible():
            self._stale = True                   # drawn when the chat is opened
        elif not self._render_timer.isActive():
            self._render_timer.start()

    def end_answer(self, full: str, note: str = "", kind: str = "answer"):
        text = visible_text(full)
        if not text and kind == "do":
            return self._end_quiet()             # the hands report on their own
        text = text or "(I only drew on the screen this time.)"
        self.messages.append({"role": "assistant", "text": text, "kind": kind, "note": note})
        self.streaming = ""
        self.set_busy(False)
        self.render()

    def _end_quiet(self):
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

    def add_step(self, n, text: str):
        self.messages.append({"role": "step", "n": n, "text": text})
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


    def render(self, to_end: bool = False):
        """Chat as clear blocks: your message, then Buddy's reply labelled with what it did, in short
        paragraphs; steps and status lines on their own rows. (No blinking cursor: it made text jump.)

        Only what's new is put into the view (rebuilding a long chat for every few words made it crawl), and
        nothing while the chat is hidden. If you scrolled up to read, it stays where you are."""
        if not self.isVisible():
            self._stale = True
            return
        self._stale = False
        self._render_timer.stop()
        done = self._blocks()
        live = visible_text(self.streaming) if self.streaming else ""
        if live:
            live = _block({"role": "assistant", "text": live, "kind": getattr(self, "stream_kind", "answer")})
        if not done and not live:
            self.set_welcome()
            return
        if done == self._drawn and live == self._drawn_live:
            return
        sb = self.view.verticalScrollBar()
        at, at_bottom = sb.value(), to_end or sb.value() >= sb.maximum() - 30
        n = len(self._drawn)
        self.view.setUpdatesEnabled(False)
        try:
            if n and done[:n] == self._drawn:
                if self._drawn_live:
                    self._cut_live()
                for b in done[n:]:
                    self._add_html(b)
            else:
                self.view.setHtml(_page("".join(done)))
            self._drawn, self._drawn_live = done, ""
            if live:
                if done:
                    c = QTextCursor(self.view.document())
                    c.movePosition(QTextCursor.End)
                    self._live_at, self._live_fmt = c.position(), (c.blockFormat(), c.blockCharFormat())
                    self._add_html(live)
                    self._drawn_live = live
                else:                            # nothing before it: no need to be clever
                    self.view.setHtml(_page(live))
        finally:
            self.view.setUpdatesEnabled(True)
        lay = self.view.document().documentLayout()      # Qt sizes long chats bit by bit: get the real height now,
        lay.documentSizeChanged.emit(lay.documentSize())  # or "the bottom" is a guess and jumps a moment later
        sb.setValue(sb.maximum() if at_bottom else at)

    def _blocks(self) -> list[str]:
        """The html of every message (worked out once each)."""
        old, new, out = self._html, {}, []
        for m in self.messages:
            key = (m["role"], m.get("text", ""), m.get("kind"), m.get("note"), m.get("n"))
            h = new[key] = new.get(key) or old.get(key) or _block(m)
            out.append(h)
        self._html = new
        return out

    def _add_html(self, block: str):
        """Append one block, looking exactly as if the whole chat had been set at once."""
        c = QTextCursor(self.view.document())
        c.movePosition(QTextCursor.End)
        c.beginEditBlock()
        if block.startswith("<table"):
            c.insertHtml(_page(block))
        else:
            c.insertBlock(QTextBlockFormat(), QTextCharFormat())
            start = c.position()
            c.insertHtml(_page(block))
            tmp = QTextDocument()                # inserting drops the first paragraph's spacing: put it back
            tmp.setHtml(_page(block))
            c.setPosition(start)
            c.setBlockFormat(tmp.firstBlock().blockFormat())
        c.endEditBlock()

    def _cut_live(self):
        """Take the half-written answer out again (it's always the last block)."""
        c = QTextCursor(self.view.document())
        c.setPosition(self._live_at)
        c.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        c.removeSelectedText()
        c.setBlockFormat(self._live_fmt[0])      # (the line before it takes on the removed text's spacing)
        c.setBlockCharFormat(self._live_fmt[1])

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


# ------------------------------------------------------------------ chat rendering
BODY = "font-size:14px; color:#ece6e0;"
KIND_LABEL = {"answer": "Answer", "explain": "Explained with a sketch", "guide": "Step-by-step guide",
              "do": "Doing it", "region": "About the area you picked"}


def _page(body: str) -> str:
    return f'<body style="{BODY}">{body}</body>'


def _esc(t: str) -> str:
    t = html.escape(t)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)


def _rtl(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and sum("\u0590" <= c <= "\u05ff" for c in letters) / len(letters) > 0.3


def paragraphs(text: str, per: int = 2) -> list[str]:
    """Split an answer into short paragraphs (its own line breaks, then about two sentences each)."""
    out = []
    for para in re.split(r"\n\s*\n|\n", text.strip()):
        para = para.strip()
        if not para:
            continue
        sents = re.split(r"(?<=[.!?])\s+(?=[A-Z\u0590-\u05ff0-9\"'(])", para)
        for i in range(0, len(sents), per):
            out.append(" ".join(sents[i:i + per]))
    return out


LTR = ' dir="ltr"'          # said outright: Qt otherwise carries a Hebrew paragraph's direction on


def _dir(t: str) -> str:
    return ' dir="rtl" align="right"' if _rtl(t) else ""


def _block(m: dict) -> str:
    role, text = m["role"], m.get("text", "")
    if role == "user":
        return (f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:12px;"><tr>'
                f'<td width="18%"></td><td bgcolor="#3a2f28" style="padding:9px 12px; border-radius:12px;">'
                f'<div style="color:#c9a594; font-size:11px; margin-bottom:3px;">You</div>'
                f'<div{_dir(text)} style="color:#f6f1ec;">{_esc(text)}</div></td></tr></table>')
    if role == "assistant":
        label = KIND_LABEL.get(m.get("kind", "answer"), "Answer")
        paras = "".join(f'<p{_dir(p)} style="margin:0 0 8px 0; line-height:140%;">{_esc(p)}</p>'
                        for p in paragraphs(text))
        note = f'<p style="color:#9d9189; font-size:12px; margin:0;">{_esc(m["note"])}</p>' if m.get("note") else ""
        return (f'<div{LTR} style="margin-top:12px;"><span style="color:#d97757; font-weight:600;">✳ Buddy</span>'
                f'<span style="color:#8d827a; font-size:12px;">  ·  {label}</span></div>'
                f'<div style="margin-top:4px;">{paras}{note}</div>')
    if role == "error":
        return (f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-top:10px;"><tr>'
                f'<td bgcolor="#4a2420" style="padding:8px 12px; color:#ffd9d2;">⚠  {_esc(text)}</td></tr></table>')
    if role == "step":
        return (f'<div{_dir(text) or LTR} style="margin:6px 0 0 4px; color:#f0c9b6;">'
                f'<span style="color:#d97757; font-weight:600;">Step {m.get("n", "")}</span>  {_esc(text)}</div>')
    return f'<div{_dir(text) or LTR} style="margin-top:8px; color:#a99d94; font-size:12px;">{_esc(text)}</div>'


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
