"""Second look for precise pointing: when UI Automation can't find the element, send a full-resolution
crop around Claude's guess to a quick one-shot Haiku call and ask for the exact center.

The user is waiting for the pointer meanwhile, and Claude's own guess is usually close: so this gets a short
deadline, and is skipped when Claude can't be reached anyway."""
from __future__ import annotations

import base64
import io
import logging
import queue
import re
import threading
import time

from . import screen
from .claude_client import _Proc, _workdir, clean_env, lean_args
from .net import GOOD, OFFLINE, SLOW, health

log = logging.getLogger(__name__)
CROP = 520
TIMEOUT = {GOOD: 7.0, SLOW: 5.0}    # on a slow connection the rough spot now beats the exact one much later
SPARE_S = 180                       # an unused prewarmed process goes away (it holds ~170 MB)
SYSTEM = "You find UI elements in screenshots. Reply with only the requested coordinates."

_lock = threading.Lock()
_spare: "_Call | None" = None


class _Call:
    """One haiku process for one question."""

    def __init__(self, claude: str):
        self.claude = claude
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        args = lean_args(claude, "haiku") + ["--system-prompt", SYSTEM, "--tools", ""]
        self.proc = _Proc(args, _workdir(), clean_env(), lambda _p, kind, data: self.events.put((kind, data)))

    def ask(self, content: list, timeout: float) -> str | None:
        """The answer, or None on a timeout or error."""
        end = time.monotonic() + timeout
        self.proc.send({"type": "user", "message": {"role": "user", "content": content}})
        while True:
            try:
                kind, data = self.events.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                log.info("refine: no answer within %.0fs", timeout)
                return None
            if kind == "result":
                return None if data.get("is_error") else str(data.get("result", ""))
            if kind == "exit":
                log.warning("refine: claude exited (%s) %s", data, " ".join(self.proc.stderr[-2:]))
                return None


def prewarm(claude: str) -> None:
    """Have a process ready for the next refine() (e.g. when a guide starts). Sends nothing. ~10 ms."""
    global _spare
    with _lock:
        if not claude or (_spare and _spare.claude == claude and _spare.proc.alive):
            return
        try:
            call = _spare = _Call(claude)
        except OSError as e:
            log.warning("refine: couldn't start claude: %s", e)
            return
    t = threading.Timer(SPARE_S, _expire, (call,))
    t.daemon = True
    t.start()


def _expire(call: _Call) -> None:
    global _spare
    with _lock:
        if _spare is not call:
            return
        _spare = None
    call.proc.close()


def _take(claude: str) -> _Call:
    global _spare
    with _lock:
        call, _spare = _spare, None
    if call and call.claude == claude and call.proc.alive:
        return call
    if call:
        call.proc.close()
    return _Call(claude)


def close() -> None:
    """Quitting: stop the spare."""
    with _lock:
        call = _spare
    if call:
        _expire(call)


def _encode(img) -> tuple[str, bytes]:
    """PNG or JPEG, whichever is smaller (flat UI vs. photos): this may go over a slow connection."""
    png, jpg = io.BytesIO(), io.BytesIO()
    img.save(png, "PNG")
    img.convert("RGB").save(jpg, "JPEG", quality=90)
    if png.tell() <= jpg.tell():
        return "image/png", png.getvalue()
    return "image/jpeg", jpg.getvalue()


def refine(claude: str, px: float, py: float, text: str, label: str, bounds: tuple, timeout: float | None = None):
    """Returns refined physical (x, y) or None. bounds = (left, top, width, height) of the screen.
    timeout=None: depends on how good the connection is right now."""
    if timeout is None:
        state = health.service_state("claude")
        if state == OFFLINE:
            return None
        timeout = TIMEOUT[state]
    bl, bt, bw, bh = bounds
    left = int(max(bl, min(px - CROP / 2, bl + bw - CROP)))
    top = int(max(bt, min(py - CROP / 2, bt + bh - CROP)))
    w, h = int(min(CROP, bw)), int(min(CROP, bh))
    call = None
    try:
        t0 = time.monotonic()
        media, img = _encode(screen.grab_rect(left, top, w, h))
        what = f'the UI element labelled "{text}"' if text else f"the {label or 'target'}"
        q = (f"This is a {w}x{h} px crop of a screen. Find {what}"
             f"{' (' + label + ')' if text and label else ''}. Reply with ONLY its center as x,y in this crop's "
             f"pixels, like 231,118. If it is not in the crop, reply none.")
        call = _take(claude)
        result = call.ask([{"type": "image", "source": {"type": "base64", "media_type": media,
                                                        "data": base64.b64encode(img).decode()}},
                           {"type": "text", "text": q}], timeout)
        if result is None:
            return None
        m = re.search(r"(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", result)
        if not m or "none" in result.lower()[:10]:
            log.info("refine: no answer (%r)", result[:80])
            return None
        x, y = float(m.group(1)), float(m.group(2))
        if not (0 <= x <= w and 0 <= y <= h):
            return None
        log.info("refine: %s -> %.0f,%.0f in crop (%.1fs)", text or label, x, y, time.monotonic() - t0)
        return left + x, top + y
    except Exception as e:  # noqa: BLE001
        log.warning("refine failed: %s", e)
        return None
    finally:
        if call:
            call.proc.close(0.3)
            prewarm(claude)         # a guide usually needs another one soon
