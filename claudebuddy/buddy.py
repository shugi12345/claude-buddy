"""The buddy: a small orange cursor that rides next to the mouse, shows listening/thinking/talking,
flies to whatever is being talked about, plus a caption bubble with the current sentence."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen, QPolygonF, QTextOption
from PySide6.QtWidgets import QWidget

from . import fade, winutil, zorder

ACCENT = QColor(217, 119, 87)
SIZE = 64
OFFSET = QPointF(18, 14)
IDLE_MS = 150          # hidden: only a slow look at whether the app wants the cursor (keep_visible)
STILL_MS = 33          # shown but nothing moves: watch the mouse
RETURN_S = 0.38        # flying back to the mouse


def _tool_flags():
    return (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)


class _Layer(QWidget):
    def __init__(self):
        super().__init__(None, _tool_flags())
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._native = False

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not self._native:
            hwnd = int(self.winId())
            winutil.make_click_through(hwnd)
            winutil.exclude_from_capture(hwnd)
            self._native = True


class BuddyWindow(_Layer):
    def __init__(self, ctl: "Buddy"):
        super().__init__()
        self.ctl = ctl
        self.resize(SIZE + 70, SIZE)

    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        c = QPointF(8, 6)
        st, now = self.ctl.state, time.monotonic()
        scale = 1.0 + (0.12 * self.ctl.level if st in ("speaking", "listening") else 0)
        qp.translate(c)
        qp.scale(scale, scale)
        poly = QPolygonF([QPointF(0, 0), QPointF(0, 24), QPointF(6.5, 18), QPointF(11, 27.5), QPointF(15, 25.5),
                          QPointF(10.5, 16.5), QPointF(18, 16.5)])
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(0, 0, 0, 70))
        qp.drawPolygon(poly.translated(1.5, 2.5))
        qp.setBrush(ACCENT)
        qp.setPen(QPen(QColor("white"), 1.8))
        qp.drawPolygon(poly)
        qp.resetTransform()
        x0 = 34
        if st == "listening":
            qp.setPen(Qt.NoPen)
            qp.setBrush(QColor(255, 255, 255, 235))
            for i in range(7):
                ph = math.sin(now * 9 + i * 0.9) * 0.5 + 0.5
                h = 4 + (self.ctl.level * 22 + 3) * (0.35 + 0.65 * ph)
                qp.drawRoundedRect(QRectF(x0 + i * 6, 20 - h / 2, 3.5, h), 1.75, 1.75)
            qp.setBrush(QColor(230, 70, 60))
            qp.drawEllipse(QPointF(x0 + 48, 20), 3.5 + 1.2 * math.sin(now * 6), 3.5 + 1.2 * math.sin(now * 6))
        elif st == "transcribing":
            qp.setPen(Qt.NoPen)
            for i in range(3):
                a = 0.35 + 0.65 * (math.sin(now * 7 - i * 0.8) * 0.5 + 0.5)
                qp.setBrush(QColor(255, 255, 255, int(255 * a)))
                qp.drawEllipse(QPointF(x0 + 6 + i * 11, 20), 3.6, 3.6)
        elif st == "thinking":
            qp.setPen(QPen(ACCENT, 3, Qt.SolidLine, Qt.RoundCap))
            qp.setBrush(Qt.NoBrush)
            qp.drawArc(QRectF(x0, 8, 24, 24), int(-now * 360 * 16) % (360 * 16), 260 * 16)
            qp.setPen(QPen(QColor(255, 255, 255, 90), 3))
            qp.drawArc(QRectF(x0, 8, 24, 24), 0, 360 * 16)
        qp.end()


class CaptionWindow(_Layer):
    MAXW = 420

    def __init__(self):
        super().__init__()
        self.text = ""
        self.font = QFont("Segoe UI", 12)
        self.opacity = 1.0

    def set_text(self, text: str):
        if text.strip() == self.text and self.text:
            return
        self.text = text.strip()
        fm = QFontMetricsF(self.font)
        r = fm.boundingRect(QRectF(0, 0, self.MAXW - 28, 2000), Qt.TextWordWrap, self.text)
        self.resize(int(min(self.MAXW, r.width() + 30)), int(r.height() + 20))
        self.update()

    def paintEvent(self, _):  # noqa: N802
        if not self.text:
            return
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setOpacity(self.opacity)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        qp.setPen(QPen(QColor(217, 119, 87, 200), 1.2))
        qp.setBrush(QColor(28, 25, 23, 238))
        qp.drawRoundedRect(r, 11, 11)
        qp.setPen(QColor(245, 240, 235))
        qp.setFont(self.font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WordWrap)
        opt.setTextDirection(Qt.RightToLeft if _is_rtl(self.text) else Qt.LeftToRight)
        opt.setAlignment(Qt.AlignRight if _is_rtl(self.text) else Qt.AlignLeft)
        qp.drawText(r.adjusted(13, 9, -13, -9), self.text, opt)
        qp.end()


def _is_rtl(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and sum("\u0590" <= c <= "\u05ff" for c in letters) / len(letters) > 0.3


class Buddy:
    """state: hidden | idle | listening | transcribing | thinking | speaking"""

    def __init__(self, settings):
        self.s = settings
        self.timer = QTimer()
        self._state = "hidden"
        self.level = 0.0
        self.win = BuddyWindow(self)
        self.cap = CaptionWindow()
        self.pos = self._idle_pos = QPointF(QCursor.pos()) + OFFSET
        self.fly_from: QPointF | None = None
        self.fly_to: QPointF | None = None     # logical coords of the target (tip of the cursor)
        self.fly_t0 = 0.0
        self.fly_dur = 0.7
        self.hold_until = 0.0                  # stay at the target until this time (0 = until released)
        self.pinned = False                    # stays at target until release()
        self.cap_until = 0.0
        self.cap_t0 = 0.0
        self.keep_visible = lambda: False      # app hook: guide / task running -> stay visible
        self._return_t0 = 0.0
        self.wobble_t0 = 0.0
        self._last = time.monotonic()
        self._painted: tuple | None = None     # what the cursor window shows, so it's only redrawn on change
        self._painted_t = 0.0
        self._cap_key: tuple | None = None
        zorder.register(zorder.CURSOR, lambda: self.win)
        zorder.register(zorder.CAPTION, lambda: self.cap)
        self.timer.setTimerType(Qt.CoarseTimer)
        self.timer.setInterval(IDLE_MS)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    # ------------------------------------------------------------ pace
    # The timer runs at the screen's own rate while something moves, slowly while it's just sitting there,
    # and next to never while hidden. Anything that shows or moves the cursor calls wake().
    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, st: str):
        self._state = st
        self.wake()

    def _set_pace(self, ms: int):
        if self.timer.interval() != ms:
            self.timer.setTimerType(Qt.PreciseTimer if ms < STILL_MS else Qt.CoarseTimer)
            self.timer.setInterval(ms)

    def _fast_ms(self) -> int:
        scr = QGuiApplication.screenAt(self.pos.toPoint()) or QGuiApplication.primaryScreen()
        hz = scr.refreshRate() if scr else 60.0
        return max(7, min(16, int(1000 / hz))) if hz > 1 else 16

    def wake(self):
        """Something is about to show or move: leave the slow idle pace at once."""
        if self.timer.interval() >= STILL_MS:
            if self.timer.interval() >= IDLE_MS:
                self._last = time.monotonic()
                if self.pos is self._idle_pos:             # nobody moved it meanwhile: it's by the mouse
                    self.pos = QPointF(QCursor.pos()) + OFFSET
            self._set_pace(self._fast_ms())

    # ------------------------------------------------------------ API
    NEEDED = ("listening", "transcribing", "thinking")      # states that show the cursor by themselves

    def needed(self) -> bool:
        """Show the cursor only when it adds something: you're talking, it's thinking, it's pointing at
        something, or a guide/task is running (or the user chose 'always')."""
        returning = self._return_t0 and time.monotonic() - self._return_t0 < RETURN_S + 0.05
        return (self.s.buddy_always or self.state in self.NEEDED or self.fly_to is not None
                or bool(returning) or self.keep_visible())

    def set_state(self, st: str):
        if st == "idle" and not self.s.buddy_always:
            st = "hidden"                      # idle = not needed = invisible
        self.state = st
        if self.needed():
            if not self.win.isVisible():
                self.pos = QPointF(QCursor.pos()) + OFFSET
            self._show_win()
            zorder.request()

    def fly(self, target: QPointF, pin: bool = False, hold: float = 2.5, fast: bool = False):
        self.wake()
        self.fly_from = QPointF(self.pos)
        self.fly_to = QPointF(target)
        self.fly_t0 = time.monotonic()
        d = math.hypot(target.x() - self.pos.x(), target.y() - self.pos.y())
        self.fly_dur = min(0.22, 0.08 + d / 9000) if fast else min(0.68, 0.26 + d / 3900)
        self.pinned = pin
        self.hold_until = 0 if pin else time.monotonic() + self.fly_dur + hold
        self._show_win()
        zorder.request()

    def wobble(self):
        self.wobble_t0 = time.monotonic()
        self.wake()

    def hide_now(self):
        """Guide/task over: drop the pointer and hide the cursor straight away (unless 'always show')."""
        self.pinned = False
        self.fly_to = None
        self._return_t0 = 0.0
        self.set_state("idle")
        if not self.s.buddy_always and not self.keep_visible() and self.win.isVisible():
            fade.fade_out(self.win)

    def release(self):
        self.pinned = False
        self.hold_until = time.monotonic()
        self.wake()

    def caption(self, text: str, secs: float | None = None):
        if not self.s.captions or not text.strip():
            return
        self.wake()
        new = not self.cap.isVisible() or self.cap.opacity < 0.5
        self.cap.set_text(text)
        if new:
            self.cap.opacity = 0.0             # fades in
            self.cap_t0 = time.monotonic()
        self.cap_until = time.monotonic() + (secs if secs else 3.0 + len(text) * 0.06)
        self._place_caption()
        if not self.cap.isVisible():
            self.cap.show()
        zorder.request()

    def hide_caption(self):
        self.cap.hide()
        self.cap.text = ""
        self._cap_key = None

    def fade_caption(self):
        """Let the caption fade away (instead of vanishing)."""
        if self.cap.isVisible():
            self.cap_until = 0.0
            self.wake()

    def _show_win(self):
        if fade.fading(self.win):
            fade.cancel(self.win)
        if not self.win.isVisible():
            self._painted = None               # its old picture may be out of date
            fade.fade_in(self.win, 110)

    def raise_all(self):
        zorder.request()

    def dismiss(self):
        """Shake: drop the caption and send the cursor home."""
        self.release()
        self.fly_to = None
        self._return_t0 = 0.0
        self.fade_caption()

    # ------------------------------------------------------------ animation
    def _tick(self):
        now = time.monotonic()
        dt = min(0.25, max(0.001, now - self._last))
        self._last = now
        visible = self.needed()
        cap = self.cap.isVisible()
        if not visible and not cap:
            if self.win.isVisible() and not fade.fading(self.win):
                fade.fade_out(self.win)
            self.pos = self._idle_pos = QPointF(QCursor.pos()) + OFFSET
            self._set_pace(IDLE_MS)
            return
        if visible and not self.win.isVisible() and self.pos is self._idle_pos:
            self.pos = QPointF(QCursor.pos()) + OFFSET         # the app wants it shown: start at the mouse
        moving = self._move(now, dt)
        if visible:
            if not self.win.isVisible():
                zorder.request()
            self._show_win()
            wx = 0.0
            if self.wobble_t0 and now - self.wobble_t0 < 0.45:
                k = now - self.wobble_t0
                wx = math.sin(k * 60) * 9 * (1 - k / 0.45)
                moving = True
            self.win.move(int(self.pos.x() - 8 + wx), int(self.pos.y() - 6))
            moving = self._repaint(now) or moving
        elif self.win.isVisible() and not fade.fading(self.win):
            fade.fade_out(self.win)
        if cap:
            moving = self._tick_caption(now, dt) or moving
        self._set_pace(self._fast_ms() if moving else STILL_MS)

    def _move(self, now: float, dt: float) -> bool:
        """Flying to a target, flying back, or trailing the mouse. True while it's on the move."""
        if self.fly_to is not None:
            k = min(1.0, (now - self.fly_t0) / self.fly_dur)
            e = 1 - (1 - k) ** 3
            a, b = self.fly_from, self.fly_to
            mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2 - min(150, abs(b.x() - a.x()) * 0.25 + 30))
            self.pos = a * ((1 - e) ** 2) + mid * (2 * (1 - e) * e) + b * (e ** 2)
            if k >= 1 and not self.pinned and now >= self.hold_until:
                # fly back to the mouse
                self.fly_from, self.fly_to = QPointF(self.pos), None
                self._return_t0 = now
                return True
            return k < 1
        mouse = QPointF(QCursor.pos()) + OFFSET
        if self._return_t0 and now - self._return_t0 < RETURN_S:
            k = (now - self._return_t0) / RETURN_S
            k = 1 - (1 - k) ** 2
            self.pos = self.fly_from * (1 - k) + mouse * k
            return True
        d = mouse - self.pos
        if abs(d.x()) < 0.5 and abs(d.y()) < 0.5:
            self.pos = mouse
            return False
        k = 1 - 0.45 ** (dt / 0.016)                       # same feel at any frame rate
        self.pos = self.pos * (1 - k) + mouse * k
        return True

    def _repaint(self, now: float) -> bool:
        """Redraw the cursor window only when it looks different. True while its picture is animated."""
        animated = self._state in self.NEEDED
        key = (self._state, round(self.level, 2) if self._state in ("speaking", "listening") else 0)
        if (animated or key != self._painted) and now - self._painted_t >= 0.015:
            self._painted, self._painted_t = key, now
            self.win.update()
        return animated or self._state == "speaking"

    def _tick_caption(self, now: float, dt: float) -> bool:
        cap, was = self.cap, self.cap.opacity
        if now > self.cap_until:
            cap.opacity -= dt / 0.2
            if cap.opacity <= 0:
                self.hide_caption()
                return False
        elif cap.opacity < 1:
            cap.opacity = min(1.0, cap.opacity + dt / 0.12)
        if cap.opacity != was:
            cap.update()
        self._place_caption()
        return cap.opacity != was

    def _place_caption(self):
        key = (int(self.pos.x()), int(self.pos.y()), self.cap.width(), self.cap.height())
        if key == self._cap_key and self.cap.isVisible():
            return
        self._cap_key = key
        scr = QGuiApplication.screenAt(self.pos.toPoint()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        x, y = self.pos.x() + 14, self.pos.y() + 40
        w, h = self.cap.width(), self.cap.height()
        if x + w > g.right() - 8:
            x = self.pos.x() - w - 10
        if y + h > g.bottom() - 8:
            y = self.pos.y() - h - 12
        x = max(g.left() + 8, min(x, g.right() - w - 8))
        y = max(g.top() + 8, y)
        self.cap.move(int(x), int(y))
