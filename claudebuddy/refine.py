"""Second look for precise pointing: when UI Automation can't find the element, send a full-resolution
crop around Claude's guess to a quick one-shot Haiku call and ask for the exact center."""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import subprocess

from . import screen
from .plat import popen_flags
from .claude_client import _workdir, clean_env

log = logging.getLogger(__name__)
CROP = 520


def refine(claude: str, px: float, py: float, text: str, label: str, bounds: tuple, timeout: float = 12):
    """Returns refined physical (x, y) or None. bounds = (left, top, width, height) of the screen."""
    bl, bt, bw, bh = bounds
    left = int(max(bl, min(px - CROP / 2, bl + bw - CROP)))
    top = int(max(bt, min(py - CROP / 2, bt + bh - CROP)))
    w, h = int(min(CROP, bw)), int(min(CROP, bh))
    img = screen.grab_rect(left, top, w, h)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    what = f'the UI element labelled "{text}"' if text else f"the {label or 'target'}"
    q = (f"This is a {w}x{h} px crop of a screen. Find {what}"
         f"{' (' + label + ')' if text and label else ''}. Reply with ONLY its center as x,y in this crop's "
         f"pixels, like 231,118. If it is not in the crop, reply none.")
    msg = {"type": "user", "message": {"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(buf.getvalue()).decode()}},
        {"type": "text", "text": q}]}}
    try:
        p = subprocess.run(
            [claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--no-session-persistence", "--model", "haiku", "--tools", ""],
            input=(json.dumps(msg) + "\n").encode("utf-8"), capture_output=True, timeout=timeout,
            cwd=_workdir(), env=clean_env(), **popen_flags())
        result = ""
        for line in p.stdout.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "result":
                result = str(ev.get("result", ""))
        m = re.search(r"(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", result)
        if not m or "none" in result.lower()[:10]:
            log.info("refine: no answer (%r)", result[:80])
            return None
        x, y = float(m.group(1)), float(m.group(2))
        if not (0 <= x <= w and 0 <= y <= h):
            return None
        log.info("refine: %s -> %.0f,%.0f in crop", text or label, x, y)
        return left + x, top + y
    except Exception as e:  # noqa: BLE001
        log.warning("refine failed: %s", e)
        return None
