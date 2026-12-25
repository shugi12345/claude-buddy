"""The whole app, wired together, with slow fake hardware: the GUI thread must never wait for the mic, the
screenshot or the internet, and interrupting at any moment must leave Buddy ready for the next question."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="cb_app_")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402
from claudebuddy import capture  # noqa: E402

qapp = QApplication.instance() or QApplication(sys.argv)
qapp.setQuitOnLastWindowClosed(False)


class FakeHooks(QObject):
    ptt, esc, esc2, shake = Signal(str), Signal(), Signal(), Signal()
    mouse, key, takeover = Signal(str, int, int), Signal(int, bool), Signal(str)

    def __init__(self, combo):
        super().__init__()
        self.shaker = mock.Mock()
        self.watch_keys = False

    def set_mouse_watch(self, on): pass
    def set_driving(self, on): pass
    def set_combo(self, c): pass
    def close(self): pass


class FakeRecorder:
    open_s = 0.0

    def __init__(self):
        self.level, self.error, self.lost, self.late, self.device_name = 0.0, "", False, False, "fake"

    def arm(self): return object()

    def start(self, name="", take=None):
        time.sleep(self.open_s)
        return not self.error

    def stop(self, tail=0.25): return np.zeros(16000, np.float32)
    def cancel(self): pass


class FakeStt:
    text, secs = "what is this", 0.0

    def __init__(self, *a):
        self.ready, self.device, self.error = mock.Mock(is_set=lambda: True), "fake", ""

    def load_async(self, on_done=None): pass
    def wake(self): pass

    def transcribe(self, audio, hint=""):
        time.sleep(self.secs)
        return self.text, "en"


def shot():
    return capture.Shot(b"jpg", 100, 50, 0, 0, 200, 100)


def pump(cond=lambda: False, secs=3.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.002)
    return cond()


class AppFlow(unittest.TestCase):
    def setUp(self):
        self.shot_s, self.shots_taken, self.title = 0.0, 0, "Notepad"
        FakeRecorder.open_s, FakeStt.secs = 0.0, 0.0

        def screens(edge):
            time.sleep(self.shot_s)
            self.shots_taken += 1
            return [{"n": 1, "w": 100, "h": 50, "primary": True, "cursor": (1, 1)}], {1: shot()}
        for tgt, name, new in ((appmod, "Hooks", FakeHooks), (appmod, "Recorder", FakeRecorder),
                               (appmod, "Transcriber", FakeStt), (appmod, "HotkeyManager", mock.MagicMock()),
                               (appmod, "INSTANCE_KEY", f"cb-test-{os.getpid()}"),
                               (appmod, "find_claude", lambda *_: "claude"),
                               (appmod, "active_window_title", lambda: self.title),
                               (appmod.capture, "capture_screens", screens),
                               (appmod.capture, "can_capture_off_gui", lambda: True)):
            p = mock.patch.object(tgt, name, new)
            p.start()
            self.addCleanup(p.stop)
        s = appmod.Settings()
        s.speak_answers, s.first_run_done = False, True
        with mock.patch.object(appmod.Settings, "load", return_value=s):
            self.a = appmod.App(qapp, mock=True)
        self.addCleanup(self._close)
        self.sent = []
        self.a.session.ask = self._ask

    def _ask(self, text, images=None, **_):
        self.sent.append((text, images))
        self.a.session.busy = True

    def finish(self, **info):
        self.a.session.busy = False
        self.a._on_finished("", info)

    def _close(self):
        a = self.a
        a.watch_timer.stop()
        a.level_timer.stop()
        a.settle_timer.stop()
        a.server.close()
        a.hands.close()
        a.session.busy = False
        a.speech.stop()
        a.overlay.clear(fade=False)
        a.tray.hide()
        a.buddy.timer.stop()

    def gui_time(self, fn):
        t = time.perf_counter()
        fn()
        return time.perf_counter() - t

    def talk(self):
        self.a._on_ptt("press")
        self.a._on_ptt("release")

    # ------------------------------------------------------------ never block
    def test_slow_mic_does_not_block(self):
        FakeRecorder.open_s = 0.8
        self.assertLess(self.gui_time(lambda: self.a._on_ptt("press")), 0.2)
        self.assertEqual(self.a.buddy.state, "listening")

    def test_slow_screenshot_does_not_block(self):
        self.shot_s = 0.6
        self.assertLess(self.gui_time(lambda: self.a.ask("hi", "en", via="text")), 0.2)
        self.assertEqual(self.a.buddy.state, "thinking")
        self.assertFalse(self.sent)
        self.assertTrue(pump(lambda: self.sent))
        self.assertEqual(len(self.sent[0][1]), 1)
        self.assertIn("100x50", self.sent[0][0])

    def test_screenshot_and_recognition_overlap(self):
        self.shot_s = FakeStt.secs = 0.5
        t = time.monotonic()
        self.talk()
        self.assertTrue(pump(lambda: self.sent))
        self.assertLess(time.monotonic() - t, 0.9)          # one after the other would take 1.0 s
        self.assertEqual(self.shots_taken, 1)

    def test_mic_error_is_shown(self):
        with mock.patch.object(self.a, "_error") as err:
            self.a.recorder.error = "No microphone found."
            self.a._on_ptt("press")
            self.assertTrue(pump(lambda: err.called))
        self.assertFalse(self.a.listening)

    # ------------------------------------------------------------ interrupting
    def test_stop_before_it_is_sent(self):
        self.shot_s = 0.3
        self.a.ask("first", "en", via="text")
        self.a.stop_all()
        pump(secs=0.5)
        self.assertFalse(self.sent)
        self.a.ask("second", "en", via="text")
        self.assertTrue(pump(lambda: self.sent))
        self.assertIn("second", self.sent[0][0])

    def test_question_during_screenshot_waits_its_turn(self):
        self.shot_s = 0.2
        self.a.ask("first", "en", via="text")
        self.a.ask("second", "en", via="text")
        self.assertTrue(pump(lambda: self.sent))
        self.finish()
        self.assertTrue(pump(lambda: len(self.sent) == 2))
        self.assertIn("second", self.sent[1][0])

    def test_interrupted_answer_starts_no_task(self):
        self.a.ask("open it", "en", via="text")
        pump(lambda: self.sent)
        with mock.patch.object(self.a, "_start_do") as do:
            self.a._on_delta('@mode do\n@do {"task":"delete everything"}\n')
            self.finish(interrupted=True)
            do.assert_not_called()
            self.a._on_delta('@do {"task":"open notepad"}\n')
            self.finish()
            do.assert_called_once()

    # ------------------------------------------------------------ privacy, network, sessions
    def test_private_window_is_never_captured(self):
        self.title = "My bank - log in"
        self.talk()
        self.assertTrue(pump(lambda: self.sent))
        self.assertEqual(self.shots_taken, 0)
        self.assertFalse(self.sent[0][1])
        self.assertIn("looks private", self.sent[0][0])

    def test_slow_connection_is_said(self):
        self.a.ask("hi", "en", via="text")
        pump(lambda: self.sent)
        self.a.session.stalled.emit(5.0)
        self.assertIn("Slow connection", self.a.buddy.cap.text)

    def test_can_ask_before_sign_in_is_confirmed(self):
        self.a.logged_in = self.a.auth_known = False
        self.a.ask("hi", "en", via="text")
        self.assertTrue(pump(lambda: self.sent))

    def test_signed_out_is_refused(self):
        self.a.logged_in, self.a.auth_known = False, True
        with mock.patch.object(self.a, "_error") as err, mock.patch.object(self.a, "_check_auth"):
            self.a.ask("hi", "en", via="text")
            err.assert_called_once()
        self.assertFalse(self.sent)

    def test_idle_reset_happens_ahead_of_the_question(self):
        self.a.session.reset = mock.Mock()
        self.a.last_turn_at = time.time() - 3600
        self.a._watch_tick()
        self.a._watch_tick()
        self.a.session.reset.assert_called_once()

    # ------------------------------------------------------------ guide
    def test_quiet_time_depends_on_the_step(self):
        g = self.a.guide
        g.settling, g.step = "hit", {"action": "click"}
        self.assertGreater(self.a._quiet_needed(), 0.5)     # it may be the first half of a double click
        for settling, action in (("hit", "double_click"), ("hit", "key"), ("next", "click")):
            g.settling, g.step = settling, {"action": action}
            self.assertLess(self.a._quiet_needed(), 0.5)


if __name__ == "__main__":
    unittest.main()
