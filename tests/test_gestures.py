import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy.gestures import DoubleTap, ShakeDetector, TakeoverDetector  # noqa: E402


def trace(points, dt=0.008):
    """Linear interpolation between waypoints, one sample every dt seconds at ~speed px/ms."""
    out, t = [], 0.0
    for (x0, y0, ms), (x1, y1, _) in zip(points, points[1:]):
        n = max(1, int(ms / 1000 / dt))
        for i in range(n):
            out.append((x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n, t))
            t += dt
    out.append((points[-1][0], points[-1][1], t))
    return out


def run(det, pts):
    return any(det.feed(x, y, t) for x, y, t in pts)


class ShakeTests(unittest.TestCase):
    def test_horizontal_shake_fires(self):
        pts = trace([(500, 500, 90), (650, 505, 90), (500, 498, 90), (650, 502, 90), (500, 500, 90),
                     (650, 500, 90), (500, 500, 0)])
        self.assertTrue(run(ShakeDetector(), pts))

    def test_vertical_shake_fires(self):
        pts = trace([(500, 300, 90), (505, 450, 90), (498, 300, 90), (502, 450, 90), (500, 300, 90),
                     (500, 450, 90), (500, 300, 0)])
        self.assertTrue(run(ShakeDetector(), pts))

    def test_normal_fast_move_does_not_fire(self):
        pts = trace([(100, 100, 200), (1800, 900, 150), (1750, 880, 0)])
        self.assertFalse(run(ShakeDetector(), pts))

    def test_slow_back_and_forth_does_not_fire(self):
        pts = trace([(500, 500, 900), (650, 500, 900), (500, 500, 900), (650, 500, 900), (500, 500, 900),
                     (650, 500, 0)])
        self.assertFalse(run(ShakeDetector(), pts))

    def test_small_jitter_does_not_fire(self):
        pts = trace([(500, 500, 40), (520, 500, 40), (500, 500, 40), (520, 500, 40), (500, 500, 40),
                     (520, 500, 40), (500, 500, 40), (520, 500, 0)])
        self.assertFalse(run(ShakeDetector(), pts))

    def test_drag_is_ignored(self):
        d = ShakeDetector()
        d.button_down = True
        pts = trace([(500, 500, 90), (650, 500, 90), (500, 500, 90), (650, 500, 90), (500, 500, 90),
                     (650, 500, 0)])
        self.assertFalse(run(d, pts))

    def test_two_reversals_not_enough(self):
        pts = trace([(500, 500, 90), (650, 500, 90), (500, 500, 90), (650, 500, 0)])
        self.assertFalse(run(ShakeDetector(), pts))

    def test_cooldown(self):
        d = ShakeDetector()
        legs = [(500, 500, 80), (650, 500, 80)] * 6 + [(500, 500, 0)]
        fired = [d.feed(x, y, t) for x, y, t in trace(legs)]
        self.assertEqual(sum(fired), 1)

    def test_sensitivity_levels(self):
        pts = trace([(500, 500, 40), (545, 500, 40), (500, 500, 40), (545, 500, 40), (500, 500, 40),
                     (545, 500, 0)])
        easy, hard = ShakeDetector(), ShakeDetector()
        easy.set_sensitivity(5)
        hard.set_sensitivity(1)
        self.assertTrue(run(easy, pts))
        self.assertFalse(run(hard, pts))


class TakeoverTests(unittest.TestCase):
    def test_injected_moves_ignored_real_move_triggers(self):
        d = TakeoverDetector()
        d.arm(True)
        self.assertFalse(d.mouse(100, 100, injected=True))
        self.assertFalse(d.mouse(900, 900, injected=True))
        self.assertFalse(d.mouse(900, 900, injected=False))
        self.assertFalse(d.mouse(910, 905, injected=False))
        self.assertTrue(d.mouse(940, 905, injected=False))
        self.assertFalse(d.active)

    def test_not_armed(self):
        d = TakeoverDetector()
        self.assertFalse(d.mouse(0, 0, False))
        self.assertFalse(d.click_or_key(False))

    def test_real_key(self):
        d = TakeoverDetector()
        d.arm(True)
        self.assertFalse(d.click_or_key(True))
        self.assertTrue(d.click_or_key(False))


class DoubleTapTests(unittest.TestCase):
    def test_double(self):
        d = DoubleTap(0.6)
        self.assertFalse(d.press(1.0))
        self.assertTrue(d.press(1.4))
        self.assertFalse(d.press(1.5))
        self.assertFalse(d.press(3.0))


if __name__ == "__main__":
    unittest.main()
