"""Pure gesture detectors (unit-tested): mouse shake, user take-over while Buddy drives, Esc pressed twice.

They run inside the low-level hook callbacks, so they only do a little arithmetic per event.
"""
from __future__ import annotations

from collections import deque


class ShakeDetector:
    """A shake = several quick direction reversals with big enough swings.

    Fed with raw mouse positions (physical px) and times (seconds). Ignores moves while a button is held
    (dragging). Horizontal or vertical shakes both count.
    """

    def __init__(self, reversals: int = 4, window: float = 0.7, min_swing: float = 60, min_speed: float = 1.2,
                 cooldown: float = 1.0):
        self.reversals = reversals
        self.window = window
        self.min_swing = min_swing
        self.min_speed = min_speed          # px per ms, averaged over the gesture
        self.cooldown = cooldown
        self.enabled = True
        self.button_down = False
        self._axes = {0: _Axis(), 1: _Axis()}
        self._last_fire = -1e9
        self._path = deque()                # (t, x, y) for the speed check

    def set_sensitivity(self, level: int):
        """1 = needs a big shake ... 5 = triggers easily."""
        level = max(1, min(5, int(level)))
        self.min_swing = {1: 110, 2: 85, 3: 60, 4: 45, 5: 35}[level]
        self.reversals = {1: 5, 2: 5, 3: 4, 4: 4, 5: 3}[level]
        self.min_speed = {1: 1.8, 2: 1.5, 3: 1.2, 4: 1.0, 5: 0.8}[level]

    def feed(self, x: float, y: float, t: float) -> bool:
        if not self.enabled or self.button_down:
            self.reset()
            return False
        self._path.append((t, x, y))
        while self._path and t - self._path[0][0] > self.window:
            self._path.popleft()
        hit = False
        for ax, v in ((0, x), (1, y)):
            if self._axes[ax].feed(v, t, self.min_swing, self.window) >= self.reversals:
                hit = True
        if not hit or t - self._last_fire < self.cooldown:
            return False
        dist = 0.0
        pts = list(self._path)
        for (t0, x0, y0), (t1, x1, y1) in zip(pts, pts[1:]):
            dist += abs(x1 - x0) + abs(y1 - y0)
        span = max(1e-3, (pts[-1][0] - pts[0][0]) * 1000) if len(pts) > 1 else 1e9
        if dist / span < self.min_speed:
            return False
        self._last_fire = t
        self.reset()
        return True

    def reset(self):
        for a in self._axes.values():
            a.reset()
        self._path.clear()


class _Axis:
    """Counts direction reversals on one axis. Each leg between turns must be >= min_swing long."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.dir = 0            # 0 unknown, +1 / -1 current direction
        self.anchor = None      # where the current leg started (first leg only)
        self.peak = 0.0         # furthest point reached in the current direction
        self.turns = deque()    # times of reversals

    def feed(self, v: float, t: float, min_swing: float, window: float) -> int:
        while self.turns and t - self.turns[0] > window:
            self.turns.popleft()
        if self.anchor is None:
            self.anchor = v
            return 0
        if self.dir == 0:
            if abs(v - self.anchor) >= min_swing:
                self.dir = 1 if v > self.anchor else -1
                self.peak = v
            return len(self.turns)
        if (v - self.peak) * self.dir > 0:
            self.peak = v                                   # still going the same way
        elif abs(self.peak - v) >= min_swing:               # came back far enough: a reversal
            self.turns.append(t)
            self.dir = -self.dir
            self.peak = v
        return len(self.turns)


class TakeoverDetector:
    """While Buddy drives the PC, real (non-injected) input from the user means "let me" -> pause."""

    def __init__(self, move_px: float = 25):
        self.move_px = move_px
        self.active = False
        self._origin = None

    def arm(self, on: bool):
        self.active = on
        self._origin = None

    def mouse(self, x: float, y: float, injected: bool) -> bool:
        if not self.active or injected:
            self._origin = None if injected else self._origin
            return False
        if self._origin is None:
            self._origin = (x, y)
            return False
        if abs(x - self._origin[0]) + abs(y - self._origin[1]) >= self.move_px:
            self.active = False
            return True
        return False

    def click_or_key(self, injected: bool) -> bool:
        if self.active and not injected:
            self.active = False
            return True
        return False


class DoubleTap:
    """Two presses of the same key within `gap` seconds."""

    def __init__(self, gap: float = 0.6):
        self.gap = gap
        self._last = -1e9

    def press(self, t: float) -> bool:
        if t - self._last <= self.gap:
            self._last = -1e9
            return True
        self._last = t
        return False
