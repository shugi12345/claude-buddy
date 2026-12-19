"""Device refresh while running: reload only when idle, recover from a mic/speaker that disappears."""
import os
import sys
import threading
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from claudebuddy import audio_devices as ad  # noqa: E402
from claudebuddy import audio_in, speech  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        ad._active = 0
        ad._dirty = False
        self.reloads = 0

        def term():
            self.reloads += 1
        p1 = mock.patch.object(ad.sd, "_terminate", side_effect=term)
        p2 = mock.patch.object(ad.sd, "_initialize")
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)


class RefreshTests(Base):
    def test_reload_only_when_changed(self):
        self.assertFalse(ad.refresh())
        ad.mark_dirty()
        self.assertTrue(ad.refresh())
        self.assertEqual(self.reloads, 1)
        self.assertFalse(ad.refresh())

    def test_no_reload_while_stream_open(self):
        with ad.using():
            ad.mark_dirty()
            self.assertFalse(ad.refresh())
            self.assertEqual(self.reloads, 0)
        self.assertTrue(ad.refresh())

    def test_open_reloads_first_if_changed(self):
        ad.mark_dirty()
        ad.stream_opened()
        self.assertEqual(self.reloads, 1)
        self.assertEqual(ad._active, 1)
        ad.stream_closed()
        ad.stream_closed()
        self.assertEqual(ad._active, 0)


class FakeOut:
    """OutputStream stand-in: the first one dies after `die_after` writes (headphones unplugged)."""
    made = []

    def __init__(self, die_after=None):
        self.die_after = die_after
        self.writes = []
        FakeOut.made.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, b):
        if self.die_after is not None and len(self.writes) >= self.die_after:
            raise RuntimeError("device unavailable")
        self.writes.append(len(b))

    def abort(self):
        pass


class PlaybackTests(Base):
    def test_resumes_on_new_device(self):
        FakeOut.made = []
        streams = iter([FakeOut(die_after=20), FakeOut()])
        out = speech.SpeechOut.__new__(speech.SpeechOut)
        out.gen = 0
        out._stop = threading.Event()
        out.level = mock.Mock()
        rate = 1000
        pcm = np.zeros(rate * 2, np.int16)
        with mock.patch.object(speech.sd, "OutputStream", side_effect=lambda **k: next(streams)):
            out._play(pcm, rate, 0)
        first, second = FakeOut.made
        self.assertEqual(sum(first.writes), 1000)
        # picks up half a second before where it broke, and plays to the end
        self.assertEqual(sum(second.writes), len(pcm) - (1000 - rate // 2))
        self.assertGreaterEqual(self.reloads, 1)
        self.assertEqual(ad._active, 0)


class FakeIn:
    def __init__(self, fail=False, **k):
        if fail:
            raise RuntimeError("Invalid device")
        self.active = True

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


DEVS = [{"name": "Headset", "max_input_channels": 1, "hostapi": 0, "default_samplerate": 48000.0}]


class MicTests(Base):
    def _patch(self, streams):
        ps = [mock.patch.object(audio_in, "pick_device", return_value=0),
              mock.patch.object(audio_in.sd, "query_devices", side_effect=lambda i=None, **k: DEVS[0] if i == 0 else DEVS),
              mock.patch.object(audio_in.sd, "InputStream", side_effect=lambda **k: next(streams))]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def test_retries_after_reload(self):
        calls = iter([True, False])
        self._patch(iter([]))
        with mock.patch.object(audio_in.sd, "InputStream",
                               side_effect=lambda **k: FakeIn(fail=next(calls))):
            r = audio_in.Recorder()
            self.assertTrue(r.start())
        self.assertEqual(self.reloads, 1)      # stale list was reloaded before the second try
        self.assertEqual(ad._active, 1)
        r.cancel()
        self.assertEqual(ad._active, 0)

    def test_unplugged_while_recording(self):
        s = FakeIn()
        self._patch(iter([s]))
        r = audio_in.Recorder()
        self.assertTrue(r.start())
        s.active = False                       # the device went away
        r.stop(tail=0)
        self.assertTrue(r.lost)
        self.assertEqual(ad._active, 0)
        self.assertTrue(ad._dirty)

    def test_no_mic(self):
        with mock.patch.object(audio_in, "pick_device", return_value=None):
            r = audio_in.Recorder()
            self.assertFalse(r.start())
        self.assertIn("No microphone", r.error)
        self.assertEqual(ad._active, 0)


if __name__ == "__main__":
    unittest.main()
