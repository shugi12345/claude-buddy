"""The Claude layer under good, bad and broken conditions, against a fake CLI (no account, no network).

Run: .venv\\Scripts\\python.exe tests\\test_perf_claude.py"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

_TMP = tempfile.TemporaryDirectory(prefix="buddy-test-", ignore_cleanup_errors=True)
os.environ["APPDATA"] = os.environ["XDG_CONFIG_HOME"] = _TMP.name
os.environ["FAKE_CLAUDE_LOG"] = os.path.join(_TMP.name, "fake.log")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QCoreApplication  # noqa: E402

from claudebuddy import claude_client as cc  # noqa: E402
from claudebuddy import hands as hands_mod  # noqa: E402
from claudebuddy import refine  # noqa: E402
from claudebuddy.config import Settings  # noqa: E402
from claudebuddy.net import GOOD, OFFLINE, health  # noqa: E402
from claudebuddy.protocol import Command, StreamParser  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_claude.py")
app = QCoreApplication.instance() or QCoreApplication(sys.argv)


def pump(until, timeout=6.0):
    """Run the event loop until the condition holds. Returns the seconds it took; fails on a timeout."""
    t0 = time.monotonic()
    while not until():
        if time.monotonic() - t0 > timeout:
            raise AssertionError(f"nothing happened within {timeout} s")
        app.processEvents()
        time.sleep(0.002)
    return time.monotonic() - t0


def idle(secs):
    end = time.monotonic() + secs
    pump(lambda: time.monotonic() >= end, secs + 5)


def received(kind="msg"):
    """What the fake CLI got: messages (or argument lists), oldest first, over all its processes."""
    try:
        with open(os.environ["FAKE_CLAUDE_LOG"], encoding="utf-8") as f:
            return [e for e in map(json.loads, f) if kind in e]
    except FileNotFoundError:
        return []


class Base(unittest.TestCase):
    def setUp(self):
        if os.path.exists(os.environ["FAKE_CLAUDE_LOG"]):
            os.remove(os.environ["FAKE_CLAUDE_LOG"])
        health.reset()

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def watch(self, s):
        """Record every signal in order."""
        self.log = []
        for name in ("delta", "finished", "failed", "stalled", "retrying", "tool_use"):
            getattr(s, name).connect(lambda *a, n=name: self.log.append((n, *a)))
        return s

    def got(self, name):
        return [e for e in self.log if e[0] == name]

    def text(self):
        return "".join(e[1] for e in self.got("delta"))

    def done(self):
        return bool(self.got("finished") or self.got("failed"))

    def session(self, **kw):
        s = self.watch(cc.ClaudeSession(FAKE, "fake", "prompt", False, **kw))
        s.probe = lambda: False
        self.addCleanup(self.shut, s)
        return s

    @staticmethod
    def shut(s):
        p = s.proc
        s.close()
        if p:
            p.wait(5)


class Answers(Base):
    def test_answer_and_followup_use_one_process(self):
        s = self.session()
        s.start()
        s.ask("hello")
        pump(self.done)
        self.assertEqual(self.text(), "w0 w1 w2 ")
        self.assertEqual(self.got("finished")[0][1], "w0 w1 w2 ")
        s.ask("again")
        pump(lambda: len(self.got("finished")) == 2)
        self.assertEqual(len({e["pid"] for e in received()}), 1)
        self.assertEqual(health.service_state("claude"), GOOD)

    def test_idle_process_is_sent_nothing(self):
        s = self.session()
        s.start()
        pump(lambda: received("args"))
        idle(0.2)
        self.assertEqual(received(), [])

    def test_unexpected_events_do_not_kill_the_reader(self):
        s = self.session()
        s.ask("[[odd]]")
        pump(self.done)
        self.assertEqual(self.text(), "w0 w1 w2 ")
        self.assertFalse(self.got("failed"))

    def test_big_screenshot_does_not_block_the_caller(self):
        s = self.session()
        s.ask("first [[not-reading]] [[slow 5]]")       # the CLI doesn't read its input for 0.8 s
        pump(lambda: received())
        t0 = time.monotonic()
        s._write({"type": "user", "message": {"role": "user", "content": [
            {"type": "image", "source": {"data": "A" * 6_000_000}}, {"type": "text", "text": "big"}]}})
        s._write({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "after"}]}})
        self.assertLess(time.monotonic() - t0, 0.4)
        pump(lambda: len(received()) == 3)
        self.assertEqual([e["msg"] for e in received()][1:], ["big", "after"])      # complete and in order
        self.assertGreater(received()[1]["bytes"], 6_000_000)

    def test_reset_forgets_and_is_ready_early(self):
        s = self.session()
        s.ask("secret one")
        pump(self.done)
        old = s.proc
        t0 = time.monotonic()
        s.reset()
        self.assertLess(time.monotonic() - t0, 0.6)
        self.assertIsNot(s.proc, old)
        s.ask("two")
        pump(lambda: len(self.got("finished")) == 2)
        self.assertEqual(received()[-1]["msg"], "two")
        old.wait(3)


class BadConnection(Base):
    def test_slow_answer_reports_stalls_then_arrives(self):
        self.patch(cc, "STALLS", (0.3, 0.8))
        s = self.session()
        s.ask("[[slow 1.5]]")
        pump(self.done)
        self.assertEqual(len(self.got("stalled")), 2)
        self.assertEqual(self.text(), "w0 w1 w2 ")

    def test_gives_up_with_a_clear_message_and_recovers(self):
        self.patch(cc, "GIVE_UP", 0.6)
        s = self.session()
        s.ask("[[hang]]")
        pump(self.done)
        self.assertEqual(self.got("failed"), [("failed", "offline", cc.UNREACHABLE)])
        self.assertFalse(s.busy)
        s.ask("next")                   # at once, while the old turn is still being stopped
        pump(lambda: self.got("finished"))
        self.assertEqual(self.text(), "w0 w1 w2 ")
        self.assertEqual(len(self.got("failed")), 1)

    def test_dead_request_is_asked_again(self):
        self.patch(cc, "STALLS", (0.3,))
        self.patch(cc, "ASK_AGAIN", 0.6)
        s = self.session()
        s.ask("[[hang]]")
        pump(self.done)
        self.assertEqual(self.text(), "w0 w1 w2 ")
        self.assertEqual(received()[-1]["msg"], cc.RESEND)

    def test_a_long_tool_is_not_a_stall(self):
        self.patch(cc, "STALLS", (0.3,))
        self.patch(cc, "ASK_AGAIN", 0.5)
        self.patch(cc, "GIVE_UP", 0.8)
        s = self.session(tools="Bash", name="hands")
        s.ask("[[tool 1.3]]")
        pump(self.done)
        self.assertFalse(self.got("stalled") or self.got("failed"))

    def test_retries_are_shown(self):
        s = self.session()
        s.ask("[[retry 2]]")
        pump(self.done)
        self.assertEqual(self.got("retrying"), [("retrying", 1, "No connection to Claude"),
                                                ("retrying", 2, "Claude is overloaded")])
        self.assertEqual(self.text(), "w0 w1 w2 ")

    def test_goes_on_as_soon_as_the_internet_is_back(self):
        s = self.session()
        s.probe = lambda: True
        s.ask("[[offline]]", "aW1n")            # the CLI alone would now wait 9 s
        self.assertLess(pump(self.done), 3)
        self.assertEqual(self.text(), "w0 w1 w2 ")
        self.assertEqual(received()[-1]["msg"], cc.RESEND)
        self.assertEqual(received()[-1]["images"], 0)       # the screenshot isn't uploaded twice
        self.assertEqual(len(self.got("finished")), 1)

    def test_dropped_answer_is_continued_not_repeated(self):
        s = self.session()
        s.ask("[[drop]]")
        pump(self.done)
        self.assertEqual(self.text(), "One two three four.")
        self.assertIn("One two ", received()[-1]["msg"])

    def test_hands_after_a_tool_leaves_the_retry_to_the_cli(self):
        s = self.session(tools="Bash", name="hands")
        s.ask("[[tool 0]]")
        pump(self.done)
        s.ask("[[redo]]")
        self.log.clear()
        pump(self.done)
        self.assertEqual(self.text(), "One two three.")
        self.assertEqual(len(received()), 2)

    def test_signed_out_is_reported_at_once(self):
        s = self.session()
        s.ask("[[auth]]")
        pump(self.done)
        self.assertEqual(self.got("failed")[0][1], "auth")

    def test_error_kinds(self):
        s = self.session()
        for err, text, kind in (("unknown", "API Error: Connection error.", "offline"),
                                ("rate_limit", "", "limit"), ("error", "Couldn't generate that", "error"),
                                ("overloaded", "", "error"), ("authentication_failed", "", "auth")):
            s.busy = True
            s._fail_from_error(err, text)
            self.assertEqual(self.got("failed")[-1][1], kind, err)


class Crashes(Base):
    def test_before_any_text_asks_once_more(self):
        s = self.session()
        s.ask("hi")
        pump(self.done)
        s.ask("[[crash-once]] question", "aW1n")
        pump(lambda: len(self.got("finished")) == 2)
        self.assertFalse(self.got("failed"))
        again = received()[-1]
        self.assertEqual(again["images"], 1)
        self.assertIn("User: hi", again["msg"])             # the new process knows the conversation
        self.assertEqual(len(self.got("retrying")), 1)

    def test_keeps_crashing_fails_once(self):
        s = self.session()
        s.ask("[[crash]]")
        pump(self.done)
        idle(0.3)
        self.assertEqual([e[1] for e in self.got("failed")], ["crash"])
        self.assertEqual(len(received()), 2)

    def test_after_text_is_not_resent(self):
        s = self.session()
        s.ask("[[crash-mid]]")
        pump(self.done)
        idle(0.3)
        self.assertEqual([e[1] for e in self.got("failed")], ["crash"])
        self.assertEqual(len(received()), 1)

    def test_hands_that_used_a_tool_is_not_resent(self):
        s = self.session(tools="Bash", name="hands")
        s.ask("[[tool 0]]")
        pump(self.done)
        s.ask("[[crash]]")
        pump(lambda: self.got("failed"))
        idle(0.3)
        self.assertEqual(len(received()), 2)


    def test_kill_tree_elsewhere_than_windows(self):
        class P:
            pid, dead = 4242, False

            def poll(self):
                return 0 if self.dead else None

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self.dead = True
        for own_group in (True, False):
            p, killed = P(), []

            def killpg(pid, sig, p=p, killed=killed):
                p.dead = True
                killed.append(pid)
            with mock.patch.object(cc.sys, "platform", "linux"), \
                    mock.patch.object(cc.os, "getpgid", lambda pid, g=own_group: pid if g else 1, create=True), \
                    mock.patch.object(cc.os, "killpg", killpg, create=True), \
                    mock.patch.object(cc.signal, "SIGKILL", 9, create=True):
                cc.kill_tree(p)
            self.assertTrue(p.dead)
            self.assertEqual(killed, [4242] if own_group else [])      # never our own process group


class Interrupts(Base):
    def test_nothing_of_the_old_answer_after_the_interrupt(self):
        s = self.session()
        s.ask("[[words 200]]")
        pump(lambda: len(self.got("delta")) > 3)
        time.sleep(0.2)                     # more words are already queued for this thread
        n = len(self.got("delta"))
        s.interrupt()
        s.interrupt()
        self.assertLess(pump(self.done), 1.2)
        self.assertTrue(self.got("finished")[0][2]["interrupted"])
        s.ask("next")
        pump(lambda: len(self.got("finished")) == 2)
        idle(0.2)
        self.assertEqual("".join(e[1] for e in self.got("delta")[n:]), "w0 w1 w2 ")
        self.assertEqual((len(self.got("finished")), len(self.got("failed"))), (2, 0))

    def test_unresponsive_cli_is_replaced(self):
        self.patch(cc, "INTERRUPT_ACK", 0.4)
        s = self.session()
        s.ask("first")
        pump(self.done)
        s.ask("[[deaf]]")
        pump(lambda: len(received()) == 2)
        old = s.proc
        s.interrupt()
        self.assertLess(pump(lambda: len(self.got("finished")) == 2), 1.4)
        self.assertTrue(self.got("finished")[1][2]["reset"])
        self.assertIsNot(s.proc, old)
        s.ask("next")
        pump(lambda: len(self.got("finished")) == 3)
        self.assertIn("User: first", received()[-1]["msg"])
        old.wait(5)
        idle(0.2)
        self.assertEqual((len(self.got("finished")), len(self.got("failed"))), (3, 0))

    def test_half_a_command_never_reaches_the_app(self):
        s = self.session()
        s.ask("[[cmd-cut]]")
        pump(lambda: "On it." in self.text())
        idle(0.1)
        s.interrupt()
        pump(self.done)
        self.assertEqual(self.text(), "@mode do\nOn it.\n")

    def test_held_back_commands_change_nothing_for_the_app(self):
        full = ('@mode guide\n@scene {"a":\n [1, 2],\n "b":"}"}\nMail me@home, then\n\n  @show a @focus a\n'
                'end @x y\n@done {"summary":"ok"}')
        def cmds(chunks):
            p, ev = StreamParser(), []
            for c in chunks:
                ev += p.feed(c)
            return [(e.name, e.args) if isinstance(e, Command) else e.text for e in ev + p.flush()]
        for size in (1, 2, 3, 7, 1000):
            s = self.session()
            for i in range(0, len(full), size):
                s._out(full[i:i + size])
            s._flush_held()
            self.assertEqual(self.text(), full, size)
            want, have = cmds([full]), cmds([e[1] for e in self.got("delta")])
            self.assertEqual([c for c in have if isinstance(c, tuple)], [c for c in want if isinstance(c, tuple)])

    def test_mock_interrupt(self):
        s = self.session(mock=True)
        s.ask("explain kubernetes")
        pump(lambda: self.got("delta"))
        s.interrupt()
        n = len(self.log)
        idle(0.3)
        self.assertEqual((len(self.log), self.log[-1][0]), (n, "finished"))


class HandsFlow(Base):
    def setUp(self):
        super().setUp()
        ws = tempfile.mkdtemp(dir=_TMP.name)
        self.patch(hands_mod, "workspace", lambda: ws)
        self.h = hands_mod.Hands(Settings(), FAKE)
        self.h.prewarm()
        self.states, self.ended, self.failed = [], [], []
        self.h.state_changed.connect(self.states.append)
        self.h.finished.connect(self.ended.append)
        self.h.failed.connect(lambda *a: self.failed.append(a))

        def shut():
            left = [s for s in (self.h.session, self.h.spare, self.h.simple_spare) if s]
            self.h.close()
            self.h.claude_path = ""         # no more prewarming
            for s in left:
                self.shut(s)
        self.addCleanup(shut)

    def test_tell_goes_out_as_soon_as_the_agent_stops(self):
        self.h.start_task("[[hang]]")
        pump(lambda: received())
        t0 = time.monotonic()
        self.h.tell("use the other one")
        pump(lambda: len(received()) == 3)          # task, interrupt, the new instruction
        self.assertLess(time.monotonic() - t0, 0.55)    # was a fixed 600 ms
        self.assertEqual(received()[-1]["msg"], "The user says: use the other one")
        self.assertEqual(self.h.state, "run")
        pump(lambda: self.h.state == "done")
        self.assertEqual(self.failed, [])

    def test_stop_is_quick_and_not_a_failure(self):
        self.h.start_task("[[tool 30]]")
        pump(lambda: self.h.tool_count)
        t0 = time.monotonic()
        self.h.stop()
        pump(lambda: self.ended)
        self.assertLess(time.monotonic() - t0, 1.0)     # was up to 1500 ms
        self.assertEqual((self.states[-1], self.failed, len(self.ended)), ("idle", [], 1))

    def test_old_timers_do_not_end_the_next_task(self):
        self.h.start_task("quick")
        pump(lambda: self.h.state == "done")
        self.h.start_task("[[tool 6]]")               # within the 1.8 s that "Done" stays on screen
        idle(2.0)
        self.assertEqual((self.h.state, self.ended), ("run", []))

    def test_quitting_stops_a_running_task_now(self):
        self.h.start_task("[[tool 30]]")
        pump(lambda: self.h.tool_count)
        proc = self.h.session.proc
        self.h.close()
        proc.wait(1.2)              # the app itself is gone soon after this

    def test_prepared_session_is_used(self):
        self.h.prepare(simple=True)
        spare = self.h.simple_spare
        self.h.start_task("open it", simple=True)
        self.assertIs(self.h.session, spare)
        self.assertIsNone(self.h.simple_spare)
        pump(lambda: self.h.state == "done")


class Refine(Base):
    def setUp(self):
        super().setUp()
        from PIL import Image
        self.patch(refine.screen, "grab_rect", lambda l, t, w, h: Image.new("RGB", (w, h), "white"))
        self.addCleanup(refine.close)

    def test_lean_prewarmed_and_on_time(self):
        self.patch(refine, "TIMEOUT", {GOOD: 0.5})
        refine.prewarm(FAKE)
        pump(lambda: received("args"))
        t0 = time.monotonic()
        self.assertIsNone(refine.refine(FAKE, 500, 500, "[[hang]]", "", (0, 0, 1000, 1000)))
        self.assertLess(time.monotonic() - t0, 2)
        first = received("args")[0]
        self.assertEqual(received()[0]["pid"], first["pid"])        # the prewarmed one answered
        for flag in ("--strict-mcp-config", "--safe-mode"):
            self.assertIn(flag, first["args"])

    def test_answer_is_mapped_back(self):
        self.patch(refine._Call, "ask", lambda self, content, timeout: "231, 118")
        self.assertEqual(refine.refine(FAKE, 500, 500, "OK", "", (0, 0, 1000, 1000)), (240 + 231, 240 + 118))
        pump(lambda: len(received("args")) == 2)        # (the one just used, and the next spare)

    def test_skipped_when_offline(self):
        health.note_fail("claude")
        health.note_fail("claude")
        self.assertEqual(health.service_state("claude"), OFFLINE)
        self.assertIsNone(refine.refine(FAKE, 500, 500, "x", "", (0, 0, 1000, 1000)))
        self.assertEqual(received("args"), [])


if __name__ == "__main__":
    unittest.main()
