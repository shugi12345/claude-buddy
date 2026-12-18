import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from claudebuddy import annotations as ann  # noqa: E402
from claudebuddy.capture import Shot, target_size  # noqa: E402
from claudebuddy.hotkeys import parse_hotkey  # noqa: E402
from claudebuddy.snap import name_matches  # noqa: E402


class Annotations(unittest.TestCase):
    def test_basic_block(self):
        raw = 'Click Save.\n<draw>[{"type":"point","x":100,"y":50,"label":"Save","text":"Save"}]</draw>'
        items = ann.parse(raw, 800, 600)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0].x, items[0].y, items[0].text), (100, 50, "Save"))
        self.assertEqual(ann.visible_text(raw), "Click Save.")

    def test_lenient_json(self):
        raw = '<draw>```json\n[{"type":"box","x":10,"y":10,"w":50,"h":40,},]\n```</draw>'
        self.assertEqual(len(ann.parse(raw, 800, 600)), 1)

    def test_truncated_block(self):
        raw = 'x <draw>[{"type":"point","x":1,"y":2},{"type":"point","x":3'
        items = ann.parse(raw, 800, 600)
        self.assertEqual(len(items), 1)
        self.assertEqual(ann.visible_text(raw), "x")

    def test_out_of_bounds_dropped_and_clamped(self):
        raw = '<draw>[{"type":"point","x":5000,"y":10},{"type":"point","x":805,"y":-3}]</draw>'
        items = ann.parse(raw, 800, 600)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0].x, items[0].y), (799, 0))

    def test_negative_box_and_bad_arrow_tail(self):
        raw = ('<draw>[{"type":"rect","x":200,"y":200,"w":-100,"h":-50},'
               '{"type":"arrow","x1":-999,"y1":0,"x2":300,"y2":300}]</draw>')
        box, arrow = ann.parse(raw, 800, 600)
        self.assertEqual((box.type, box.x, box.y, box.w, box.h), ("box", 100, 150, 100, 50))
        self.assertTrue(0 <= arrow.x < 800 and (arrow.x, arrow.y) != (300, 300))

    def test_point_tags_and_garbage(self):
        raw = "Here [POINT:120,80:File menu] and junk <draw>not json</draw>"
        items = ann.parse(raw, 800, 600)
        self.assertEqual(len(items), 1)
        self.assertIn("File menu", ann.visible_text(raw))
        self.assertNotIn("POINT", ann.visible_text(raw))

    def test_partial_tag_hidden_while_streaming(self):
        self.assertEqual(ann.visible_text("Hello <dr"), "Hello")
        self.assertEqual(ann.visible_text("a < b"), "a < b")

    def test_steps_and_cap(self):
        arr = ",".join('{"x":%d,"y":10}' % i for i in range(30))
        items = ann.parse(f"<draw>[{arr}]</draw>", 800, 600)
        self.assertEqual(len(items), ann.MAX_ITEMS)
        self.assertEqual([i.step for i in items[:3]], [1, 2, 3])

    def test_nan(self):
        self.assertEqual(ann.parse('<draw>[{"x":"NaN","y":"abc"}]</draw>', 800, 600)[0].x, 0)

    def test_speakable(self):
        self.assertEqual(ann.speakable("**Hi** `x` [link](http://a)"), "Hi x link")


class Mapping(unittest.TestCase):
    def test_target_size(self):
        w, h = target_size(3840, 2160, 1568)
        self.assertLessEqual(max(w, h), 1568)
        self.assertLessEqual(w * h, 1_150_000 * 1.01)
        self.assertEqual(target_size(400, 300, 1568), (400, 300))

    def test_shot_roundtrip(self):
        s = Shot(b"", 1000, 500, -1920, 100, 1920, 960)
        px, py = s.to_phys(500, 250)
        self.assertEqual((px, py), (-960, 580))
        self.assertEqual(s.from_phys(px, py), (500, 250))


class Hotkeys(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_hotkey("Ctrl+Alt+Space"), (0x3, 0x20))
        self.assertEqual(parse_hotkey("win + shift + a"), (0x8 | 0x4, ord("A")))
        self.assertEqual(parse_hotkey("F9")[1], 0x78)
        for bad in ("", "Ctrl+Alt", "A", "Ctrl+Banana"):
            with self.assertRaises(ValueError):
                parse_hotkey(bad)


class Snap(unittest.TestCase):
    def test_names(self):
        self.assertEqual(name_matches("&Save", "Save"), 1.0)
        self.assertGreater(name_matches("Save As...", "Save as"), 0.7)
        self.assertEqual(name_matches("Cancel", "Save"), 0.0)
        self.assertEqual(name_matches("", "Save"), 0.0)


if __name__ == "__main__":
    unittest.main()
