"""Screen capture -> downscaled JPEG plus the mapping back to physical pixels."""
from __future__ import annotations

import base64
import io
import math
import time
from dataclasses import dataclass, field

import mss
from PIL import Image

from . import winutil

MAX_PIXELS = 1_150_000  # Claude vision sweet spot (~1.15 MP); bigger gets downscaled server-side anyway


@dataclass
class Shot:
    jpeg: bytes
    img_w: int
    img_h: int
    phys_left: int
    phys_top: int
    phys_w: int
    phys_h: int
    device: str = ""
    taken_at: float = field(default_factory=time.time)
    thumb_png: bytes = b""
    full: Image.Image | None = None   # downscaled image kept for zoom-in refinement

    def b64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    def to_phys(self, x: float, y: float) -> tuple[float, float]:
        sx = self.phys_w / self.img_w
        sy = self.phys_h / self.img_h
        return self.phys_left + x * sx, self.phys_top + y * sy

    def from_phys(self, px: float, py: float) -> tuple[float, float]:
        return (px - self.phys_left) * self.img_w / self.phys_w, (py - self.phys_top) * self.img_h / self.phys_h

    @property
    def scale(self) -> float:
        return self.phys_w / self.img_w


def target_size(w: int, h: int, max_edge: int) -> tuple[int, int]:
    s = min(1.0, max_edge / max(w, h), math.sqrt(MAX_PIXELS / (w * h)))
    return max(1, round(w * s)), max(1, round(h * s))


def grab(left: int, top: int, width: int, height: int, max_edge: int = 1568, device: str = "") -> Shot:
    if width < 8 or height < 8:
        raise ValueError("The selected area is too small.")
    with mss.mss() as sct:
        raw = sct.grab({"left": left, "top": top, "width": width, "height": height})
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    if img.getextrema() == ((0, 0), (0, 0), (0, 0)):
        # Black frame: locked screen, secure desktop (UAC) or DRM-protected video.
        raise RuntimeError("The screenshot came back black (locked screen, a UAC prompt or protected video?).")
    tw, th = target_size(img.width, img.height, max_edge)
    if (tw, th) != img.size:
        img = img.resize((tw, th), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88, optimize=True)
    thumb = img.copy()
    thumb.thumbnail((400, 220))
    tb = io.BytesIO()
    thumb.save(tb, "PNG")
    return Shot(buf.getvalue(), tw, th, left, top, width, height, device, thumb_png=tb.getvalue(), full=img)


def grab_monitor_under_cursor(max_edge: int = 1568) -> Shot:
    x, y = winutil.cursor_pos()
    m = winutil.monitor_at(x, y)
    return grab(m["left"], m["top"], m["width"], m["height"], max_edge, m["device"])


