"""Drawings belong to a window: hide behind other programs, return, follow moves, vanish on close.
Plus the stacking order of Buddy's own windows."""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication([])

from claudebuddy import overlay, zorder  # noqa: E402
from claudebuddy.overlay import Item, OverlayController  # noqa: E402

APP, OTHER, OWN_WIN = 1001, 2002, 3003
PIDS = {APP: 111, OTHER: 222, OWN_WIN: os.getpid()}


class FakeDesktop:
    def __init__(self):
        self.fg = APP
        self.rects = {APP: (100, 100, 900, 700), OTHER: (0, 0, 500, 500)}
        self.minimized = set()

    def install(self, test):
        w = overlay.winutil
        for name, fn in (("foreground_window", lambda: self.fg),
                         ("window_at", lambda x, y: APP),
                         ("window_pid", lambda h: PIDS.get(h, 0)),
                         ("window_state", lambda h: (self.rects[h], h in self.minimized) if h in self.rects else None)):
            p = mock.patch.object(w, name, fn, create=True)
            p.start()
            test.addCleanup(p.stop)


class BindTests(unittest.TestCase):
    def setUp(self):
        self.d = FakeDesktop()
        self.d.install(self)
        self.ctl = OverlayController()
        self.ctl._ensure_windows = lambda: None       # no real windows needed
        self.events = []
        self.ctl.on_bound_visible = self.events.append
        self.ctl.show_items([Item("point", 400, 300, label="Save")], 30, False, (0, 0))

    def run_for(self, secs):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.ctl._last_check = 0
            self.ctl._tick()
            time.sleep(0.02)

    def test_bound_to_window_under_item(self):
        self.assertEqual(self.ctl.anchor, APP)

    def test_hides_in_other_program_and_returns(self):
        self.d.fg = OTHER
        self.run_for(0.3)
        self.assertEqual(self.ctl.opacity(), 0.0)
        self.assertEqual(self.events, [False])
        self.d.fg = APP
        self.run_for(0.3)
        self.assertEqual(self.ctl.opacity(), 1.0)
        self.assertEqual(self.events, [False, True])

    def test_buddy_windows_dont_hide_it(self):
        self.d.fg = OWN_WIN
        self.run_for(0.3)
        self.assertEqual(self.ctl.opacity(), 1.0)

    def test_minimized_hides(self):
        self.d.minimized.add(APP)
        self.run_for(0.3)
        self.assertEqual(self.ctl.opacity(), 0.0)

    def test_moves_with_window(self):
        self.d.rects[APP] = (150, 80, 950, 680)
        self.run_for(0.05)
        self.assertEqual((self.ctl.dx, self.ctl.dy), (50, -20))

    def test_closed_window_clears(self):
        del self.d.rects[APP]
        self.run_for(0.05)
        self.assertFalse(self.ctl.active)

    def test_expiry_paused_while_hidden(self):
        exp = self.ctl.expires_at
        self.d.fg = OTHER
        self.run_for(0.5)
        self.assertGreater(self.ctl.expires_at, exp + 0.2)


class ZOrderTests(unittest.TestCase):
    def test_order_bottom_to_top(self):
        made = {}
        for name, rank in (("caption", zorder.CAPTION), ("sketch", zorder.SKETCH), ("draw", zorder.DRAWINGS),
                           ("cursor", zorder.CURSOR)):
            w = QWidget()
            w.show()
            made[name] = w
            zorder.register(rank, lambda w=w: w)
        names = {id(w): n for n, w in made.items()}
        order = [names[id(w)] for w in zorder._visible() if id(w) in names]
        self.assertEqual(order, ["sketch", "draw", "cursor", "caption"])
        zorder.restack()                                    # must not raise on this platform
        for w in made.values():
            w.close()



class CanvasBindTests(unittest.TestCase):
    """The sketch tab hides while another program is in front, returns with it, closes when it closes."""

    def setUp(self):
        from claudebuddy import binding
        self.d = FakeDesktop()
        w = binding.winutil
        for name, fn in (("foreground_window", lambda: self.d.fg),
                         ("window_at", lambda x, y: APP),
                         ("window_pid", lambda h: PIDS.get(h, 0)),
                         ("window_state", lambda h: (self.d.rects[h], h in self.d.minimized)
                          if h in self.d.rects else None)):
            p = mock.patch.object(w, name, fn, create=True)
            p.start()
            self.addCleanup(p.stop)
        from claudebuddy.canvas import ExplainCanvas
        self.c = ExplainCanvas()
        self.c.open_on(app.primaryScreen())
        self.addCleanup(self.c.close_canvas)

    def run_for(self, secs, until=None):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.c._bcheck = 0
            self.c._tick()
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.02)

    def test_follows_program(self):
        self.assertEqual(self.c.binding.anchor, APP)
        self.d.fg = OTHER
        self.run_for(2, until=lambda: not self.c.isVisible())
        self.assertFalse(self.c.isVisible())
        self.assertTrue(self.c.is_open)                 # hidden, not closed
        self.d.fg = OWN_WIN
        self.run_for(0.3)
        self.assertFalse(self.c.isVisible())            # Buddy's own windows don't bring it back
        self.d.fg = APP
        self.run_for(2, until=lambda: self.c.isVisible() and self.c._bvis >= 1)
        self.assertTrue(self.c.isVisible())

    def test_closes_with_program(self):
        del self.d.rects[APP]
        self.run_for(1, until=lambda: not self.c.is_open)
        self.assertFalse(self.c.is_open)


if __name__ == "__main__":
    unittest.main()
