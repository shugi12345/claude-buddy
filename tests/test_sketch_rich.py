"""Tables, lists, charts, code, shapes, cycle/stack layouts, part-by-part reveal and the follow-along camera."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QPointF, QRectF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from claudebuddy import layout as L  # noqa: E402
from claudebuddy.canvas import ExplainCanvas, measure  # noqa: E402


def rects(lay):
    return {k: QRectF(r.x, r.y, r.w, r.h) for k, r in lay.nodes.items()}


class CleanTests(unittest.TestCase):
    def test_table_is_squared_up(self):
        n = L.clean_rich({"id": "t", "type": "table", "cols": ["a", "b"], "rows": [["1"], ["1", "2", "3"], "x"]})
        self.assertEqual(n["type"], "table")
        self.assertEqual(len(n["cols"]), 3)
        self.assertTrue(all(len(r) == 3 for r in n["rows"]))

    def test_bad_rich_falls_back_to_box(self):
        self.assertEqual(L.clean_rich({"id": "a", "type": "bars", "bars": [{"label": "x", "value": "n/a"}]})["type"], "box")
        self.assertEqual(L.clean_rich({"id": "a", "type": "list", "items": []})["type"], "box")
        self.assertEqual(L.clean_rich({"id": "a", "type": "nonsense"})["type"], "box")

    def test_aliases(self):
        self.assertEqual(L.clean_rich({"id": "a", "shape": "database"})["shape"], "db")
        self.assertEqual(L.clean_rich({"id": "a", "type": "chart", "bars": [["x", 2]]})["type"], "bars")
        self.assertEqual(L.normalize({"layout": "loop", "nodes": [{"id": "a"}]})["layout"], "cycle")

    def test_limits(self):
        n = L.clean_rich({"id": "t", "type": "table", "cols": list("abcdefgh"), "rows": [["x"]] * 20})
        self.assertLessEqual(len(n["cols"]), 6)
        self.assertLessEqual(len(n["rows"]), 10)


class LayoutTests(unittest.TestCase):
    def no_overlap(self, lay):
        rs = list(rects(lay).values())
        for i, a in enumerate(rs):
            for b in rs[i + 1:]:
                self.assertFalse(a.intersects(b), f"{a} overlaps {b}")

    def test_cycle(self):
        sc = {"layout": "cycle", "nodes": [{"id": c} for c in "abcde"],
              "edges": [{"from": a, "to": b} for a, b in zip("abcde", "bcdea")]}
        lay = L.layout(sc, measure)
        self.no_overlap(lay)
        self.assertTrue(all(e.arc for e in lay.edges))

    def test_stack_equal_width(self):
        sc = {"layout": "stack", "nodes": [{"id": "a", "label": "Your app"}, {"id": "b", "label": "OS"},
                                           {"id": "c", "label": "Hardware and more"}]}
        lay = L.layout(sc, measure)
        self.no_overlap(lay)
        self.assertEqual(len({round(r.w) for r in lay.nodes.values()}), 1)
        ys = [lay.nodes[k].y for k in "abc"]
        self.assertEqual(ys, sorted(ys))

    def test_rich_nodes_get_room(self):
        sc = {"layout": "flow", "nodes": [
            {"id": "t", "type": "table", "cols": ["", "A", "B"], "rows": [["x", "long cell text here", "y"]] * 4},
            {"id": "d", "label": "Database", "shape": "db"}], "edges": [{"from": "t", "to": "d"}]}
        lay = L.layout(sc, measure)
        self.no_overlap(lay)
        g = lay.info["t"]["_g"]
        self.assertAlmostEqual(lay.nodes["t"].w, sum(g["colw"]), delta=1)
        self.assertGreater(lay.nodes["t"].h, 4 * 38)


class CanvasTests(unittest.TestCase):
    def setUp(self):
        self.c = ExplainCanvas()
        self.c.open_on(app.primaryScreen())
        self.addCleanup(lambda: self.c.close_canvas(animate=False))

    def test_rows_reveal_in_order(self):
        self.c.set_scene({"nodes": [{"id": "t", "type": "table", "cols": ["a", "b"],
                                     "rows": [["1", "2"], ["3", "4"], ["5", "6"]]}]})
        self.c.show_ids(["t.2"])
        self.assertIn("t", self.c.visible)
        self.assertIn("t.1", self.c.visible)
        self.assertIn("t.2", self.c.visible)
        self.assertNotIn("t.3", self.c.visible)
        self.assertLess(self.c.visible["t.1"], self.c.visible["t.2"])
        self.c.show_ids(["t"])
        self.assertIn("t.3", self.c.visible)

    def test_focus_a_row(self):
        self.c.set_scene({"nodes": [{"id": "s", "type": "list", "items": ["a", "b", "c"]}]})
        self.c.focus("s.3")
        self.assertEqual((self.c.focus_id, self.c.focus_part), ("s", 3))
        self.assertIn("s.3", self.c.visible)
        self.assertIsNotNone(self.c.node_center("s.3"))

    def settle(self, secs=2.5):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.c._cam_tick = time.monotonic() - 0.016
            self.c._step_cam(0.016)
            app.processEvents()
            time.sleep(0.01)

    def big(self):
        return {"layout": "flow", "nodes": [{"id": f"n{i}", "label": f"Step number {i}", "sub": "something"}
                                            for i in range(12)],
                "edges": [{"from": f"n{i}", "to": f"n{i + 1}"} for i in range(11)]}

    def test_camera_follows_focus_at_readable_size(self):
        self.c.set_scene(self.big())
        self.c.show_all()
        self.c.focus("n9")
        self.settle()
        self.assertGreaterEqual(self.c.scale, self.c.READ_MIN - 0.01)
        r = self.c._rect_of("n9")
        on_screen = QRectF(self.c._map(r.topLeft()), self.c._map(r.bottomRight()))
        self.assertTrue(self.c._body().adjusted(-2, -2, 2, 2).contains(on_screen))
        self.assertFalse(self.c.manual)

    def test_small_scene_shows_everything(self):
        self.c.set_scene({"nodes": [{"id": "a"}, {"id": "b"}], "edges": [{"from": "a", "to": "b"}]})
        self.c.show_all()
        self.settle(1.0)
        self.assertAlmostEqual(self.c.scale, self.c._fit_scale(), delta=0.02)

    def test_manual_zoom_then_follow(self):
        self.c.set_scene(self.big())
        self.c.show_all()
        self.settle(1.0)
        s0 = self.c.scale
        self.c.zoom_at(self.c._body().center(), 1.25)
        self.assertTrue(self.c.manual)
        self.assertGreater(self.c.scale, s0)
        self.c.show_whole()
        self.settle(1.5)
        self.assertAlmostEqual(self.c.scale, self.c._fit_scale(), delta=0.02)
        self.c.follow()
        self.c.focus("n3")
        self.settle()
        self.assertGreaterEqual(self.c.scale, self.c.READ_MIN - 0.01)

    def test_zoom_keeps_point_under_mouse(self):
        self.c.set_scene(self.big())
        self.c.show_all()
        self.settle(1.0)
        pt = self.c._body().center() + QPointF(60, 10)
        before = (pt - self.c.off) / self.c.scale
        self.c.zoom_at(pt, 1.3)
        after = (pt - self.c.off) / self.c.scale
        self.assertLess(abs(before.x() - after.x()) + abs(before.y() - after.y()), 40)


if __name__ == "__main__":
    unittest.main()
