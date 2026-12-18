"""Parse drawing instructions out of Claude's answer. Pure functions (unit tested)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

DRAW_RE = re.compile(r"<draw>(.*?)(?:</draw>|$)", re.S | re.I)
POINT_RE = re.compile(r"\[POINT:\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*(?::\s*([^\]]*))?\]", re.I)
TYPES = {"point", "box", "circle", "arrow", "text"}
MAX_ITEMS = 12


@dataclass
class Annotation:
    type: str
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    x2: float = 0.0          # arrow head (x, y is the tail)
    y2: float = 0.0
    label: str = ""
    text: str = ""           # visible text on the target element, used for snapping
    step: int = 0

    def anchor(self) -> tuple[float, float]:
        if self.type == "box":
            return self.x + self.w / 2, self.y + self.h / 2
        if self.type == "arrow":
            return self.x2, self.y2
        return self.x, self.y


def visible_text(raw: str) -> str:
    """What to show in the chat: the answer without the <draw> block or [POINT] tags."""
    i = raw.lower().find("<draw")
    if i != -1:
        raw = raw[:i]
    else:
        # hide a half-streamed "<dr" at the very end
        m = re.search(r"<d?r?a?w?$", raw[-5:], re.I)
        if m and m.group(0):
            raw = raw[: len(raw) - len(m.group(0))]
    raw = POINT_RE.sub(lambda m: (m.group(3) or "").split(":")[0].strip(), raw)
    return raw.rstrip()


def speakable(md: str) -> str:
    t = re.sub(r"```.*?```", " (code shown in the window) ", md, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[#*_>|~]+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _num(v, default=0.0) -> float:
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _loads_lenient(s: str):
    s = s.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    s2 = re.sub(r",\s*([\]}])", r"\1", s)            # trailing commas
    try:
        return json.loads(s2)
    except json.JSONDecodeError:
        pass
    # salvage complete objects from a truncated array
    out = []
    for m in re.finditer(r"\{[^{}]*\}", s2):
        try:
            out.append(json.loads(m.group(0)))
        except json.JSONDecodeError:
            continue
    return out


def parse(raw: str, img_w: int, img_h: int) -> list[Annotation]:
    items: list[Annotation] = []
    m = DRAW_RE.search(raw)
    if m:
        data = _loads_lenient(m.group(1))
        if isinstance(data, dict):
            data = data.get("items") or data.get("annotations") or [data]
        if isinstance(data, list):
            for d in data:
                if isinstance(d, dict):
                    a = _from_dict(d)
                    if a:
                        items.append(a)
    for pm in POINT_RE.finditer(raw):
        lab = (pm.group(3) or "").strip()
        if lab.lower() == "none":
            continue
        items.append(Annotation("point", _num(pm.group(1)), _num(pm.group(2)), label=lab.split(":")[0].strip()))
    cleaned = []
    for a in items[:MAX_ITEMS]:
        a = _clamp(a, img_w, img_h)
        if a:
            cleaned.append(a)
    for i, a in enumerate(cleaned, 1):
        if not a.step:
            a.step = i
    return cleaned


def _from_dict(d: dict) -> Annotation | None:
    t = str(d.get("type", "point")).lower().strip()
    t = {"pointer": "point", "click": "point", "rect": "box", "rectangle": "box", "highlight": "box",
         "ellipse": "circle", "label": "text", "note": "text"}.get(t, t)
    if t not in TYPES:
        return None
    a = Annotation(t, label=str(d.get("label", "") or "")[:120], text=str(d.get("text", "") or "")[:120])
    a.step = int(_num(d.get("step"), 0))
    if t == "arrow":
        a.x, a.y = _num(d.get("x1", d.get("from_x", d.get("x")))), _num(d.get("y1", d.get("from_y", d.get("y"))))
        a.x2, a.y2 = _num(d.get("x2", d.get("to_x"))), _num(d.get("y2", d.get("to_y")))
    elif t == "box":
        a.x, a.y = _num(d.get("x")), _num(d.get("y"))
        a.w, a.h = _num(d.get("w", d.get("width"))), _num(d.get("h", d.get("height")))
        if "x2" in d and "y2" in d and not a.w:
            a.w, a.h = _num(d["x2"]) - a.x, _num(d["y2"]) - a.y
    elif t == "circle":
        a.x, a.y = _num(d.get("x")), _num(d.get("y"))
        r = _num(d.get("r", d.get("radius")), 0)
        a.w = a.h = r * 2 if r else _num(d.get("w", 60), 60)
    else:
        a.x, a.y = _num(d.get("x")), _num(d.get("y"))
    return a


def _clamp(a: Annotation, w: int, h: int) -> Annotation | None:
    def inside(x, y, slack=0.05):
        return -w * slack <= x <= w * (1 + slack) and -h * slack <= y <= h * (1 + slack)

    if a.type == "box":
        if a.w < 0:
            a.x, a.w = a.x + a.w, -a.w
        if a.h < 0:
            a.y, a.h = a.y + a.h, -a.h
        if a.w < 2 or a.h < 2 or not inside(a.x, a.y) or not inside(a.x + a.w, a.y + a.h):
            return None
    elif a.type == "arrow":
        if not inside(a.x2, a.y2):
            return None
        if not inside(a.x, a.y) or (abs(a.x - a.x2) < 4 and abs(a.y - a.y2) < 4):
            # bad tail: synthesize one coming from the upper-left / toward center
            a.x, a.y = a.x2 + (-90 if a.x2 > w / 2 else 90), a.y2 + (-70 if a.y2 > h / 2 else 70)
    else:
        if not inside(a.x, a.y):
            return None
    a.x, a.x2 = min(max(a.x, 0), w - 1), min(max(a.x2, 0), w - 1)
    a.y, a.y2 = min(max(a.y, 0), h - 1), min(max(a.y2, 0), h - 1)
    if a.type == "box":
        a.w, a.h = min(a.w, w - a.x), min(a.h, h - a.y)
    return a
