"""The on-screen parts stay light: timers rest when nothing moves, only changed areas are repainted (without
leaving anything behind), finished drawings are reused, and a long chat doesn't slow down streaming."""
import os
import sys
import tempfile
import time
import unittest
import warnings
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="cb_perf_ui_")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF, QRect  # noqa: E402
from PySide6.QtGui import QImage, QPainter, QRegion  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication([])

from claudebuddy import buddy as B  # noqa: E402
from claudebuddy import canvas as C  # noqa: E402
from claudebuddy import config, drivebar, fade, overlay as O, panel as P, zorder  # noqa: E402


def spin(secs, until=None):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.003)
    return until is None


def image(w, h):
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    return img


def differing(a, b, tol=0):
    """How many pixels differ by more than tol in some channel."""
    if a.size() != b.size():
        return -1
    if tol == 0 and a == b:
        return 0
    x, y = bytes(a.constBits()), bytes(b.constBits())
    bad = {i // 4 for i in range(len(x)) if abs(x[i] - y[i]) > tol} if x != y else set()
    return len(bad)


class Clock:
    """time.monotonic for one module, moved by hand."""

    def __init__(self, test, module, t=1000.0):
        self.t = t
        p = mock.patch.object(module, "time", SimpleNamespace(monotonic=lambda: self.t))
        p.start()
        test.addCleanup(p.stop)


class FadeTests(unittest.TestCase):
    def test_no_warnings_and_right_ending(self):
        w = QWidget()
        done = []
        with warnings.catch_warnings(record=True) as got:
            warnings.simplefilter("always")
            for _ in range(3):
                fade.fade_in(w, 20)
                spin(0.05)
                fade.fade_out(w, 20, then=lambda: done.append(1))
                self.assertTrue(spin(1, lambda: not w.isVisible()))
        self.assertEqual([str(g.message) for g in got], [])
        self.assertEqual(len(done), 3)
        self.assertEqual(w.windowOpacity(), 1.0)

    def test_showing_again_cancels(self):
        w = QWidget()
        w.show()
        done = []
        fade.fade_out(w, 60, then=lambda: done.append(1))
        spin(0.02)
        fade.fade_in(w, 20)
        spin(0.6)                              # past the fallback of the cancelled fade
        self.assertTrue(w.isVisible())
        self.assertEqual((done, w.windowOpacity()), ([], 1.0))
        w.close()


class ZOrderTests(unittest.TestCase):
    def test_refresh_only_while_something_shows(self):
        w = QWidget()
        with mock.patch.object(zorder, "_layers", []), mock.patch.object(zorder, "_timer", None):
            zorder.register(zorder.CAPTION, lambda: w)
            zorder.restack()
            self.assertFalse(zorder._timer.isActive())
            w.show()
            zorder.request()
            spin(0.5, zorder._timer.isActive)
            self.assertTrue(zorder._timer.isActive())
            w.hide()
            zorder.restack()
            self.assertFalse(zorder._timer.isActive())


class BuddyTests(unittest.TestCase):
    def setUp(self):
        self.s = config.Settings()
        self.s.buddy_always, self.s.captions = False, True
        self.b = B.Buddy(self.s)
        self.addCleanup(self.b.cap.hide)
        self.addCleanup(self.b.win.hide)
        self.addCleanup(self.b.timer.stop)

    def test_rests_when_hidden_and_wakes_at_once(self):
        spin(0.2)
        self.assertEqual(self.b.timer.interval(), B.IDLE_MS)
        self.b.set_state("listening")
        self.assertTrue(self.b.win.isVisible())            # no waiting for the slow timer
        self.assertLessEqual(self.b.timer.interval(), 16)
        self.b.set_state("idle")
        self.assertTrue(spin(2, lambda: not self.b.win.isVisible() and self.b.timer.interval() == B.IDLE_MS))

    def test_state_set_directly_wakes_too(self):
        self.b._tick()
        self.b.state = "thinking"
        self.assertTrue(spin(0.5, self.b.win.isVisible))

    def test_app_asking_for_it_is_noticed(self):
        self.b._tick()
        on = [True]
        self.b.keep_visible = lambda: on[0]
        self.assertTrue(spin(1, self.b.win.isVisible))
        on[0] = False
        self.assertTrue(spin(2, lambda: not self.b.win.isVisible()))

    def test_still_cursor_is_not_repainted(self):
        self.s.buddy_always = True
        self.b.set_state("idle")
        spin(0.5)
        with mock.patch.object(self.b.win, "update") as up:
            for _ in range(20):
                self.b._tick()
        up.assert_not_called()
        self.assertEqual(self.b.timer.interval(), B.STILL_MS)
        with mock.patch.object(self.b.win, "update") as up:
            self.b.state = "speaking"
            self.b.level = 0.7
            self.b._painted_t = 0
            self.b._tick()
        up.assert_called()

    def test_flight_lands_on_time_with_dropped_frames(self):
        self.b.timer.stop()
        clock = Clock(self, B)
        self.b.pos = QPointF(0, 0)
        self.b.fly(QPointF(2400, 1300), pin=True)
        self.b.timer.stop()
        self.assertLessEqual(self.b.fly_dur, 0.7)
        for _ in range(3):                     # three frames for the whole flight
            clock.t += 0.24
            self.b._tick()
        self.assertEqual((self.b.pos.x(), self.b.pos.y()), (2400, 1300))

    def test_caption_fades_on_time_with_dropped_frames(self):
        clock = Clock(self, B)
        self.b.caption("hello there", 1.0)
        self.b.timer.stop()
        clock.t += 0.2
        self.b._tick()
        self.assertEqual(self.b.cap.opacity, 1.0)
        clock.t += 1.0
        self.b._tick()
        clock.t += 0.2
        self.b._tick()
        self.assertFalse(self.b.cap.isVisible())


class ScreenMapTests(unittest.TestCase):
    def setUp(self):
        O.forget_screens()
        self.addCleanup(O.forget_screens)
        self.calls = 0

        def monitors():
            self.calls += 1
            return [{"device": "Fake", "left": 0, "top": 0, "width": 800, "height": 800, "primary": True}]
        p = mock.patch.object(O.winutil, "monitors", monitors)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def screen(x=0, w=800, dpr=1.0):
        return SimpleNamespace(name=lambda: "Fake", geometry=lambda: QRect(x, 0, w, 800), devicePixelRatio=lambda: dpr)

    def test_remembered_until_something_changes(self):
        clock = Clock(self, O)
        O._phys_at = clock.t
        O.forget_screens()
        for _ in range(50):
            O.screen_phys_rect(self.screen())
        self.assertEqual(self.calls, 1)
        O.screen_phys_rect(self.screen(dpr=1.5))            # scale changed
        self.assertEqual(self.calls, 2)
        O.screen_phys_rect(self.screen(w=700))              # resolution changed
        self.assertEqual(self.calls, 3)
        O.forget_screens()
        O.screen_phys_rect(self.screen())
        self.assertEqual(self.calls, 4)
        clock.t += O.PHYS_TTL + 0.1
        O.screen_phys_rect(self.screen())
        self.assertEqual(self.calls, 5)

    def test_screen_change_signal_forgets(self):
        ctl = O.OverlayController()
        O.screen_phys_rect(self.screen())
        ctl._screen_changed()
        self.assertEqual(O._phys_rects, {})


SCENES = {
    "point": [O.Item("point", 300, 300, label="Save")],
    "snapped": [O.Item("point", 0, 0, label="File menu", snapped=(100, 100, 500, 400))],
    "mixed": [O.Item("box", 80, 80, 260, 160, label="Here", step=1), O.Item("circle", 550, 200, 200, 120, step=2),
              O.Item("arrow", 200, 640, x2=520, y2=480, label="this one"), O.Item("text", 60, 700, label="note")],
    "edge": [O.Item("point", 795, 790, label="In the corner"), O.Item("point", 760, 760, label="Close by")],
}


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(self, O)
        self.ctl = O.OverlayController()
        self.addCleanup(lambda: self.ctl.clear(fade=False))

    def show(self, items, **kw):
        for it in items:
            it.appear_at = 0
        self.ctl.show_items(items, kw.get("secs", 0), False, (0, 0), anchor=0)
        self.ctl.anchor = 0
        self.ctl.timer.stop()
        return next(iter(self.ctl.windows.values()))

    def paint(self, w, img, region=None):
        """What Qt does for an update: clear the area, then paint clipped to it."""
        if region is None:
            region = QRegion(w.rect())
        qp = QPainter(img)
        qp.setClipRegion(region)
        qp.setCompositionMode(QPainter.CompositionMode_Clear)
        qp.fillRect(w.rect(), 0)
        qp.end()
        w.render(img, region.boundingRect().topLeft(), region, QWidget.RenderFlag(0))

    def frames(self, w, change, n=4, dt=0.05):
        """Run ticks with partial repaints and compare each with a full repaint of the same moment."""
        img = image(w.width(), w.height())
        self.paint(w, img)
        areas = []
        for k in range(n):
            self.clock.t += dt
            change(k)
            got = []
            with mock.patch.object(w, "update", side_effect=got.append):
                self.ctl._tick()
            dirty = QRegion()
            for r in got:
                dirty += r
            if not dirty.isEmpty():
                self.paint(w, img, dirty)
            full = image(w.width(), w.height())
            self.paint(w, full)
            self.assertEqual(differing(img, full), 0, f"frame {k}: partial repaint left something behind")
            areas.append(sum(r.width() * r.height() for r in dirty))
        return areas

    def settle(self):
        self.clock.t += 1.0
        self.ctl._tick()

    def test_pulse_repaints_little_and_misses_nothing(self):
        for name, items in SCENES.items():
            with self.subTest(name):
                w = self.show(items)
                self.settle()
                areas = self.frames(w, lambda k: None)
                self.assertLess(max(areas), w.width() * w.height() * 0.2)
                self.assertEqual(self.ctl.timer.interval(), O.PULSE_MS)

    def test_appear_move_and_fade_leave_no_ghosts(self):
        w = self.show(SCENES["mixed"])
        self.frames(w, lambda k: None, n=5, dt=0.06)                  # fading in
        self.settle()
        self.frames(w, lambda k: (setattr(self.ctl, "dx", 13 * k), setattr(self.ctl, "dy", -7 * k)))
        self.show(SCENES["point"])                                    # other drawings take their place
        self.frames(w, lambda k: None)
        self.ctl.clear()
        self.frames(w, lambda k: None, n=3)                           # fading out

    def test_label_edges_are_inside_the_repainted_area(self):
        for items in SCENES.values():
            w = self.show(items)
            self.settle()
            full, only = image(w.width(), w.height()), image(w.width(), w.height())
            self.paint(w, full)
            self.paint(w, only, w._shown)
            self.assertEqual(differing(full, only), 0)

    def test_only_monitors_with_drawings_get_a_window(self):
        real = app.primaryScreen()
        with mock.patch.object(O, "screen_phys_rect", return_value=(5000, 0, 800, 800)), \
                mock.patch.object(O.QGuiApplication, "screens", return_value=[real]):
            self.ctl.windows = {}
            self.ctl.show_items([O.Item("point", 100, 100, label="x")], 0, False, (0, 0), anchor=0)
            self.assertEqual(self.ctl.windows, {})
            self.ctl.dx = 5200                                        # its window was dragged to that monitor
            self.ctl._ensure_windows()
            self.assertEqual(len(self.ctl.windows), 1)

    def test_follows_a_moving_window_every_tick(self):
        rect = [(0, 0, 500, 500)]
        self.show(SCENES["point"])
        with mock.patch.object(O.winutil, "window_state", lambda h: (rect[0], False)), \
                mock.patch.object(O.winutil, "foreground_window", lambda: 77):
            self.ctl.anchor, self.ctl.anchor_rect = 77, rect[0]
            for k in range(1, 6):
                rect[0] = (k * 10, k, 500 + k * 10, 500 + k)
                self.clock.t += 0.016
                self.ctl._tick()
                self.assertEqual((self.ctl.dx, self.ctl.dy), (k * 10, k))
            self.assertEqual(self.ctl.timer.interval(), O.MOVE_MS)

    def test_out_of_the_way_behind_another_program(self):
        w = self.show(SCENES["point"], secs=30)
        self.ctl.anchor, self.ctl.anchor_rect = 77, (0, 0, 9, 9)
        with mock.patch.object(O.winutil, "window_state", lambda h: ((0, 0, 9, 9), True)):    # minimized
            for _ in range(20):
                self.clock.t += 0.03
                self.ctl._tick()
            self.assertFalse(w.isVisible())
            self.assertEqual(self.ctl.timer.interval(), O.HIDDEN_MS)
        with mock.patch.object(O.winutil, "window_state", lambda h: ((0, 0, 9, 9), False)), \
                mock.patch.object(O.winutil, "foreground_window", lambda: 77):
            for _ in range(20):
                self.clock.t += 0.03
                self.ctl._tick()
        self.assertTrue(w.isVisible())
        self.assertEqual(self.ctl.opacity(), 1.0)

    def test_stops_when_cleared(self):
        w = self.show(SCENES["point"])
        self.ctl.timer.start()
        self.ctl.clear()
        self.clock.t += O.GHOST_S + 0.01                              # one late frame is enough
        self.ctl._tick()
        self.assertFalse(self.ctl.timer.isActive())
        self.assertFalse(w.isVisible())


class CanvasTests(unittest.TestCase):
    SCENE = {"title": "Kubernetes", "layout": "layers", "groups": [{"id": "g", "label": "Control plane"}],
             "nodes": [{"id": f"n{i}", "label": f"Part {i}", "sub": "does a thing", "in": "g" if 2 <= i <= 4 else None}
                       for i in range(9)] + [{"id": "t", "type": "list", "items": ["one", "two", "three"]}],
             "edges": [{"from": f"n{i}", "to": f"n{i + 1}", "label": "then" if i % 3 == 0 else ""} for i in range(8)]}

    def setUp(self):
        self.clock = Clock(self, C)
        self.c = C.ExplainCanvas()
        self.c.open_on(app.primaryScreen())
        self.c.binding.anchor = 0
        self.c.timer.stop()
        self.c.set_scene(self.SCENE)
        self.c.setGeometry(self.c._anim.endValue() or self.c.geometry())      # (that glide runs on the real clock)
        self.c._anim.stop()
        self.addCleanup(lambda: self.c.close_canvas(animate=False))

    def run_for(self, secs, dt=1 / 60, paint=False):
        end = self.clock.t + secs
        while self.clock.t < end:
            self.clock.t += dt
            self.c._tick()
            if paint:
                self.c.grab()
        self.c._anim.stop()

    def test_finished_drawing_is_not_inked_again(self):
        self.c.show_all()
        self.run_for(8, dt=0.05)
        self.c.grab()
        self.c.grab()
        with mock.patch.object(self.c, "_ink", wraps=self.c._ink) as ink:
            self.c.grab()
            self.assertEqual(ink.call_count, 0)
            self.c.focus("n3")                       # everything else dims: one repaint of the pictures...
            self.run_for(0.1)
            self.c.grab()
            first = ink.call_count
            self.run_for(0.05)
            self.c.grab()
            self.assertLessEqual(ink.call_count - first, 25)        # ...and hardly any ink from then on
            self.run_for(5, dt=0.05)
            self.c.grab()
            self.c.grab()
            before = ink.call_count
            self.c.grab()
            self.assertEqual(ink.call_count - before, 1)            # just the "this one" circle

    def test_pictures_look_like_direct_drawing(self):
        """Mid-reveal, focused, and at rest: layered painting against inking everything afresh."""
        self.c.show_all()
        for step, secs in (("reveal", 0.7), ("later", 1.0), ("rest", 9.0), ("focus", 6.0), ("part", 6.0)):
            if step == "focus":
                self.c.focus("n3")
            if step == "part":
                self.c.focus("t.2")
            self.run_for(secs, dt=0.05 if secs > 2 else 1 / 60, paint=secs < 2)
            if step in ("reveal", "later"):          # hold the camera still for the comparison
                self.c._tgt_s, self.c._tgt_c, self.c._cam_moving = self.c._cam_s, QPointF(self.c._cam_c), False
            self.c.off = QPointF(self.c.off.toPoint())
            c, now = self.c, self.clock.t
            for _ in range(2):                       # the second frame uses the pictures the first one made
                layered = c._picture(c.width(), c.height(), lambda q: c._draw_scene(q, now)).toImage()
            direct = c._picture(c.width(), c.height(), lambda q: c._draw_sketch(
                q, c.sk, c.visible, now, c.scale, c.off, c.focus_id)).toImage()
            self.assertGreater(differing(layered, image(c.width(), c.height())), 3000, step)
            # (a letter may land one pixel over; a missing or misplaced part would be thousands of pixels)
            self.assertLess(differing(layered, direct, tol=12), c.width() * c.height() * 0.003, step)

    def test_timer_rests_and_wakes(self):
        self.c.show_all()
        self.run_for(10, dt=0.05)
        self.assertEqual(self.c.timer.interval(), C.IDLE_MS)
        with mock.patch.object(self.c, "update") as up:
            self.run_for(1, dt=0.1)
            up.assert_not_called()
            for change in (lambda: self.c.focus("n2"), self.c.unfocus, lambda: self.c.note("n1", "hi"),
                           lambda: self.c.set_caption("words"), self.c.show_whole, self.c.follow):
                change()
                self.assertEqual(self.c.timer.interval(), C.MOVE_MS)
                up.reset_mock()
                self.c._tick()
                up.assert_called()
                self.run_for(6, dt=0.05)
                self.assertEqual(self.c.timer.interval(), C.IDLE_MS)

    def test_camera_arrives_with_dropped_frames(self):
        self.c.show_all()
        self.run_for(10, dt=0.05)
        self.c.zoom_at(self.c._body().center(), 1.6)
        self.c.show_whole()
        self.run_for(1.8, dt=0.2)                    # 5 frames a second
        self.assertAlmostEqual(self.c.scale, self.c._fit_scale(), places=6)

    def test_new_scene_replaces_old_pictures(self):
        self.c.show_all()
        self.run_for(6, dt=0.05)
        self.c.grab()
        self.c.set_scene({"title": "Two", "nodes": [{"id": "a", "label": "A"}]})
        self.c.show_all()
        self.run_for(5, dt=0.05, paint=True)
        self.assertIsNone(self.c.old)
        self.assertIsNone(self.c._old_pm)
        self.assertEqual({i[1] for i in self.c._over.ids}, {"a"})

    def test_closing_frees_everything(self):
        self.c.show_all()
        self.run_for(3, dt=0.05, paint=True)
        self.c.close_canvas(animate=False)
        self.assertFalse(self.c.timer.isActive())
        self.assertIsNone(self.c._over.pm)
        self.assertIsNone(self.c._paper)


class PanelTests(unittest.TestCase):
    WORDS = "Kubernetes runs your app. **Three** copies of it. Then more. שלום עולם. And on it goes here.\n"

    def panel(self, n=0):
        p = P.Panel(config.Settings())
        self.addCleanup(p.close)
        p.show()
        p.view.setFixedSize(400, 420)
        for i in range(n):
            p.messages.append({"role": "user", "text": f"question {i}"})
            p.messages.append({"role": "assistant", "text": self.WORDS * 2})
        p.render()
        app.processEvents()
        return p

    def rebuilt(self, p):
        """The same chat set all at once."""
        q = self.panel()
        q.messages, q.streaming, q.stream_kind = list(p.messages), p.streaming, getattr(p, "stream_kind", "answer")
        blocks = q._blocks()
        if q.streaming:
            blocks.append(P._block({"role": "assistant", "text": P.visible_text(q.streaming), "kind": q.stream_kind}))
        q.view.setHtml(P._page("".join(blocks)))
        lay = q.view.document().documentLayout()
        lay.documentSizeChanged.emit(lay.documentSize())
        app.processEvents()
        return q

    def same(self, p):
        q = self.rebuilt(p)
        app.processEvents()
        self.assertEqual(p.view.toPlainText(), q.view.toPlainText())
        for x in (p, q):
            x.view.verticalScrollBar().setValue(x.view.verticalScrollBar().maximum())
        self.assertEqual(differing(p.view.grab().toImage(), q.view.grab().toImage()), 0)

    def test_streaming_looks_exactly_like_a_full_rebuild(self):
        p = self.panel(2)
        for r, after in enumerate((lambda: p.add_step(1, "Click"), lambda: p.add_note("done"),
                                   lambda: p.add_error("oops"), lambda: p.add_user("next", True))):
            p.begin_answer("guide")
            for _ in range(3):
                p.append_delta(self.WORDS)
                p.render()
                self.same(p)
            p.end_answer(p.streaming) if r % 2 else p._end_quiet()
            self.same(p)
            after()
            self.same(p)

    def test_long_chat_streams_as_fast_as_a_short_one(self):
        def cost(n):
            p = self.panel(n)
            p.begin_answer()
            ts = []
            with mock.patch.object(p.view, "setHtml", wraps=p.view.setHtml) as whole:
                for _ in range(15):
                    p.append_delta("a few more words here. ")
                    t = time.perf_counter()
                    p.render()
                    app.processEvents()
                    ts.append(time.perf_counter() - t)
                p.end_answer(p.streaming)
                whole.assert_not_called()                 # the chat so far is left alone
            return sorted(ts)[len(ts) // 2] * 1000
        self.assertLess(cost(300), 25)

    def test_hidden_chat_draws_when_opened(self):
        p = self.panel(1)
        p.hide()
        with mock.patch.object(p.view, "setHtml") as whole, mock.patch.object(p, "_add_html") as add:
            p.add_user("while hidden", True)
            p.begin_answer()
            p.append_delta("some words")
            self.assertFalse(p._render_timer.isActive())
            p.end_answer("The answer.")
            whole.assert_not_called()
            add.assert_not_called()
        p.show()
        self.assertIn("while hidden", p.view.toPlainText())
        self.assertIn("The answer.", p.view.toPlainText())

    def test_scroll_position(self):
        p = self.panel(20)
        sb = p.view.verticalScrollBar()
        self.assertEqual(sb.value(), sb.maximum())
        p.begin_answer()
        p.append_delta(self.WORDS * 3)
        p.render()
        self.assertEqual(sb.value(), sb.maximum())        # following along
        app.processEvents()
        self.assertEqual(sb.value(), sb.maximum())        # and no jump afterwards
        sb.setValue(100)
        p.append_delta(self.WORDS * 3)
        p.render()
        self.assertEqual(sb.value(), 100)                 # reading further up: left where it is
        p.end_answer(p.streaming)
        self.assertEqual(sb.value(), 100)
        p.add_user("a new question", True)
        self.assertEqual(sb.value(), sb.maximum())

    def test_cleared_chat_starts_over(self):
        p = self.panel(2)
        p.clear_chat()
        p.add_user("fresh", False)
        self.assertNotIn("question", p.view.toPlainText())
        self.assertIn("fresh", p.view.toPlainText())


class BarTests(unittest.TestCase):
    def test_dot_pulses_without_restyling_and_stops_when_hidden(self):
        d = drivebar.DriveBar()
        d.set_mode("run", "Working")
        self.assertTrue(d.blink.isActive())
        with mock.patch.object(d.dot, "setStyleSheet") as style:
            d._pulse()
            style.assert_not_called()
        d.hide()
        self.assertFalse(d.blink.isActive())
        d.show()
        self.assertTrue(d.blink.isActive())
        d.set_mode("done", "Done")
        self.assertFalse(d.blink.isActive())
        self.assertEqual(d.dot.alpha, 1.0)
        d.hide()

    def test_glow_breathes_without_repainting(self):
        g = drivebar.Glows()
        g.show()
        spin(0.1)
        w = g.ws[0]
        self.assertTrue(w.t.isActive())
        with mock.patch.object(w, "update") as up:
            seen = set()
            for t in (0.0, 0.4, 0.8, 1.2):
                with mock.patch.object(drivebar.time, "monotonic", return_value=t):
                    w._breathe()
                seen.add(round(w.windowOpacity(), 2))
            up.assert_not_called()
            self.assertGreater(len(seen), 2)
            g.show(paused=True)
            up.assert_called_once()
        g.hide()
        self.assertFalse(w.t.isActive())


if __name__ == "__main__":
    unittest.main()
