"""Screen capture -> downscaled JPEG plus the mapping back to physical pixels."""
from __future__ import annotations

import base64
import io
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from PIL import Image

from . import screen, winutil
from .net import GOOD, health
from .plat import IS_LINUX

MAX_PIXELS = 1_150_000  # Claude vision sweet spot (~1.15 MP); bigger gets downscaled server-side anyway
SECOND_EDGE = 1024      # longest side for monitors the cursor isn't on
JPEG_GOOD, JPEG_SLOW = 88, 65       # 65 is ~35% smaller on a screen full of text, which stays readable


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


def _shrink(img: Image.Image, size: tuple[int, int], parts: int = 4) -> Image.Image:
    """img.resize(size, LANCZOS) with the work spread over a few threads (same picture, 2-3x faster)."""
    if img.width * img.height < 1_000_000:
        return img.resize(size, Image.LANCZOS)
    tw, th = size
    rows = [round(i * th / parts) for i in range(parts + 1)]

    def strip(y0: int, y1: int) -> Image.Image:
        box = (0, y0 * img.height / th, img.width, y1 * img.height / th)
        return img.resize((tw, y1 - y0), Image.LANCZOS, box=box)

    out = Image.new(img.mode, size)
    with ThreadPoolExecutor(parts) as ex:
        for y0, part in zip(rows, ex.map(strip, rows, rows[1:])):
            out.paste(part, (0, y0))
    return out


def grab(left: int, top: int, width: int, height: int, max_edge: int = 1568, device: str = "") -> Shot:
    """Screenshot of a rectangle. On a bad connection the JPEG is smaller, but never the picture's size in
    pixels, so Claude points just as precisely."""
    if width < 8 or height < 8:
        raise ValueError("The selected area is too small.")
    img = screen.grab_rect(left, top, width, height)
    tw, th = target_size(img.width, img.height, max_edge)
    if (tw, th) != img.size:
        img = _shrink(img, (tw, th))
    if img.getextrema() == ((0, 0), (0, 0), (0, 0)):
        # Black frame: locked screen, secure desktop (UAC) or DRM-protected video.
        raise RuntimeError("The screenshot came back black (locked screen, a UAC prompt or protected video?).")
    buf = io.BytesIO()
    if health.state() == GOOD:
        img.save(buf, "JPEG", quality=JPEG_GOOD)
    else:
        img.save(buf, "JPEG", quality=JPEG_SLOW, optimize=True)     # optimize: a few ms for a few % less
    return Shot(buf.getvalue(), tw, th, left, top, width, height, device)


def can_capture_off_gui() -> bool:
    """May capture_screens() run on a worker thread? Not on Linux: there Buddy first has to hide its own
    windows, which only the GUI thread can do."""
    return not IS_LINUX


def capture_screens(max_edge: int) -> tuple[list[dict], dict[int, Shot]]:
    """Up to three monitors, the one with the cursor first: (what to tell Claude about them, {number: shot})."""
    cx, cy = winutil.cursor_pos()
    mons = winutil.monitors()
    mons.sort(key=lambda m: 0 if (m["left"] <= cx < m["left"] + m["width"] and
                                  m["top"] <= cy < m["top"] + m["height"]) else 1)
    infos, shots = [], {}
    for i, m in enumerate(mons[:3], 1):
        sh = grab(m["left"], m["top"], m["width"], m["height"], max_edge if i == 1 else SECOND_EDGE, m["device"])
        shots[i] = sh
        cur = None
        if i == 1:
            ix, iy = sh.from_phys(cx, cy)
            cur = (int(ix), int(iy))
        infos.append({"n": i, "w": sh.img_w, "h": sh.img_h, "primary": i == 1, "cursor": cur})
    return infos, shots


def grab_monitor_under_cursor(max_edge: int = 1568) -> Shot:
    x, y = winutil.cursor_pos()
    m = winutil.monitor_at(x, y)
    return grab(m["left"], m["top"], m["width"], m["height"], max_edge, m["device"])
