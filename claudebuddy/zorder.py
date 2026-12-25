"""One place that decides which of Buddy's always-on-top windows covers which.

Bottom to top: guide/task bars, the sketch tab, the on-screen drawings, the buddy cursor, captions.
Windows asks for "raise me" through request(); the whole stack is re-applied in order (so a caption that
follows the mouse is never hidden under a drawing), and refreshed every so often while any of them is
visible, so other always-on-top apps (taskbar, Task Manager, games' overlays) don't end up above Buddy.
"""
from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QTimer

from . import winutil

log = logging.getLogger(__name__)

BARS, SKETCH, DRAWINGS, CURSOR, CAPTION = 10, 20, 30, 40, 50

_layers: list[tuple[int, int, object]] = []       # (rank, seq, getter -> widget or list of widgets)
_seq = 0
_pending = False
_timer: QTimer | None = None


def register(rank: int, getter) -> None:
    """getter() returns the widget(s) for this layer (called each time, so lists can change)."""
    global _seq, _timer
    _seq += 1
    _layers.append((rank, _seq, getter))
    _layers.sort(key=lambda x: (x[0], x[1]))
    if _timer is None:
        _timer = QTimer()                    # runs only while something is on screen (see restack)
        _timer.setInterval(1500)
        _timer.timeout.connect(restack)


def _visible() -> list:
    out = []
    for _r, _s, get in _layers:
        try:
            ws = get()
        except Exception:  # noqa: BLE001
            continue
        if ws is None:
            continue
        for w in (ws if isinstance(ws, (list, tuple)) else [ws]):
            try:
                if w is not None and w.isVisible():
                    out.append(w)
            except RuntimeError:         # deleted
                continue
    return out


def restack() -> None:
    global _pending
    _pending = False
    ws = _visible()
    if _timer is not None and bool(ws) != _timer.isActive():
        _timer.start() if ws else _timer.stop()
    if not ws:
        return
    try:
        if sys.platform == "win32":
            winutil.stack_on_top([int(w.winId()) for w in ws])
            return
    except Exception as e:  # noqa: BLE001
        log.debug("native restack failed: %s", e)
    for w in ws:
        w.raise_()


def request() -> None:
    """Ask for a restack soon (several requests in one moment become one)."""
    global _pending
    if not _pending:
        _pending = True
        QTimer.singleShot(0, restack)
