"""Guide mode: decide when the user has done the current step (pure logic, unit-tested).

Inputs: the armed step (action + target box in physical px), mouse/keyboard events, time.
Outputs: "hit" (step done -> hide its highlight, wait for the screen to settle, continue),
"off" (clicked something else -> wait for settle, then re-plan only if the screen changed),
"nudge" (idle for a while), "expire" (give up quietly).
Plus Settler: decides when the screen stopped changing, from small frame diffs.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np

NUDGE_AFTER = 180.0
EXPIRE_AFTER = 600.0
DOUBLE_CLICK_S = 0.55
PRINTABLE = set(range(0x30, 0x5B)) | set(range(0x60, 0x70)) | {0x20} | set(range(0xBA, 0xC1)) | set(range(0xDB, 0xE0))
MOD_VKS = {"ctrl": {0xA2, 0xA3, 0x11}, "alt": {0xA4, 0xA5, 0x12}, "shift": {0xA0, 0xA1, 0x10},
           "win": {0x5B, 0x5C}}
NAMED = {"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08,
         "delete": 0x2E, "del": 0x2E, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24,
         "end": 0x23, "pageup": 0x21, "pagedown": 0x22}
for _i in range(1, 13):
    NAMED[f"f{_i}"] = 0x70 + _i - 1


def parse_keys(keys: str):
    """'ctrl+shift+s' -> (set of required modifier groups, main vk)."""
    mods, main = [], None
    for p in [x.strip().lower() for x in str(keys).replace(" ", "").split("+") if x.strip()]:
        if p in ("control",):
            p = "ctrl"
        if p in MOD_VKS:
            mods.append(p)
        elif p in NAMED:
            main = NAMED[p]
        elif len(p) == 1:
            main = ord(p.upper()) if p.isalnum() else {"-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF}.get(p)
    return mods, main


@dataclass
class Target:
    left: float
    top: float
    right: float
    bottom: float
    snapped: bool = False

    def contains(self, x: float, y: float) -> bool:
        w, h = self.right - self.left, self.bottom - self.top
        if self.snapped:
            pad = max(12.0, 0.25 * min(w, h))
            return self.left - pad <= x <= self.right + pad and self.top - pad <= y <= self.bottom + pad
        cx, cy = (self.left + self.right) / 2, (self.top + self.bottom) / 2
        r = max(45.0, max(w, h) / 2 + 12)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


class StepWatch:
    def __init__(self):
        self.armed = False
        self.action = "click"
        self.target: Target | None = None
        self.keys = ""
        self.t_armed = 0.0
        self.last_activity = 0.0
        self.nudged = False
        self._last_down = (0.0, -1e9, -1e9)
        self._typed = 0
        self._mods_down: set[int] = set()
        self._drag_start = None

    def arm(self, action: str, target: Target | None, keys: str = "", now: float | None = None):
        now = time.monotonic() if now is None else now
        self.armed = True
        self.action = (action or "click").lower()
        self.target = target
        self.keys = keys
        self.t_armed = self.last_activity = now
        self.nudged = False
        self._typed = 0
        self._last_down = (0.0, -1e9, -1e9)
        self._drag_start = None

    def disarm(self):
        self.armed = False

    def needs_mouse(self) -> bool:
        return self.armed and self.action != "key"

    def needs_keys(self) -> bool:
        return self.armed and self.action in ("type", "key")

    # ---------------------------------------------------------------- events
    def on_mouse(self, kind: str, x: float, y: float, now: float | None = None) -> str | None:
        if not self.armed:
            return None
        now = time.monotonic() if now is None else now
        self.last_activity = now
        inside = self.target.contains(x, y) if self.target else False
        a = self.action
        if a == "click":
            if kind == "ldown":
                return self._fire("hit" if inside else "off")
            if kind == "rdown" and not inside:
                return self._fire("off")
        elif a == "double_click":
            if kind == "ldown":
                t, px, py = self._last_down
                self._last_down = (now, x, y)
                if inside and now - t <= DOUBLE_CLICK_S and abs(px - x) < 12 and abs(py - y) < 12:
                    return self._fire("hit")
                if not inside:
                    return self._fire("off")
        elif a == "right_click":
            if kind == "rdown":
                return self._fire("hit" if inside else "off")
            if kind == "ldown" and not inside:
                return self._fire("off")
        elif a == "drag":
            if kind == "ldown":
                self._drag_start = (x, y)
            elif kind == "lup" and self._drag_start:
                sx, sy = self._drag_start
                self._drag_start = None
                if ((x - sx) ** 2 + (y - sy) ** 2) ** 0.5 >= 30:
                    return self._fire("hit")
        elif a == "scroll":
            if kind == "wheel":
                return self._fire("hit")
        elif a == "type":
            if kind == "ldown" and self._typed > 0 and not inside:
                return self._fire("hit")     # typed, then clicked on (e.g. a Search button)
        elif a == "look":
            if kind == "ldown":
                return self._fire("off")
        return None

    def on_key(self, vk: int, down: bool, now: float | None = None) -> str | None:
        if not self.armed:
            return None
        now = time.monotonic() if now is None else now
        self.last_activity = now
        is_mod = any(vk in s for s in MOD_VKS.values())
        if is_mod:
            (self._mods_down.add if down else self._mods_down.discard)(vk)
            return None
        if not down:
            return None
        if self.action == "type":
            if vk in PRINTABLE or vk == 0x08:
                self._typed += 1
            elif vk in (0x0D, 0x09) and self._typed > 0:
                return self._fire("hit")
        elif self.action == "key":
            mods, main = parse_keys(self.keys)
            if main is not None and vk == main and all(self._mods_down & MOD_VKS[m] for m in mods):
                return self._fire("hit")
        return None

    def tick(self, now: float | None = None) -> str | None:
        if not self.armed:
            return None
        now = time.monotonic() if now is None else now
        idle = now - self.last_activity
        if idle >= EXPIRE_AFTER:
            return self._fire("expire")
        if idle >= NUDGE_AFTER and not self.nudged:
            self.nudged = True
            return "nudge"
        return None

    def _fire(self, what: str) -> str:
        if what in ("hit", "expire"):
            self.armed = False
        return what


class Settler:
    """Screen settled = 2 consecutive small frames differing < threshold, after min_s; give up at max_s."""

    def __init__(self, min_s=0.3, max_s=4.0, thresh=0.005):
        self.min_s, self.max_s, self.thresh = min_s, max_s, thresh
        self.t0 = 0.0
        self.prev: np.ndarray | None = None
        self.calm = 0
        self.baseline: np.ndarray | None = None

    def start(self, baseline: np.ndarray | None = None, now: float | None = None):
        self.t0 = time.monotonic() if now is None else now
        self.prev = None
        self.calm = 0
        self.baseline = baseline

    def feed(self, frame: np.ndarray, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.prev is not None:
            self.calm = self.calm + 1 if diff_fraction(self.prev, frame) < self.thresh else 0
        self.prev = frame
        el = now - self.t0
        return (el >= self.min_s and self.calm >= 2) or el >= self.max_s

    def changed_since_baseline(self, frame: np.ndarray, thresh: float = 0.02) -> bool:
        if self.baseline is None:
            return True
        return diff_fraction(self.baseline, frame) >= thresh


def diff_fraction(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 1.0
    return float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16)) > 18))


def small_gray(bgra: bytes, w: int, h: int, step: int = 8) -> np.ndarray:
    arr = np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4)[::step, ::step, :3]
    return (arr.mean(axis=2)).astype(np.uint8)


_COMMANDS = {
    "next": ["next", "done", "did it", "ok next", "okay next", "continue", "go on", "הבא", "המשך", "סיימתי", "עשיתי"],
    "skip": ["skip", "skip it", "skip this", "דלג", "תדלג"],
    "back": ["back", "go back", "previous", "חזור", "תחזור", "אחורה"],
    "repeat": ["repeat", "again", "say again", "what", "שוב", "תחזור על זה", "עוד פעם"],
    "stop": ["stop", "cancel", "quit", "never mind", "nevermind", "עצור", "תעצור", "בטל", "די"],
}


def voice_command(text: str) -> str | None:
    """Short utterances like 'next' / 'הבא' during a guide. None if it's a real question."""
    t = text.strip().lower().strip(".!?,،")
    if len(t.split()) > 3:
        return None
    for cmd, words in _COMMANDS.items():
        if t in words:
            return cmd
    return None
