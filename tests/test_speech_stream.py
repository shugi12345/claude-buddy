"""Streaming voice playback: starts on the first slice, plays every sample once and in order (fake speaker)."""
import os
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy import speech  # noqa: E402
from claudebuddy.config import Settings  # noqa: E402


class FakeOut:
    written = []

    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, b):
        FakeOut.written.append(b.reshape(-1).copy())

    def abort(self):
        pass


class StreamTests(unittest.TestCase):
    def setUp(self):
        FakeOut.written = []
        s = Settings()
        s.speak_answers = True
        self.sp = speech.SpeechOut(s)
        p = mock.patch.object(speech.sd, "OutputStream", FakeOut)
        p.start()
        self.addCleanup(p.stop)

    def test_plays_while_arriving(self):
        st = speech.PCMStream(24000)
        data = (np.arange(24000 * 2) % 30000).astype(np.int16)

        def feed():
            for k in range(0, len(data), 6000):
                st.add(data[k:k + 6000])
                time.sleep(0.05)
            st.finish()
        threading.Thread(target=feed, daemon=True).start()
        t0 = time.monotonic()
        st.wait_for(6000, 5)
        self.assertLess(time.monotonic() - t0, 0.5)      # started on the first slice
        self.sp._play_stream(st, self.sp.gen)
        out = np.concatenate(FakeOut.written)
        self.assertTrue(np.array_equal(out, data))

    def test_stop_interrupts(self):
        st = speech.PCMStream(24000)
        st.add(np.zeros(24000 * 5, np.int16))
        threading.Timer(0.05, self.sp.stop).start()
        g = self.sp.gen
        with mock.patch.object(FakeOut, "write", lambda self, b: time.sleep(0.01)):
            t0 = time.monotonic()
            self.sp._play_stream(st, g)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_failed_stream_ends(self):
        st = speech.PCMStream()
        st.finish(failed=True)
        self.assertTrue(st.wait_for(100, 0.1))
        self.assertTrue(st.failed)


if __name__ == "__main__":
    unittest.main()


class PlayerTests(unittest.TestCase):
    def test_turn_plays_all_sentences_in_order(self):
        FakeOut.written = []
        s = Settings()
        s.speak_answers = True
        sp = speech.SpeechOut(s)
        import asyncio

        async def fake_edge(text, stream):
            n = len(text) * 100
            val = 1000 + len(text)
            for k in range(0, n, 1200):                    # arrives in slices, a bit slower than real time
                await asyncio.sleep(0.01)
                stream.add(np.full(min(1200, n - k), val, np.int16), 24000)
            return stream.all(), 24000
        spoken, done = [], threading.Event()
        sp.speaking.connect(lambda t: spoken.append(t))
        sp.turn_done.connect(lambda n: done.set())
        with mock.patch.object(speech.sd, "OutputStream", FakeOut), mock.patch.object(sp, "_edge", fake_edge):
            sp.begin_turn()
            sp.add_text("First sentence here. ")
            sp.add_text("And a second, longer sentence follows right after it. ")
            sp.end_turn()
            from PySide6.QtCore import QCoreApplication
            qa = QCoreApplication.instance() or QCoreApplication([])
            end = time.monotonic() + 10
            while not done.is_set() and time.monotonic() < end:
                qa.processEvents()
                time.sleep(0.01)
            self.assertTrue(done.is_set())
        self.assertEqual(len(spoken), 2)
        out = np.concatenate(FakeOut.written)
        vals = [v for i, v in enumerate(out) if i == 0 or out[i - 1] != v]
        self.assertEqual(vals, [1000 + len(spoken[0]), 1000 + len(spoken[1])])
        self.assertEqual(len(out), (len(spoken[0]) + len(spoken[1])) * 100)
