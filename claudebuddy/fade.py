"""Gentle fades for Buddy's windows, so nothing pops in or vanishes abruptly.

fade_out(w) fades a top-level window and then hides it (opacity is reset afterwards, so the next show()
is normal). Showing it again while it's fading cancels the fade. fade_in(w) shows it from transparent.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QTimer

OUT_MS = 190
IN_MS = 140


def _anim(w) -> QPropertyAnimation:
    a = getattr(w, "_fade_anim", None)
    if a is None:
        a = QPropertyAnimation(w, b"windowOpacity", w)
        a.setEasingCurve(QEasingCurve.InOutQuad)
        a.finished.connect(lambda: _finish(w, w._fade_token))      # connected once, for good
        w._fade_anim = a
        w._fade_token = 0
    return a


def _finish(w, tok: int):
    """A fade-out reached its end (or its time is up). Does nothing after a fade-in or a cancel."""
    if not fading(w) or w._fade_token != tok:
        return
    w._fading_out = False
    fn, w._fade_then = getattr(w, "_fade_then", None), None
    try:
        w._fade_anim.stop()
        w.hide()
        w.setWindowOpacity(1.0)
    except RuntimeError:             # the window was deleted meanwhile
        pass
    if fn:
        fn()


def fading(w) -> bool:
    return bool(getattr(w, "_fading_out", False))


def fade_out(w, ms: int = OUT_MS, then=None):
    """Fade `w` out, hide it, then call `then` (if given). Safe to call on a hidden window."""
    if not w.isVisible():
        if then:
            then()
        return
    if fading(w):
        if then:
            w._fade_then = then
        return
    a = _anim(w)
    a.stop()
    w._fade_token += 1
    tok = w._fade_token
    w._fading_out = True
    w._fade_then = then
    a.setDuration(ms)
    a.setStartValue(w.windowOpacity())
    a.setEndValue(0.0)
    a.start()
    # belt and braces: if the animation never finishes (window destroyed/hidden elsewhere), still finish
    QTimer.singleShot(ms + 400, lambda: _finish(w, tok))


def cancel(w):
    """Stop a running fade-out and make the window fully visible again (something new is being shown)."""
    if fading(w):
        _anim(w).stop()
        w._fade_token += 1
        w._fading_out = False
        w._fade_then = None
        w.setWindowOpacity(1.0)


def fade_in(w, ms: int = IN_MS, target: float = 1.0):
    cancel(w)
    a = _anim(w)
    a.stop()
    if not w.isVisible():
        w.setWindowOpacity(0.0)
        w.show()
    a.setDuration(ms)
    a.setStartValue(w.windowOpacity())
    a.setEndValue(target)
    a.start()
