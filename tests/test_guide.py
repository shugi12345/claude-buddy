import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy.hooks import PttMachine, parse_combo  # noqa: E402
from claudebuddy.stepwatch import Settler, StepWatch, Target, voice_command  # noqa: E402

BTN = Target(100, 100, 200, 130, snapped=True)


class Steps(unittest.TestCase):
    def test_click_hit_and_padding(self):
        w = StepWatch()
        w.arm("click", BTN, now=0)
        self.assertEqual(w.on_mouse("ldown", 205, 128, now=1), "hit")   # within padding
        self.assertFalse(w.armed)

    def test_click_off_target_keeps_armed(self):
        w = StepWatch()
        w.arm("click", BTN, now=0)
        self.assertEqual(w.on_mouse("ldown", 500, 500, now=1), "off")
        self.assertTrue(w.armed)
        self.assertEqual(w.on_mouse("ldown", 150, 115, now=2), "hit")

    def test_unsnapped_radius(self):
        w = StepWatch()
        w.arm("click", Target(300, 300, 300, 300), now=0)
        self.assertEqual(w.on_mouse("ldown", 330, 330, now=1), "hit")
        w.arm("click", Target(300, 300, 300, 300), now=0)
        self.assertEqual(w.on_mouse("ldown", 360, 360, now=1), "off")

    def test_double_click(self):
        w = StepWatch()
        w.arm("double_click", BTN, now=0)
        self.assertIsNone(w.on_mouse("ldown", 150, 115, now=1.0))
        self.assertEqual(w.on_mouse("ldown", 151, 116, now=1.3), "hit")

    def test_right_click_left_inside_ignored(self):
        w = StepWatch()
        w.arm("right_click", BTN, now=0)
        self.assertIsNone(w.on_mouse("ldown", 150, 115, now=1))
        self.assertEqual(w.on_mouse("rdown", 150, 115, now=2), "hit")

    def test_type_then_enter(self):
        w = StepWatch()
        w.arm("type", BTN, now=0)
        self.assertIsNone(w.on_key(0x0D, True, now=1))           # enter before typing: nothing
        for vk in (0x48, 0x49):
            w.on_key(vk, True, now=2)
        self.assertEqual(w.on_key(0x0D, True, now=3), "hit")

    def test_key_combo(self):
        w = StepWatch()
        w.arm("key", None, keys="ctrl+s", now=0)
        self.assertIsNone(w.on_key(0x53, True, now=1))           # S without ctrl
        w.on_key(0xA2, True, now=2)
        self.assertEqual(w.on_key(0x53, True, now=2.1), "hit")

    def test_drag_and_scroll(self):
        w = StepWatch()
        w.arm("drag", BTN, now=0)
        w.on_mouse("ldown", 150, 115, now=1)
        self.assertEqual(w.on_mouse("lup", 300, 115, now=2), "hit")
        w.arm("scroll", None, now=0)
        self.assertEqual(w.on_mouse("wheel", 1, 1, now=1), "hit")

    def test_nudge_and_expire(self):
        w = StepWatch()
        w.arm("click", BTN, now=0)
        self.assertIsNone(w.tick(now=100))
        self.assertEqual(w.tick(now=181), "nudge")
        self.assertIsNone(w.tick(now=200))
        self.assertEqual(w.tick(now=601), "expire")

    def test_disarmed_ignores(self):
        w = StepWatch()
        self.assertIsNone(w.on_mouse("ldown", 150, 115))


class Settling(unittest.TestCase):
    def test_settles_after_calm(self):
        s = Settler(min_s=0.3, max_s=4)
        s.start(now=0)
        a = np.zeros((10, 10), np.uint8)
        b = np.full((10, 10), 200, np.uint8)
        self.assertFalse(s.feed(a, now=0.1))
        self.assertFalse(s.feed(b, now=0.2))     # changing
        self.assertFalse(s.feed(b, now=0.3))
        self.assertTrue(s.feed(b, now=0.4))      # 2 calm frames, past min

    def test_max_time(self):
        s = Settler(max_s=1)
        s.start(now=0)
        rnd = np.random.default_rng(0)
        done = False
        for i in range(20):
            done = s.feed(rnd.integers(0, 255, (10, 10), dtype=np.uint8), now=i * 0.1)
            if done:
                break
        self.assertTrue(done)
        self.assertGreaterEqual(i * 0.1, 1.0)

    def test_baseline_change(self):
        base = np.zeros((10, 10), np.uint8)
        s = Settler()
        s.start(baseline=base, now=0)
        self.assertFalse(s.changed_since_baseline(base.copy()))
        self.assertTrue(s.changed_since_baseline(np.full((10, 10), 255, np.uint8)))


class Voice(unittest.TestCase):
    def test_commands(self):
        self.assertEqual(voice_command("Next."), "next")
        self.assertEqual(voice_command("הבא"), "next")
        self.assertEqual(voice_command("Stop!"), "stop")
        self.assertIsNone(voice_command("what does this next button do"))


class Ptt(unittest.TestCase):
    def test_hold_ctrl_win(self):
        m = PttMachine(parse_combo("Ctrl+Win"))
        self.assertIsNone(m.key(0xA2, True, 0))
        self.assertEqual(m.key(0x5B, True, 0.05), "press")
        self.assertIsNone(m.key(0x5B, True, 0.1))                # auto-repeat
        self.assertEqual(m.key(0xA2, False, 2.0), "release")

    def test_tap(self):
        m = PttMachine(parse_combo("Ctrl+Win"))
        m.key(0x5B, True, 0)
        self.assertEqual(m.key(0xA2, True, 0.01), "press")
        self.assertEqual(m.key(0x5B, False, 0.1), "tap")

    def test_chord_cancels(self):
        m = PttMachine(parse_combo("Ctrl+Win"))
        m.key(0xA2, True, 0)
        m.key(0x5B, True, 0)
        self.assertEqual(m.key(0x44, True, 0.2), "cancel")        # Ctrl+Win+D (virtual desktop)
        self.assertIsNone(m.key(0x5B, False, 0.3))

    def test_extra_modifier_no_press(self):
        m = PttMachine(parse_combo("Ctrl+Win"))
        m.key(0xA0, True, 0)       # shift already held
        m.key(0xA2, True, 0)
        self.assertIsNone(m.key(0x5B, True, 0))

    def test_key_already_held_no_press(self):
        m = PttMachine(parse_combo("Ctrl+Win"))
        m.key(0x41, True, 0)       # holding A
        m.key(0xA2, True, 0)
        self.assertIsNone(m.key(0x5B, True, 0))

    def test_single_key(self):
        m = PttMachine(parse_combo("RightAlt"))
        self.assertEqual(m.key(0xA5, True, 0), "press")
        self.assertEqual(m.key(0xA5, False, 1), "release")


if __name__ == "__main__":
    unittest.main()
