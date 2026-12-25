"""How fast and how reliably Buddy starts (and stops) talking: slow, stalling, dead and recovering connections,
stop, voice switching, the phrase cache, first-clause splitting. Fake voice service and fake speaker: no network,
no sound."""
import asyncio
import os
import random
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import edge_tts  # noqa: E402
from PySide6.QtCore import QCoreApplication  # noqa: E402

from claudebuddy import speech  # noqa: E402
from claudebuddy.config import Settings  # noqa: E402
from claudebuddy.net import GOOD, health  # noqa: E402
from claudebuddy.protocol import SentenceChunker, StreamParser, merge_speech  # noqa: E402

QA = QCoreApplication.instance() or QCoreApplication([])
FRAME_S = 576 / 24000
SAPI = 77                   # sample value of the fake offline voice
HEB = "שלום לכולם וברוכים הבאים."


def value(text: str) -> int:
    return 1000 + sum(text.encode()) % 20000


def frames(text: str, n: int) -> list[bytes]:
    """n fake MP3 frames whose decoded samples all equal value(text)."""
    one = speech._Mp3.HEAD + b"\xc4" + value(text).to_bytes(2, "big")
    return [one.ljust(144, b"\0")] * n


def fake_decode(data: bytes) -> np.ndarray:
    vals = [int.from_bytes(data[i + 4:i + 6], "big") for i in range(0, len(data), 144)]
    return np.repeat(np.array(vals, np.int16), 576)


class Service:
    """Stands in for edge_tts.Communicate. plan(text, nth call for that text) -> dict(first, gap, n, die, error)."""

    def __init__(self, plan=None):
        self.plan = plan or (lambda text, k: {})
        self.calls: list[str] = []
        self.live = self.peak = 0

    def __call__(self, text, voice, **kw):
        self.calls.append(text)
        self.voice = voice
        return Request(self, text, self.plan(text, self.calls.count(text) - 1))


class Request:
    def __init__(self, svc, text, how):
        self.svc, self.text, self.how = svc, text, how

    async def stream(self):
        h, svc = self.how, self.svc
        svc.live += 1
        svc.peak = max(svc.peak, svc.live)
        try:
            await asyncio.sleep(h.get("first", 0.01))
            if h.get("error"):
                raise h["error"]
            for i, f in enumerate(frames(self.text, h.get("n", 40))):
                if i == h.get("die"):
                    if h.get("hang"):
                        await asyncio.sleep(60)
                    raise ConnectionError("cut off")
                if i % 10 == 9:
                    await asyncio.sleep(h.get("gap", 0.002))
                yield {"type": "audio", "data": f}
        finally:
            svc.live -= 1


class Speaker:
    """A device with a 0.1 s buffer that plays 10x faster than real time (or at the given speed)."""
    speed = 10.0
    opened: list = []
    latency = 0.01

    def __init__(self, samplerate, **kw):
        self.rate = samplerate
        self.got: list[np.ndarray] = []
        self.until = 0.0                    # when the buffer runs dry
        self.aborted = self.closed = None
        Speaker.opened.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.closed = time.monotonic()

    @property
    def write_available(self) -> int:
        left = max(0.0, self.until - time.monotonic()) * self.speed
        return max(0, int((0.1 - left) * self.rate))

    def write(self, b):
        self.until = max(self.until, time.monotonic()) + len(b) / self.rate / self.speed
        self.got.append(b.reshape(-1).copy())

    def abort(self):
        self.aborted = time.monotonic()


def runs(vals) -> list[int]:
    return [int(v) for i, v in enumerate(vals) if i == 0 or vals[i - 1] != v]


REAL = {k: getattr(speech, k) for k in ("PATIENCE", "PATIENCE_SHAKY", "HEDGE", "SAPI_LEAD")}


class Base(unittest.TestCase):
    FAST = {"PATIENCE": 0.5, "PATIENCE_SHAKY": 0.3, "HEDGE": 0.25, "SAPI_LEAD": 0.15, "GIVE_UP": 1.5,
            "GIVE_UP_MUTE": 0.8, "STALL": 0.2, "STALL_GIVE_UP": 0.45}

    def setUp(self):
        health.reset()
        self.addCleanup(health.reset)
        Speaker.opened, Speaker.speed = [], 10.0
        self.svc = Service()
        for target, name, new in [(speech.sd, "OutputStream", Speaker), (edge_tts, "Communicate", self._request),
                                  (speech, "_decode_mp3", fake_decode)]:
            self.patch(target, name, new)
        for k, v in self.FAST.items():
            self.patch(speech, k, v)
        self.s = Settings()
        self.s.speak_answers = True
        self.sp = speech.SpeechOut(self.s)
        self.addCleanup(self.sp.stop)
        self.addCleanup(self.end_probe)     # else its reconnect check calls the next test's service
        self.langs = {"en"}
        self.sp._find_offline = lambda: self.langs
        self.sapi_calls = []
        self.sp._sapi = self._sapi
        self.log = []                       # (when, what, value), in the order the app sees them
        for name in ("speaking", "command", "turn_done", "notice"):
            getattr(self.sp, name).connect(lambda v, n=name: self.log.append((time.monotonic(), n, v)))

    def end_probe(self):
        if self.sp._probing is not None:
            self.sp.loop.call_soon_threadsafe(self.sp._probing.cancel)

    def patch(self, target, name, new):
        p = mock.patch.object(target, name, new)
        p.start()
        self.addCleanup(p.stop)

    def _request(self, *a, **k):
        return self.svc(*a, **k)

    def _sapi(self, text):
        self.sapi_calls.append(text)
        return np.full(4800, SAPI, np.int16), 24000

    def until(self, cond, secs=6.0) -> bool:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            QA.processEvents()
            if cond():
                return True
            time.sleep(0.003)
        return False

    def seen(self, kind):
        return [v for _, k, v in self.log if k == kind]

    def turn(self, *texts, secs=6.0) -> float:
        """Speak a whole answer; returns the seconds until the first sound was written."""
        n, t0, k = len(self.seen("turn_done")), time.monotonic(), len(Speaker.opened)
        self.sp.begin_turn()
        for t in texts:
            self.sp.add_text(t)
        self.sp.end_turn()
        first = []

        def done():
            if not first and any(d.got for d in Speaker.opened[k:]):
                first.append(time.monotonic() - t0)
            return len(self.seen("turn_done")) > n
        self.assertTrue(self.until(done, secs), "the turn never ended")
        return first[0] if first else -1.0

    def heard(self) -> list[int]:
        parts = [b for d in Speaker.opened for b in d.got]
        return runs(np.concatenate(parts)) if parts else []


A, B, C = ("The first sentence is right here. ", "Here comes the second sentence, a bit longer than the first one. ",
           "And finally there is a third sentence that closes the whole answer. ")
VA, VB, VC = value(A.strip()), value(B.strip()), value(C.strip())


class GoodNetwork(Base):
    def test_order_and_one_open_speaker(self):
        self.sp.begin_turn()
        self.sp.add_text(A)
        self.sp.add_command("box")
        self.sp.add_text(B)
        self.sp.add_text(C)
        self.sp.end_turn()
        self.assertTrue(self.until(lambda: self.seen("turn_done")))
        self.assertEqual([(k, v) for _, k, v in self.log],
                         [("speaking", A.strip()), ("command", "box"), ("speaking", B.strip()),
                          ("speaking", C.strip()), ("turn_done", self.sp.turn)])
        self.assertEqual(self.heard(), [VA, VB, VC])
        self.assertEqual(sum(len(b) for d in Speaker.opened for b in d.got), 3 * 40 * 576)
        self.assertEqual(len(Speaker.opened), 1)                # no closing and reopening between sentences
        self.assertFalse(self.sapi_calls)

    def test_starts_before_the_sentence_has_arrived(self):
        self.svc.plan = lambda t, k: {"n": 60, "gap": 0.1}      # takes 0.6 s to arrive
        self.assertLess(self.turn(A), 0.4)

    def test_device_change_reopens_between_sentences(self):
        self.svc.plan = lambda t, k: {"n": 100}
        self.sp.begin_turn()
        self.sp.add_text(A + B)
        self.sp.end_turn()
        self.assertTrue(self.until(lambda: Speaker.opened and Speaker.opened[0].got))
        self.patch(speech.audio_devices, "refresh", lambda *a, **k: setattr(speech.audio_devices, "_dirty", False))
        self.addCleanup(setattr, speech.audio_devices, "_dirty", False)
        speech.audio_devices.mark_dirty()
        self.assertTrue(self.until(lambda: self.seen("turn_done")))
        self.assertEqual([runs(np.concatenate(d.got)) for d in Speaker.opened], [[VA], [VB]])

    def test_unspeakable_text_is_not_an_outage(self):
        self.svc.plan = lambda t, k: {"error": OSError("asked for nothing")} if t == "✅" else {}
        self.turn("✅\n", C)
        self.assertEqual(self.svc.calls, [C.strip()])
        self.assertEqual(self.heard(), [VC])

    def test_no_audio_for_one_text_keeps_the_voice(self):
        err = edge_tts.exceptions.NoAudioReceived("nothing")
        self.svc.plan = lambda t, k: {"error": err} if t == B.strip() else {}
        self.turn(A, B, C)
        self.assertEqual(self.heard(), [VA, SAPI, VC])
        self.assertTrue(self.sp._edge_ok)
        self.assertEqual(self.seen("notice"), [])


class BadNetwork(Base):
    def test_slow_first_try_is_hedged(self):
        self.svc.plan = lambda t, k: {"first": 30 if k == 0 else 0.02}
        self.assertLess(self.turn(A), speech.PATIENCE)
        self.assertEqual(self.heard(), [VA])
        self.assertEqual(self.svc.calls, [A.strip()] * 2)
        self.assertTrue(self.until(lambda: self.svc.live == 0, 1), "the losing request kept running")

    def test_dead_silent_network_real_limits(self):
        for k, v in REAL.items():
            self.patch(speech, k, v)
        self.svc.plan = lambda t, k: {"first": 60}
        self.assertLess(self.turn(A, B, secs=8), REAL["PATIENCE"] + 0.3)
        self.assertEqual(self.heard(), [SAPI])
        self.assertEqual(self.seen("speaking"), [A.strip(), B.strip()])

    def test_caption_does_not_wait_for_a_late_voice(self):
        self.patch(speech, "CAPTION_LATE", 0.1)
        self.langs = set()                          # e.g. Hebrew on a PC without a Hebrew voice
        self.svc.plan = lambda t, k: {"first": 0.5}
        t0 = time.monotonic()
        first = self.turn(A)
        self.assertEqual(self.seen("speaking"), [A.strip()])        # once, not again when the sound comes
        self.assertLess(self.log[0][0] - t0, 0.3)
        self.assertGreater(first, 0.4)
        self.assertEqual(self.heard(), [VA])                        # late, but still spoken

    def test_refused_connection_goes_offline_at_once(self):
        self.svc.plan = lambda t, k: {"error": OSError("no route")}
        self.assertLess(self.turn(A, B, C), 0.4)
        self.assertEqual(self.heard(), [SAPI])
        self.assertFalse(self.sp._edge_ok)
        self.assertNotEqual(health.service_state("voice"), GOOD)
        calls = len(self.svc.calls)
        self.assertLess(self.turn(A, B, C), 0.2)                # known outage: no waiting at all
        self.assertEqual(len(self.svc.calls), calls)
        self.assertEqual(len(self.seen("notice")), 1)           # told once, not every sentence

    def test_recovers_by_itself(self):
        self.svc.plan = lambda t, k: {"error": OSError("no route")}
        self.turn(A)
        self.assertFalse(self.sp._edge_ok)
        self.svc.plan = lambda t, k: {}
        self.sp.warm()                                          # push-to-talk: look right away
        self.assertTrue(self.until(lambda: self.sp._edge_ok, 2))
        Speaker.opened = []
        self.turn(C)
        self.assertEqual(self.heard(), [VC])

    def test_probe_backs_off(self):
        self.svc.plan = lambda t, k: {"error": OSError("no route")}
        waits, real = [], asyncio.wait_for

        async def wait_for(aw, timeout):
            if timeout is not None and timeout >= 2 and getattr(aw, "__name__", "") == "wait":
                waits.append(timeout)
                timeout = 0.01
            return await real(aw, timeout)
        with mock.patch.object(speech.asyncio, "wait_for", wait_for):
            self.turn(A)
            self.assertTrue(self.until(lambda: len(waits) >= 8))
            self.sp._last_use = -1e6                            # nobody uses Buddy: stop asking
            self.assertTrue(self.until(lambda: self.sp._probing.done()))
        self.assertEqual(waits[:7], [2, 4, 8, 16, 32, 60, 60])

    def test_slow_first_sentence_then_online_takes_over(self):
        self.svc.plan = lambda t, k: {"first": 30} if t == A.strip() else {"first": 0.55}
        self.turn(A, B, C)
        self.assertEqual(self.heard(), [SAPI, VB, VC])          # one change of voice, not a robot to the end
        self.assertEqual(self.seen("notice"), [])

    def test_no_flapping_once_offline_mid_answer(self):
        self.svc.plan = lambda t, k: {"first": 30} if t == B.strip() else {}
        self.turn(A, B, C)
        self.assertEqual(self.heard(), [VA, SAPI])              # C was ready in the online voice, but stays offline
        self.assertEqual(self.sapi_calls, [B.strip(), C.strip()])
        self.assertEqual(len(self.seen("notice")), 1)

    def test_stall_resumes_where_it_stopped(self):
        self.svc.plan = lambda t, k: {"die": 25, "hang": True} if k == 0 else {}
        self.turn(A)
        self.assertEqual(self.heard(), [VA])
        self.assertEqual(sum(len(b) for d in Speaker.opened for b in d.got), 40 * 576)   # nothing twice or missing

    def test_stall_for_good_finishes_offline(self):
        self.svc.plan = lambda t, k: {"die": 25, "hang": True} if k == 0 else {"first": 60}
        t0 = time.monotonic()
        self.turn(A)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(self.heard(), [VA, SAPI])
        self.assertTrue(A.strip().endswith(self.sapi_calls[0]) and self.sapi_calls[0] != A.strip())

    def test_language_without_offline_voice_shows_text(self):
        self.svc.plan = lambda t, k: {"first": 60}
        self.patch(speech, "reading_time", lambda t: 0.05)
        self.assertEqual(self.turn(HEB), -1.0)                  # silent, but captioned and not stuck
        self.assertEqual(self.seen("speaking"), [HEB])
        self.assertEqual(self.sapi_calls, [])


class Stopping(Base):
    def test_silent_fast_and_requests_cancelled(self):
        Speaker.speed = 1.0
        self.svc.plan = lambda t, k: {"n": 400} if t == A.strip() else {"first": 30}
        self.sp.begin_turn()
        self.sp.add_text(A + B + C + B.replace("second", "fourth") + C.replace("third", "fifth"))
        self.assertTrue(self.until(lambda: Speaker.opened and len(Speaker.opened[0].got) > 3 and self.svc.live >= 2))
        t0 = time.monotonic()
        self.sp.stop()
        self.assertTrue(self.until(lambda: Speaker.opened[0].aborted, 1))
        self.assertLess(Speaker.opened[0].aborted - t0, 0.06)
        self.assertTrue(self.until(lambda: self.svc.live == 0, 1), "requests survived stop()")
        self.assertFalse(self.sp.busy())
        self.svc.plan = lambda t, k: {}
        self.assertLess(self.turn("The next answer is not held up. "), 0.3)

    def test_nothing_stale_reaches_the_app(self):
        """stop() on the GUI thread also drops what the player had already announced."""
        for _ in range(15):
            self.sp.begin_turn()
            self.sp.add_command("old")
            time.sleep(random.random() * 0.004)
            self.sp.stop()
            self.log.clear()
            QA.processEvents()
            self.assertEqual(self.seen("command"), [])

    def test_stop_then_speak_repeatedly(self):
        for i in range(12):
            self.sp.say(f"Line number {i} gets interrupted.")
            self.until(lambda: False, random.random() * 0.05)
        last = "This last line is heard."
        self.log.clear()
        self.sp.say(last)
        self.assertTrue(self.until(lambda: self.seen("turn_done")))
        self.assertEqual(self.seen("speaking"), [last])
        self.assertEqual(int(Speaker.opened[-1].got[-1][0]), value(last))
        self.assertEqual(speech.audio_devices._active, 0)

    def test_replay_after_interruption(self):
        Speaker.speed = 1.0
        self.svc.plan = lambda t, k: {"first": 0.01 if t == A.strip() or k else 30}
        self.sp.begin_turn()
        self.sp.add_text(A + B)
        self.sp.end_turn()
        self.assertTrue(self.until(lambda: Speaker.opened and Speaker.opened[0].got))
        self.sp.stop()
        self.until(lambda: self.svc.live == 0, 1)
        Speaker.opened, Speaker.speed = [], 10.0
        self.sp.replay()
        self.assertTrue(self.until(lambda: self.seen("turn_done")))
        self.assertEqual(self.heard(), [VA, VB])


class Cache(Base):
    def test_repeat_needs_no_network(self):
        self.turn(A)
        self.turn(A)
        self.assertEqual(self.svc.calls, [A.strip()])
        self.assertEqual(self.heard(), [VA])

    def test_key_has_voice_and_rate(self):
        self.turn(A)
        self.s.speech_rate += 10
        self.turn(A)
        self.s.voice_en = speech.VOICES["en"][1]
        self.turn(A)
        self.assertEqual(len(self.svc.calls), 3)
        self.assertEqual(self.svc.voice, speech.VOICES["en"][1])

    def test_bounded_and_short_phrases_only(self):
        self.sp.CACHE_SAMPLES = 24000 * 2
        st = speech.PCMStream.of(np.ones(24000, np.int16))
        for i in range(5):
            self.sp._remember(("v", 0, f"p{i}"), st)
        self.sp._remember(("v", 0, "x" * 121), st)
        self.assertEqual([k[2] for k in self.sp._cache], ["p3", "p4"])

    def test_broken_audio_is_not_remembered(self):
        self.svc.plan = lambda t, k: {"die": 25} if k < 2 else {}
        self.turn(A)
        self.assertEqual(len(self.sp._cache), 0)

    def test_prefetched_line_works_offline(self):
        self.sp.prefetch([A, B])
        self.assertTrue(self.until(lambda: len(self.sp._cache) == 2, 3))
        self.sp._edge_ok = False
        self.turn(A)
        self.assertEqual(self.heard(), [VA])


class FakeWs:
    def __init__(self, fail=False):
        self.closed, self.fail = False, fail

    async def close(self):
        self.closed = True


class SpareConnections(Base):
    def _run(self, fail):
        self.patch(speech, "HEDGE", 3)
        self.patch(speech, "LINGER", 0.3)
        made = []

        async def connect():
            made.append(FakeWs())
            return made[-1]

        async def speak(ws, text, voice, rate):
            if fail:
                raise ConnectionError("stale")
            for f in frames(text, 40):
                yield f
        self.patch(self.sp._spares, "_connect", connect)
        self.patch(self.sp._spares, "speak", speak)
        self.sp.warm()
        self.assertTrue(self.until(lambda: len(self.sp._spares.items) == 2, 3))
        self.turn(A)
        self.assertEqual(self.heard(), [VA])
        self.assertTrue(self.until(lambda: not self.sp._spares.items, 5), "spares are kept after the answer")
        return made

    def test_used_when_ready(self):
        self._run(fail=False)
        self.assertEqual(self.svc.calls, [])

    def test_stale_one_falls_back(self):
        self._run(fail=True)
        self.assertEqual(self.svc.calls, [A.strip()])

    def test_no_connections_without_warm(self):
        self.patch(self.sp._spares, "_connect", mock.Mock(side_effect=AssertionError("network")))
        self.turn(A)
        self.assertIsNone(self.sp._spares.task)


class Pieces(unittest.TestCase):
    def test_mp3_step_by_step_equals_whole(self):
        vals = [bytes([255, 243, 100, 196, 0, i + 1]).ljust(144, b"\0") for i in range(90)]
        whole = b"".join(vals)
        with mock.patch.object(speech, "_decode_mp3", fake_decode):
            for size in (7, 720, 5000):
                m = speech._Mp3()
                out = [m.feed(whole[i:i + size]) for i in range(0, len(whole), size)] + [m.feed(final=True)]
                self.assertTrue(np.array_equal(np.concatenate(out), fake_decode(whole)))

    def test_real_decoder_on_silence(self):
        m = speech._Mp3()
        data = (b"\xff\xf3\x64\xc4" + bytes(140)) * 30
        got = sum(len(m.feed(data[i:i + 720])) for i in range(0, len(data), 720)) + len(m.feed(final=True))
        self.assertEqual(got, 30 * 576)

    def test_trim(self):
        rnd, loud = random.Random(1), np.full(3000, 5000, np.int16)
        pcm = np.concatenate([np.zeros(n, np.int16) if n else loud for n in (4000, 0, 9000, 0, 20000)])
        for _ in range(20):
            t, out, i = speech._Trim(0.25), [], 0
            while i < len(pcm):
                n = rnd.randint(1, 6000)
                out.append(t.feed(pcm[i:i + n]))
                i += n
            got = np.concatenate(out + [t.feed(pcm[:0], final=True)])
            self.assertTrue(np.array_equal(got[-(15000 + 6000):], pcm[4000:4000 + 15000 + 6000]))
            self.assertLessEqual(len(got), 15000 + 6000 + 480)

    def test_rest_of(self):
        t = "one two three four five six seven"
        self.assertEqual(speech.rest_of(t, 0), t)
        self.assertEqual(speech.rest_of(t, 1), "four five six seven")
        self.assertEqual(speech.rest_of(t, 60), "")


def splits(text, rnd):
    i = 0
    while i < len(text):
        n = rnd.choice((1, 2, 3, 5, 9, 25, 80))
        yield text[i:i + n]
        i += n


class Protocol(unittest.TestCase):
    ANSWER = ('@mode explain\nTo change that, open the Settings window and then pick the second item from the top.\n'
              '# Heading\n- a **bold** bullet, with `code`\n1. first\n@scene {"title":"T","nodes":[{"id":"a"},\n'
              '{"id":"b"}]}\nקודם כול, פותחים את חלון ההגדרות ובוחרים את השורה השנייה.\n@show a,b @focus a\n'
              '@bogus {"x":1}\n@point {"x":10,"y":20,"text":"Save"}\n2.\nDone - really; [link](http://x) end')

    def test_parser_same_for_any_split(self):
        def parse(pieces):
            p, ev = StreamParser(), []
            for c in pieces:
                ev += p.feed(c)
            return merge_speech(ev + p.flush()), p.errors
        text = self.ANSWER.replace("[link](http://x)", "link")      # (a link cut in two is spoken as it is)
        whole, rnd = parse([text]), random.Random(2)
        for _ in range(150):
            self.assertEqual(parse(splits(text, rnd)), whole)

    def test_chunker_same_for_any_split(self):
        rnd = random.Random(3)
        texts = ["If the window is closed, open it again from the Start menu. Then wait a moment. Next, press the "
                 "big button on the right side, because nothing is saved until you do that. Bye.",
                 "You can make the text on the whole screen larger from the display page and the change applies "
                 "immediately to every window. Done.", "כדי לשנות את זה, צריך לפתוח את חלון ההגדרות ולבחור שפה. זהו."]
        for t in texts:
            def cut(pieces):
                c, out = SentenceChunker(), []
                for p in pieces:
                    out += c.feed(p)
                return out + c.flush()
            whole = cut([t])
            self.assertEqual(" ".join(whole), t)
            self.assertLessEqual(len(whole[0]), 72)
            for _ in range(100):
                self.assertEqual(cut(splits(t, rnd)), whole)

    def test_first_clause(self):
        def first(t):
            return SentenceChunker().feed(t)[0]
        self.assertEqual(first("Click the File menu, then Save. "), "Click the File menu, then Save.")
        self.assertEqual(first("When the window opens, look for the green button near the top. "),
                         "When the window opens,")
        self.assertEqual(first("Sure, that works, and here is how you do it on your own computer. "),
                         "Sure, that works,")
        self.assertEqual(first("It costs 1,000,000 dollars more than last year. "),
                         "It costs 1,000,000 dollars more than last year.")
        c = SentenceChunker()
        c.feed("You can make the text on the whole screen larger from here and the change applies immediately to "
               "every open window. ")
        self.assertTrue(c.soft)


if __name__ == "__main__":
    unittest.main()
