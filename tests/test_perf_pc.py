"""Speed and safety of the PC layer: snapping, looking, waiting, hooks and the buddy-pc server (Windows).

Uses fakes, plus a small window of its own that it never clicks or types into with real input.
"""
import ctypes
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

if len(sys.argv) > 2 and sys.argv[1] == "--window":          # the test window, in its own process
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    app = QApplication(sys.argv)
    w = QWidget()
    w.setWindowTitle(sys.argv[2])
    w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    w.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    lay = QVBoxLayout(w)
    btn, chk, edit, lab = (QPushButton("Alpha button"), QCheckBox("Beta check"), QLineEdit("some text"),
                           QLabel("A label"))
    for x in (btn, chk, edit, lab):
        lay.addWidget(x)
    pw = QLineEdit("secret")
    pw.setEchoMode(QLineEdit.EchoMode.Password)
    lay.addWidget(pw)
    w.setGeometry(60, 60, 340, 260)
    w.show()

    def change():
        chk.setChecked(True)
        btn.setText("Gamma button")

    def listen():
        for line in sys.stdin:
            cmd = line.strip()
            QTimer.singleShot(0, app, {"change": change, "hang": lambda: time.sleep(20)}.get(cmd, app.quit))
        QTimer.singleShot(0, app, app.quit)
    QTimer.singleShot(0, lambda: print(int(w.winId()), flush=True))
    QTimer.singleShot(40000, app.quit)
    threading.Thread(target=listen, daemon=True).start()
    app.exec()
    os._exit(0)

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="cb_perf_pc_")
os.environ.pop("BUDDY_IPC", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import numpy as np  # noqa: E402

from claudebuddy import stepwatch  # noqa: E402

WIN = sys.platform == "win32"
if WIN:
    from claudebuddy import executor as ex  # noqa: E402
    from claudebuddy import hooks_win, pcserver, snap  # noqa: E402
    from claudebuddy import uia_tree as ut  # noqa: E402


class Window:
    def __init__(self, title):
        self.p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--window", title],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.hwnd = int(self.p.stdout.readline())
        time.sleep(0.3)

    def send(self, cmd):
        self.p.stdin.write(cmd + "\n")
        self.p.stdin.flush()
        time.sleep(0.3)

    def close(self):
        self.p.kill()
        self.p.wait(5)
        self.p.stdin.close()
        self.p.stdout.close()


def on_thread(fn):
    """Run fn on a fresh thread (its own UI Automation client) and return its result or raise its error."""
    out = {}

    def work():
        try:
            out["r"] = fn()
        except Exception as e:  # noqa: BLE001
            out["e"] = e
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(20)
    if "e" in out:
        raise out["e"]
    return out["r"]


class El:
    """Fake UI element."""

    def __init__(self, name, rect, kids=()):
        self.CachedName = name
        self.CachedBoundingRectangle = types.SimpleNamespace(**dict(zip(("left", "top", "right", "bottom"), rect)))
        self.kids = list(kids)


def old_search(top, px, py, text, area, radius):
    """The search as it was before (one visit per node, best score wins)."""
    best, best_score, stack = None, 0.0, [(top, 0)]
    while stack:
        node, depth = stack.pop()
        rect = l, t, r, b = snap._rect(node)
        if r <= l or b <= t or not (l - radius <= px <= r + radius and t - radius <= py <= b + radius):
            continue
        if node.CachedName and snap._ok_size(rect, area):
            s = snap.name_matches(node.CachedName, text)
            dist = (((l + r) / 2 - px) ** 2 + ((t + b) / 2 - py) ** 2) ** 0.5
            if s and dist <= radius and s - dist / (radius * 4) > best_score:
                best, best_score = rect, s - dist / (radius * 4)
        if depth < 25:
            stack += [(k, depth + 1) for k in node.kids]
    return best


@unittest.skipUnless(WIN, "Windows")
class Snap(unittest.TestCase):
    AREA = 1920 * 1080

    def tree(self, rnd, rect, depth):
        l, t, r, b = rect
        name = rnd.choice(["Save", "Save as", "File", "Open file", "Edit", "", "Saved", "Close"])
        if depth == 0 or r - l < 30 or b - t < 30:
            return El(name, rect)
        kids = []
        for _ in range(rnd.randint(1, 5)):
            x, y = rnd.randint(l, r - 10), rnd.randint(t, b - 10)
            kids.append(self.tree(rnd, (x, y, rnd.randint(x, r), rnd.randint(y, b)), depth - 1))
        return El(name, rect, kids)

    def test_same_choice_as_before(self):
        rnd, found = random.Random(5), 0
        for _ in range(400):
            top = self.tree(rnd, (0, 0, 1920, 1080), 5)
            px, py, text = rnd.randint(0, 1919), rnd.randint(0, 1079), rnd.choice(["Save", "File", "Close"])
            out = {}
            snap._search(top, lambda e: e.kids, px, py, text, self.AREA, 260, time.monotonic() + 5, out)
            self.assertEqual(out.get("found"), old_search(top, px, py, text, self.AREA, 260))
            found += "found" in out
        self.assertGreater(found, 20)

    def test_slow_app_keeps_best_so_far(self):
        far = [El("x", (0, 0, 900, 900)) for _ in range(50)]
        top = El("", (0, 0, 1000, 1000), far + [El("Save", (100, 100, 160, 130))])

        def slow(e):
            time.sleep(0.02)
            return e.kids
        t0 = time.monotonic()
        r = snap._within(0.2, snap._search, top, slow, 120, 110, "Save", self.AREA, 260, t0 + 0.2)
        self.assertEqual(r, (100, 100, 160, 130))
        self.assertLess(time.monotonic() - t0, 0.35)

    def test_blocked_query_cant_outlast_the_budget(self):
        t0 = time.monotonic()
        with mock.patch.object(snap, "_snap_win", lambda *a: time.sleep(3)):
            self.assertIsNone(snap.snap(1, 1, "Save", self.AREA, budget=0.25))
        self.assertLess(time.monotonic() - t0, 0.45)


@unittest.skipUnless(WIN, "Windows")
class RealWindow(unittest.TestCase):
    """look / changes / find / snap on a window of our own."""

    @classmethod
    def setUpClass(cls):
        cls.w = Window("Buddy perf window")

    @classmethod
    def tearDownClass(cls):
        cls.w.close()

    def test_1_look_find_snap_changes(self):
        tree = ut.Tree()
        with mock.patch.object(ut.user32, "GetForegroundWindow", lambda: self.w.hwnd, create=True):
            lines = tree.look(self.w.hwnd).splitlines()
            self.assertTrue(lines[0].startswith('window "Buddy perf window" (python'), lines[0])
            body = "\n".join(x for x in lines[1:] if not x.startswith("other windows: "))
            self.assertRegex(body, r'e\d+ btn "Alpha button"\n')
            self.assertRegex(body, r'e\d+ chk\[ \] "Beta check"\n')
            self.assertRegex(body, r'e\d+ edit="some text"\n')
            self.assertRegex(body, r'e\d+ text "A label"\n')
            self.assertRegex(body, r'e\d+ edit="••••"')
            self.assertNotIn("secret", body)
            self.assertEqual(tree.changes(), "no visible change")
            self.assertRegex(tree.find("alpha"), r'^e\d+ btn "Alpha button"$')
            self.assertEqual(tree.find("nope"), 'nothing named like "nope" in this window')

            n = next(n for n in tree.nodes.values() if n.name == "Alpha button")
            x, y = n.center
            self.assertEqual(snap.snap(x + 30, y + 40, "Alpha button", 2560 * 1440), n.rect)      # beside it
            self.assertEqual(snap.snap(x, y, "", 2560 * 1440), n.rect)                            # no text
            self.assertEqual(snap.name_at(x, y), "Alpha button")

            self.w.send("change")
            ch = tree.changes().splitlines()
        self.assertEqual(sum(c.startswith("+ ") and c.endswith('btn "Gamma button"') for c in ch), 1, ch)
        self.assertEqual(sum(c.startswith("- gone: ") for c in ch), 1, ch)
        self.assertEqual(sum(c.startswith("~ ") and c.endswith('chk[x] "Beta check"') for c in ch), 1, ch)

    def test_2_big_change_queries_once(self):
        tree = ut.Tree()
        with mock.patch.object(ut.user32, "GetForegroundWindow", lambda: self.w.hwnd, create=True):
            tree.look(self.w.hwnd)
            tree.last_view = {f"old{i}": "x" for i in range(20)}
            with mock.patch.object(tree, "_query", wraps=tree._query) as q:
                self.assertTrue(tree.changes().startswith("The page changed a lot:\nwindow "))
            self.assertEqual(q.call_count, 1)

    def test_3_hung_app(self):
        self.w.send("hang")
        t0 = time.monotonic()
        snap.snap(200, 150, "Alpha button", 2560 * 1440, budget=0.5)
        self.assertLess(time.monotonic() - t0, 0.7)

        def look():
            ut._uia(200, 300)
            return ut.Tree().look(self.w.hwnd)
        with mock.patch.object(ut, "HUNG_S", 0.6):
            t0 = time.monotonic()
            with self.assertRaises(ut.NotResponding):
                on_thread(look)
        self.assertLess(time.monotonic() - t0, 2.5)


class Settling(unittest.TestCase):
    CALM = np.zeros((20, 20), np.uint8)

    def settle(self, frames, **kw):
        with mock.patch.object(ex, "grab_small", lambda *a: frames()), \
                mock.patch.object(ex, "window_rect", lambda h: (0, 0, 100, 100)):
            return ex.wait_settle(hwnd=1, **kw)

    @unittest.skipUnless(WIN, "Windows")
    def test_calm_is_quick_but_not_instant(self):
        took = self.settle(lambda: self.CALM)
        self.assertGreaterEqual(took, 0.15)
        self.assertLess(took, 0.3)

    @unittest.skipUnless(WIN, "Windows")
    def test_waits_while_changing(self):
        t0, rnd = time.monotonic(), np.random.default_rng(1)

        def frames():
            return rnd.integers(0, 255, (20, 20), np.uint8) if time.monotonic() - t0 < 0.5 else self.CALM
        took = self.settle(frames)
        self.assertGreaterEqual(took, 0.55)
        self.assertLess(took, 0.85)
        self.assertLess(self.settle(lambda: rnd.integers(0, 255, (20, 20), np.uint8), max_s=0.3), 0.45)

    def test_calm_must_last(self):
        s = stepwatch.Settler(min_s=0, calm_s=0.1)
        s.start(now=0)
        self.assertEqual([s.feed(self.CALM, now=t) for t in (0, 0.03, 0.06, 0.09, 0.12)], [False] * 4 + [True])

    def test_frame_maths_as_before(self):
        rnd = np.random.default_rng(2)
        raw = rnd.integers(0, 255, (90, 130, 4), np.uint8)
        a = stepwatch.small_gray(raw.tobytes(), 130, 90)
        np.testing.assert_array_equal(a, raw[::8, ::8, :3].mean(axis=2).astype(np.uint8))
        b = rnd.integers(0, 255, a.shape, np.uint8)
        self.assertAlmostEqual(stepwatch.diff_fraction(a, b), np.mean(np.abs(a.astype(int) - b.astype(int)) > 18))
        self.assertEqual(stepwatch.diff_fraction(a, b[1:]), 1.0)

    def test_async_frames(self):
        gate = threading.Event()
        f = stepwatch.AsyncFrames(lambda *b: (gate.wait(2), self.CALM)[1])
        t0 = time.monotonic()
        self.assertIsNone(f.poll((0, 0, 1, 1)))
        self.assertIsNone(f.poll((0, 0, 1, 1)))
        self.assertLess(time.monotonic() - t0, 0.05)                 # never waits for the grab
        f.reset()
        gate.set()
        time.sleep(0.1)
        self.assertIsNone(f.poll((0, 0, 1, 1)))                      # taken before reset(): dropped
        time.sleep(0.1)
        self.assertIs(f.poll((0, 0, 1, 1))[0], self.CALM)


@unittest.skipUnless(WIN, "Windows")
class HookCost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtCore import QCoreApplication, Qt
        cls.q = QCoreApplication.instance() or QCoreApplication([])
        cls.h = hooks_win.Hooks("Ctrl+Win")
        cls.shakes = []
        cls.h.shake.connect(lambda: cls.shakes.append(1), Qt.ConnectionType.DirectConnection)

    @classmethod
    def tearDownClass(cls):
        cls.h.close()

    def hooked(self, want):
        return ex.wait_until(lambda: bool(self.h._ms) == want, 1.0, 0.002)

    def test_mouse_hook_only_when_needed(self):
        if not self.h._raw:
            self.skipTest("raw input not available here")
        before = sys.getswitchinterval()
        self.assertTrue(self.hooked(False))
        self.h.set_mouse_watch(True)
        self.assertTrue(self.hooked(True))
        self.h.set_driving(True)
        self.h.set_mouse_watch(False)
        time.sleep(0.05)
        self.assertTrue(self.h._ms)                  # still driving: take-over must be noticed
        self.h.set_driving(False)
        self.assertTrue(self.hooked(False))
        self.assertEqual(sys.getswitchinterval(), before)

    def test_move_callback_budget(self):
        m = hooks_win.MSLLHOOKSTRUCT()
        took = []
        self.h._driving = True                       # the most work per move
        try:
            for i in range(2000):
                m.pt.x = i % 100
                t = time.perf_counter()
                self.h._ms_cb(-1 if i < 5 else 0, hooks_win.WM_MOUSEMOVE, ctypes.addressof(m))
                took.append(time.perf_counter() - t)
        finally:
            self.h._driving = False
        self.assertLess(sorted(took)[1000], 50e-6)

    def raw(self, gap_ms, swing, lag_ms=0):
        """Feed a shake as raw input messages."""
        self.shakes.clear()
        self.h.shaker.reset()
        self.h.shaker._last_fire = -1e9
        now = hooks_win.kernel32.GetTickCount()
        with mock.patch.object(hooks_win, "kernel32") as k, mock.patch.object(hooks_win, "_buttons_down", lambda: 0):
            for i in range(14):
                ms = i * gap_ms
                k.GetTickCount.return_value = now + (ms if not lag_ms else lag_ms)
                with mock.patch.object(hooks_win.time, "monotonic", lambda v=k.GetTickCount.return_value: v / 1000):
                    self.h._raw_input(types.SimpleNamespace(
                        time=now + ms, pt=types.SimpleNamespace(x=500 + (swing if i % 2 else 0), y=500)))
        return bool(self.shakes)

    def test_shake_from_raw_input(self):
        self.assertTrue(self.raw(45, 160))
        self.assertFalse(self.raw(45, 20))
        self.assertFalse(self.raw(400, 160, lag_ms=6000))    # slow moves handled in one late batch: not a shake

    def test_injected_is_not_a_takeover(self):
        got = []
        self.h.takeover.connect(got.append)
        m = hooks_win.MSLLHOOKSTRUCT()
        self.h.taker.arm(True)
        self.h._driving = True
        try:
            for flags in (1, 0):
                m.flags = flags
                for x in (0, 500, 1000):
                    m.pt.x = x
                    self.h._ms_cb(0, hooks_win.WM_MOUSEMOVE, ctypes.addressof(m))
                self.assertEqual(got, [] if flags else ["mouse"])
        finally:
            self.h._driving = False
            self.h.taker.arm(False)


@unittest.skipUnless(WIN, "Windows")
class Waits(unittest.TestCase):
    def test_wait_until(self):
        t0 = time.monotonic()
        self.assertTrue(ex.wait_until(lambda: time.monotonic() - t0 > 0.1, 2))
        self.assertLess(time.monotonic() - t0, 0.25)
        self.assertFalse(ex.wait_until(lambda: False, 0.05))

    def test_text_appears(self):
        t0 = time.monotonic()
        with mock.patch.object(pcserver.tree, "find",
                               lambda *a, **k: "e1 text" if time.monotonic() - t0 > 0.3 else "nothing named"):
            self.assertIn("appeared", pcserver._do_step(1, {"wait": {"text": "Saved"}}))
        self.assertLess(time.monotonic() - t0, 0.6)

    def test_seconds_are_kept(self):
        t0 = time.monotonic()
        pcserver._do_step(1, {"wait": 0.3})
        self.assertGreaterEqual(time.monotonic() - t0, 0.29)

    def open(self, target, fgs):
        """open_target with a fake desktop. fgs: seconds -> (hwnd, title, process) in front."""
        t0 = [None]

        def fg():
            el = time.monotonic() - (t0[0] or time.monotonic())
            return [w for s, w in fgs if el >= s][-1]
        info = {w[0]: w for _, w in fgs}
        with mock.patch.object(ex.os, "startfile", lambda p: t0.__setitem__(0, time.monotonic())), \
                mock.patch.object(ex, "user32", types.SimpleNamespace(GetForegroundWindow=lambda: fg()[0])), \
                mock.patch.object(ex, "window_title", lambda h: fg()[1]), \
                mock.patch.object(ex, "window_process", lambda h: info[h][2]), \
                mock.patch.object(ex, "top_windows", lambda *a: [(1, "", ""), (2, "", "")]), \
                mock.patch.object(ex, "load_apps", lambda: None), \
                mock.patch.dict(ex._apps, {"notepad": "x"}, clear=True):
            ex._apps_ready.set()
            t = time.monotonic()
            r = ex.open_target(target)
            return r, time.monotonic() - t

    def test_open_returns_when_the_window_is_there(self):
        me = (0, (1, "Terminal", "cmd"))
        r, took = self.open("notepad", [me, (0.2, (9, "Untitled", "Notepad"))])
        self.assertIn("is in front", r)
        self.assertLess(took, 0.4)
        for target, win in (("ms-settings:display", (2, "Settings", "ApplicationFrameHost")),   # already open
                            ("https://example.com/", (2, "Example - Google Chrome", "chrome"))):
            r, took = self.open(target, [me, (0.2, win)])
            self.assertIn("is in front", r)
            self.assertLess(took, 0.5, target)

    def test_final_settle_is_not_repeated(self):
        for steps, n in (([{"wait": "settle"}], 1), ([{"wait": "settle"}, {"key": "a"}], 2)):
            with mock.patch.object(ex, "wait_settle", return_value=0.1) as ws, \
                    mock.patch.object(ex, "press_keys"), mock.patch.object(pcserver.tree, "changes", lambda p: ""):
                pcserver.t_act({"steps": steps})
            self.assertEqual(ws.call_count, n, steps)


@unittest.skipUnless(WIN, "Windows")
class Safety(unittest.TestCase):
    """Being faster must not change what is checked, or when."""

    def setUp(self):
        self.log = []
        self.state = "run"
        self.answer = "yes"

        def app_call(msg, timeout=5.0):
            self.log.append(msg["op"])
            return {"state": self.state} if msg["op"] == "gate" else {"answer": self.answer}

        def act(name, ret=""):
            return lambda *a, **k: (self.log.append(name), ret)[1]
        ps = [mock.patch.object(pcserver, "app_call", app_call), mock.patch.object(ex, "wait_settle", lambda **k: 0),
              mock.patch.object(pcserver.tree, "changes", lambda p: "same"),
              mock.patch.object(pcserver, "_focused_text", lambda: "hello")]
        ps += [mock.patch.object(ex, n, act("DO " + n, "ok")) for n in
               ("click_element", "press_keys", "type_text", "set_text", "mouse_click", "open_target")]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

        def node(i, role, ct, name, pw=False):
            return ut.Node(i, role, ct, name, "", (0, 0, 10, 10), True, pw, "")
        pcserver.tree.nodes = {n.id: n for n in (node("e1", "btn", 50000, "Open"), node("e2", "btn", 50000, "Delete"),
                                                 node("e3", "edit", 50004, "Pass", True))}
        pcserver.tree.focus_id = ""

    def focus(self, *r):
        return mock.patch.object(pcserver, "_wait_text_focus", lambda s: r)

    def test_gate_before_every_action(self):
        with self.focus(True, "Body", False):
            pcserver.t_act({"steps": [{"click": "e1"}, {"type": "hello"}, {"key": "tab"}, {"open": "x"}]})
            pcserver.t_open({"target": "x"})
        self.assertEqual([x for x in self.log if x != "target"],
                         ["gate", "DO click_element", "gate", "DO type_text", "gate", "DO press_keys",
                          "gate", "DO open_target", "gate", "DO open_target"])

    def test_paused_or_stopped_does_nothing(self):
        for self.state in ("paused", "stop"):
            self.log.clear()
            out = pcserver.t_act({"steps": [{"click": "e1"}, {"key": "a"}]})
            self.assertIn("PAUSED" if self.state == "paused" else "STOPPED", out)
            self.assertEqual(self.log, ["gate"])

    def test_risky_is_confirmed_first(self):
        pcserver.t_act({"steps": [{"click": "e2"}]})
        self.assertEqual(self.log, ["gate", "target", "confirm", "DO click_element"])
        self.log.clear()
        self.answer = "no"
        self.assertIn("said no", pcserver.t_act({"steps": [{"click": "e2"}, {"key": "a"}]}))
        self.assertEqual(self.log, ["gate", "target", "confirm"])

    def test_never_types_into_passwords(self):
        self.assertIn("FAILED", pcserver.t_act({"steps": [{"type": "x", "into": "e3"}]}))
        for f in ((True, "", True), (True, "Password", False)):
            with self.focus(*f):
                self.assertIn("FAILED", pcserver.t_act({"steps": [{"type": "x"}]}))
        self.assertFalse([x for x in self.log if x.startswith("DO")])

    def test_app_that_doesnt_answer_gets_no_text(self):
        def busy():
            raise ut.NotResponding("busy")
        with mock.patch.object(pcserver, "_focused", busy), mock.patch.object(pcserver, "BUSY_EXTRA_S", 0.1), \
                self.assertRaises(ex.ActError):
            pcserver._wait_text_focus(0.1)

    def test_terminal_focus_is_quick(self):
        el = types.SimpleNamespace(CurrentControlType=50020, CurrentIsPassword=0, CurrentName="t",
                                   GetCurrentPattern=lambda p: True)
        t0 = time.monotonic()
        with mock.patch.object(pcserver, "_focused", lambda: (el, types.SimpleNamespace(UIA_TextPatternId=1))):
            self.assertEqual(pcserver._wait_text_focus(1.5), (False, "", False))
            self.assertLess(time.monotonic() - t0, 0.8)
            el.CurrentControlType, el.CurrentIsPassword = 50004, 1
            self.assertEqual(pcserver._wait_text_focus(1.5), (True, "t", True))


@unittest.skipUnless(WIN, "Windows")
class Busy(unittest.TestCase):
    def test_action_that_times_out_is_not_repeated(self):
        """Invoke can time out because it opened a dialog: a second click would hit twice."""
        err = ut.NotResponding("x")
        pat = mock.Mock()
        pat.QueryInterface.return_value.Invoke.side_effect = err
        n = types.SimpleNamespace(id="e1", elem=mock.Mock(GetCurrentPattern=lambda p: pat))
        with mock.patch.object(ex, "element_alive_rect", lambda n: (0, 0, 10, 10)), \
                mock.patch.object(ex, "mouse_click") as click:
            self.assertIn("still busy", ex.click_element(n, prefer="pattern"))
        click.assert_not_called()

    def test_server_answers_before_loading_heavy_parts(self):
        code = ("import sys, os; sys.path.insert(0, sys.argv[1]); import claudebuddy.pcserver as p; "
                "print([m for m in ('numpy', 'PIL', 'mss', 'comtypes', 'uiautomation') if m in sys.modules])")
        r = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
