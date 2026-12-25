"""Speed and safety of the input side: microphone races, the adaptive tail, speech recognition, screenshots.

No microphone, GPU, model or screen is used: sounddevice, faster-whisper and the grabber are replaced by fakes.
"""
import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp()          # never touch the real settings and log
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from claudebuddy import audio_devices as ad  # noqa: E402
from claudebuddy import audio_in, capture, net, screen, stepwatch, stt  # noqa: E402

RATE = 16000
BLOCK = int(RATE * audio_in.BLOCK_S)


class FakeMic:
    """InputStream stand-in. gate: start() blocks until it is set, like a Bluetooth headset waking up."""
    made: list = []

    def __init__(self, callback=None, gate=None, **k):
        self.cb, self.gate = callback, gate
        self.active = self.opening = self.closed = False
        self.starting = threading.Event()
        FakeMic.made.append(self)

    def start(self):
        self.starting.set()
        if self.gate is not None:
            self.gate.wait(5)
        self.active = True

    def say(self, value: float, seconds: float):
        for _ in range(round(seconds / audio_in.BLOCK_S)):
            self.cb(np.full((BLOCK, 1), value, np.float32), BLOCK, None, None)

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


class MicBase(unittest.TestCase):
    def setUp(self):
        FakeMic.made = []
        ad._active, ad._dirty = 0, False
        self.gate = None
        self.devices = [{"name": "Headset", "max_input_channels": 1, "hostapi": 0, "default_samplerate": float(RATE)}]
        self.live = list(self.devices)          # what PortAudio would find if it looked again
        self.reloads = 0

        def reload():
            self.reloads += 1
            self.devices[:] = self.live
        for name, new in (("_terminate", lambda: None), ("_initialize", reload),
                          ("query_devices", lambda i=None, **k: self.devices if i is None else self.devices[i]),
                          ("query_hostapis", lambda *a: [{"name": "Windows WASAPI"}]),
                          ("default", types.SimpleNamespace(device=[0, 0])),
                          ("InputStream", lambda **k: FakeMic(gate=self.gate, **k))):
            p = mock.patch.object(ad.sd, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.r = audio_in.Recorder()

    def start_in_background(self, take=None):
        out = []
        th = threading.Thread(target=lambda: out.append(self.r.start("", take)))
        th.start()
        return th, out

    def slow_open(self):
        """start() on a worker, stuck in opening the device."""
        self.gate = threading.Event()
        th, out = self.start_in_background(self.r.arm())
        for _ in range(500):
            if FakeMic.made and FakeMic.made[0].starting.wait(0.01):
                break
        return th, out

    def assert_mic_off(self):
        self.assertTrue(all(m.closed for m in FakeMic.made))
        self.assertEqual(ad._active, 0)
        self.assertIsNone(self.r.stream)


class RecorderRaceTests(MicBase):
    def test_records_from_the_first_block(self):
        self.assertTrue(self.r.start())
        FakeMic.made[0].say(0.5, 0.3)
        self.assertGreater(self.r.level, 0)
        audio = self.r.stop(tail=0)
        self.assertEqual(len(audio), RATE * 0.3)
        self.assertEqual(self.r.level, 0)
        self.assert_mic_off()

    def test_cancel_while_opening(self):
        th, out = self.slow_open()
        self.r.cancel()
        self.gate.set()
        th.join(5)
        self.assertEqual(out, [False])
        self.assertEqual(self.r.error, "")      # nothing to complain about
        self.assert_mic_off()
        FakeMic.made[0].say(0.5, 0.3)           # a last block still in flight
        self.assertEqual(len(self.r.stop(tail=0)), 0)

    def test_stop_while_opening_returns_at_once(self):
        th, out = self.slow_open()
        t = time.monotonic()
        audio = self.r.stop()
        self.assertLess(time.monotonic() - t, 0.2)
        self.assertEqual(len(audio), 0)
        self.assertTrue(self.r.late)
        self.gate.set()
        th.join(5)
        self.assertEqual(out, [False])
        self.assertEqual(self.r.error, "")
        self.assert_mic_off()

    def test_released_before_the_worker_even_ran(self):
        for end in (self.r.cancel, self.r.stop):
            take = self.r.arm()
            end()
            self.assertFalse(self.r.start("", take))
        self.assertEqual(FakeMic.made, [])      # the mic was never touched
        self.assertEqual(ad._active, 0)

    def test_cancel_during_the_tail_forgets_everything(self):
        self.r.start()
        FakeMic.made[0].say(0.5, 1)
        out = []
        th = threading.Thread(target=lambda: out.append(self.r.stop(tail=3)))
        t = time.monotonic()
        th.start()
        time.sleep(0.05)
        self.r.cancel()
        th.join(5)
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual(len(out[0]), 0)
        self.assert_mic_off()

    def test_second_press_during_the_tail_keeps_both_recordings_apart(self):
        self.r.start()
        FakeMic.made[0].say(0.5, 0.9)
        out = []
        th = threading.Thread(target=lambda: out.append(self.r.stop(tail=3)))
        th.start()
        while not self.r._take.stopping:
            time.sleep(0.001)
        self.assertTrue(self.r.start())
        th.join(1)                              # the tail is cut short, the words are kept
        self.assertEqual(len(out[0]), round(RATE * 0.9))
        self.assertTrue(np.all(out[0] == 0.5))
        FakeMic.made[1].say(0.25, 0.6)
        second = self.r.stop(tail=0)
        self.assertEqual(len(second), round(RATE * 0.6))
        self.assertTrue(np.all(second == 0.25))
        self.assert_mic_off()

    def test_press_without_release_closes_the_old_mic(self):
        self.r.start()
        self.r.start()
        self.assertTrue(FakeMic.made[0].closed)
        self.assertEqual(ad._active, 1)
        self.r.cancel()
        self.assert_mic_off()

    def test_stop_and_cancel_without_start(self):
        self.assertEqual(len(self.r.stop()), 0)
        self.r.cancel()
        self.assertEqual(ad._active, 0)

    def test_failed_start_closes_the_stream(self):
        with mock.patch.object(FakeMic, "start", side_effect=RuntimeError("Insufficient memory")):
            self.assertFalse(self.r.start())
        self.assertIn("Insufficient memory", self.r.error)
        self.assertEqual(len(FakeMic.made), 2)
        self.assert_mic_off()

    def test_hammering_never_leaks(self):
        """Presses, releases and cancels at random moments from different threads."""
        rng = np.random.default_rng(1)
        for i in range(120):
            take = self.r.arm()
            th, _ = self.start_in_background(take)
            time.sleep(float(rng.uniform(0, 0.002)))
            (self.r.cancel if i % 2 else lambda: self.r.stop(tail=0))()
            th.join(5)
            self.assertEqual(ad._active, 0)
        self.assert_mic_off()


class DeviceTests(MicBase):
    def test_new_mic_is_used_after_a_change(self):
        self.r.start()
        self.r.cancel()
        self.live = [dict(self.devices[0], name="New headset")]
        self.r.start()
        self.assertEqual((self.r.device_name, self.reloads), ("Headset", 0))    # nobody told us: no reload
        self.r.cancel()
        ad.mark_dirty()
        self.r.start()
        self.assertEqual((self.r.device_name, self.reloads), ("New headset", 1))
        self.r.cancel()

    def test_reload_waits_for_the_interrupted_voice(self):
        self.live = [dict(self.devices[0], name="New headset")]
        ad.stream_opened()                      # Buddy is still talking...
        ad.mark_dirty()
        threading.Timer(0.05, ad.stream_closed).start()     # ...and stops because the user pressed the key
        self.assertTrue(self.r.start())
        self.assertEqual(self.r.device_name, "New headset")
        self.r.cancel()

    def test_voice_that_keeps_playing_does_not_block_the_mic(self):
        ad.stream_opened()
        ad.mark_dirty()
        t = time.monotonic()
        self.assertTrue(self.r.start())
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual(self.reloads, 0)
        self.r.cancel()
        ad.stream_closed()

    def test_list_mics(self):
        self.assertEqual(audio_in.list_mics(), ["Headset"])
        self.assertEqual(ad._active, 0)

    def test_watcher_reloads_once_off_the_gui_thread(self):
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication.instance() or QCoreApplication([])
        w = ad.DeviceWatcher()
        w.timer.stop()
        w.SETTLE_MS = 10
        w._soon.setInterval(10)
        w._last = {"mic": "old", "speaker": "old"}
        w._default = lambda kind: "new " + kind
        seen, threads = [], []
        w.changed.connect(lambda kind, name: seen.append((kind, name)))
        real = ad.sd._initialize
        with mock.patch.object(ad.sd, "_initialize", lambda: (threads.append(threading.current_thread()), real())):
            for kind in ("mic", "speaker", "mic", "speaker"):       # one headset, a burst of notifications
                w._on_change(kind)
            end = time.monotonic() + 3
            while len(seen) < 2 and time.monotonic() < end:
                app.processEvents()
                time.sleep(0.002)
        self.assertEqual(seen, [("mic", "new mic"), ("speaker", "new speaker")])
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], threading.main_thread())
        w.deleteLater()

    @unittest.skipUnless(sys.platform == "win32", "COM is Windows only")
    def test_com_works_on_plain_threads(self):
        import ctypes
        ad.ensure_com()
        out = []

        def ask():
            kind, qualifier = ctypes.c_int(), ctypes.c_int()
            out.append(ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier)))
        th = threading.Thread(target=ask)
        th.start()
        th.join()
        self.assertEqual(out, [0])              # not CO_E_NOTINITIALIZED


class TailTests(MicBase):
    def tail_after(self, *sound) -> float:
        self.r.start()
        for value, secs in sound:
            FakeMic.made[-1].say(value, secs)
        t = time.monotonic()
        self.r.stop(tail=0.4)
        return time.monotonic() - t

    def test_ends_early_after_silence(self):
        self.assertLess(self.tail_after((0.001, 0.3), (0.2, 1), (0.001, 0.4)), 0.3)

    def test_full_tail_while_talking(self):
        self.assertGreaterEqual(self.tail_after((0.001, 0.3), (0.2, 1)), 0.39)

    def test_gap_inside_a_word_is_not_the_end(self):
        self.assertGreaterEqual(self.tail_after((0.001, 0.3), (0.2, 1), (0.001, 0.12)), 0.39)

    def test_unsure_means_the_full_tail(self):
        self.assertGreaterEqual(self.tail_after((0.001, 0.21)), 0.39)                   # too short
        self.assertEqual(audio_in.trailing_silence([0.05] * 40 + [0.2] * 40 + [0.05] * 40), 0)      # noisy room

    def test_quiet_last_consonant_counts_as_sound(self):
        rms = [0.0005] * 20 + [0.2] * 40 + [0.016] * 4
        self.assertEqual(audio_in.trailing_silence(rms), 0)
        self.assertAlmostEqual(audio_in.trailing_silence(rms + [0.0005] * 7), 0.21)

    def test_words_during_the_tail_are_kept(self):
        self.r.start()
        m = FakeMic.made[0]
        m.say(0.2, 0.9)
        threading.Timer(0.05, m.say, (0.3, 0.09)).start()
        audio = self.r.stop(tail=0.25)
        self.assertEqual(len(audio), round(RATE * 0.99))
        self.assertAlmostEqual(float(audio[-1]), 0.3, places=5)


# ------------------------------------------------------------------ speech recognition
class FakeWhisper:
    """The parts of faster_whisper.WhisperModel that Buddy relies on (1.2.x), counting encoder runs."""
    fail_on: tuple = ()
    made: list = []
    probs = [("<|ru|>", 0.6), ("<|he|>", 0.3), ("<|en|>", 0.1)]

    def __init__(self, source, device="", **k):
        FakeWhisper.made.append((source, device))
        if source in self.fail_on or device in self.fail_on:
            raise RuntimeError("can't load")
        self.encodes, self.decoded_with = 0, None
        self.feature_extractor = types.SimpleNamespace(nb_max_frames=3000, mel_filters=np.zeros((4, 201)))
        self.model = types.SimpleNamespace(detect_language=lambda enc: [self.probs])

    def encode(self, features):
        self.encodes += 1
        return ("encoded", float(features.sum()))

    def detect_language(self, audio=None, features=None, **kw):
        self.encode(np.ones((4, 3000)))
        return "ru", 0.6, [(t[2:-2], p) for t, p in self.probs]

    def transcribe(self, audio, language=None, **kw):
        frames = len(audio) // 160
        features = np.random.default_rng(0).random((4, frames + 1), np.float32)
        probs = None
        if language is None:
            language, _, probs = self.detect_language(features=features)

        def segments():
            for seek in range(0, frames, 3000):
                part = features[:, seek:min(seek + 3000, frames)]
                self.decoded_with = self.encode(np.pad(part, ((0, 0), (0, 3000 - part.shape[1]))))
                yield types.SimpleNamespace(text=f" {language}{seek}", no_speech_prob=0.0)
        return segments(), types.SimpleNamespace(language=language, all_language_probs=probs)


class SttTests(unittest.TestCase):
    def setUp(self):
        FakeWhisper.fail_on, FakeWhisper.made = (), []
        self.tmp = tempfile.mkdtemp()
        self.downloads = []
        fw = types.ModuleType("faster_whisper")
        fw.WhisperModel = FakeWhisper
        fw.utils = types.ModuleType("faster_whisper.utils")
        fw.utils.download_model = self._download
        fw.audio = types.ModuleType("faster_whisper.audio")
        fw.audio.pad_or_trim = lambda a, length=3000: np.pad(a, ((0, 0), (0, length - a.shape[1])))
        mods = {"faster_whisper": fw, "faster_whisper.utils": fw.utils, "faster_whisper.audio": fw.audio,
                "ctranslate2": types.SimpleNamespace(get_cuda_device_count=lambda: 1)}
        for p in (mock.patch.dict(sys.modules, mods), mock.patch.object(stt, "_add_cuda_dll_dirs"),
                  mock.patch.object(stt, "MODELS_DIR", self.tmp)):
            p.start()
            self.addCleanup(p.stop)

    def _download(self, name, local_files_only=False, cache_dir=None):
        self.downloads.append(local_files_only)
        if not os.path.isdir(os.path.join(self.tmp, "snap")):
            raise FileNotFoundError("not in the cache")
        return os.path.join(self.tmp, "snap")

    def have_model(self, files=stt.MODEL_FILES):
        os.makedirs(os.path.join(self.tmp, "snap"))
        for f in files:
            open(os.path.join(self.tmp, "snap", f), "w").close()
        return os.path.join(self.tmp, "snap")

    def load(self):
        t = stt.Transcriber()
        done = []
        t._load(done.append)
        self.assertEqual(done, [t.model is not None])
        return t

    def test_downloaded_model_loads_without_the_internet(self):
        path = self.have_model()
        t = self.load()
        self.assertEqual(FakeWhisper.made, [(path, "cuda")])        # a folder: the hub is never asked
        self.assertEqual(self.downloads, [True])
        self.assertEqual(t.device, "cuda")

    def test_missing_or_partial_model_is_downloaded(self):
        self.load()
        self.have_model(files=("config.json",))
        self.load()
        self.assertEqual(FakeWhisper.made, [("large-v3-turbo", "cuda")] * 2)

    def test_broken_files_are_repaired_online(self):
        path = self.have_model()
        FakeWhisper.fail_on = (path,)
        t = self.load()
        self.assertEqual(FakeWhisper.made, [(path, "cuda"), (path, "cpu"), ("large-v3-turbo", "cuda")])
        self.assertIsNotNone(t.model)

    def test_no_gpu_and_nothing_works(self):
        FakeWhisper.fail_on = ("cuda",)
        self.assertEqual(self.load().device, "cpu")
        FakeWhisper.fail_on = ("cuda", "cpu")
        t = self.load()
        self.assertTrue(t.ready.is_set())
        self.assertEqual(t.status, "speech recognition unavailable")

    def test_one_encoder_run_and_restricted_language(self):
        t = self.load()
        t.model.encodes = 0
        text, lang = t.transcribe(np.full(RATE * 2, 0.6, np.float32))
        self.assertEqual((text, lang), ("he0", "he"))               # not Russian, though that scored higher
        self.assertEqual(t.model.encodes, 1)

    def test_long_audio_encodes_each_part(self):
        t = self.load()
        t.model.encodes = 0
        text, _ = t.transcribe(np.full(RATE * 65, 0.6, np.float32))
        self.assertEqual(text, "he0 he3000 he6000")
        self.assertEqual(t.model.encodes, 3)

    def test_falls_back_to_two_passes(self):
        t = self.load()
        with mock.patch.object(t.model.model, "detect_language", side_effect=AttributeError("changed")):
            self.assertEqual(t.transcribe(np.full(RATE * 2, 0.6, np.float32)), ("he0", "he"))
        self.assertFalse(t._one_pass)
        self.assertEqual(t.transcribe(np.full(RATE * 2, 0.6, np.float32)), ("he0", "he"))

    def test_warm_up_really_decodes(self):
        self.assertIsNotNone(self.load().model.decoded_with)

    def test_wake_only_after_idling(self):
        t = self.load()
        ran = threading.Event()
        with mock.patch.object(t.model, "encode", side_effect=lambda f: ran.set()):
            t._used_at = time.monotonic()
            t.wake()
            self.assertFalse(ran.wait(0.1))
            t._used_at -= stt.WAKE_AFTER_S + 1
            t.wake()
            self.assertTrue(ran.wait(2))
        self.assertFalse(t._lock.locked() and not t._lock.acquire(timeout=1))


# ------------------------------------------------------------------ screenshots
def picture(w: int, h: int) -> Image.Image:
    rng = np.random.default_rng(5)
    small = Image.fromarray(rng.integers(0, 255, (h // 8, w // 8, 3), np.uint8), "RGB")
    return small.resize((w, h), Image.NEAREST)


MONS = [{"device": "A", "left": 0, "top": 0, "width": 2560, "height": 1440, "primary": True},
        {"device": "B", "left": 2560, "top": -100, "width": 1920, "height": 1080, "primary": False},
        {"device": "C", "left": -800, "top": 0, "width": 800, "height": 600, "primary": False},
        {"device": "D", "left": 0, "top": 1440, "width": 800, "height": 600, "primary": False}]


class CaptureTests(unittest.TestCase):
    def setUp(self):
        net.health.reset()
        self.addCleanup(net.health.reset)
        for p in (mock.patch.object(screen, "grab_rect", lambda left, top, w, h: picture(w, h)),
                  mock.patch.object(capture.winutil, "monitors", lambda: [dict(m) for m in MONS]),
                  mock.patch.object(capture.winutil, "cursor_pos", lambda: (3000, 500))):
            p.start()
            self.addCleanup(p.stop)

    def test_structure(self):
        out = []
        th = threading.Thread(target=lambda: out.append(capture.capture_screens(1568)))     # any thread
        th.start()
        th.join(10)
        infos, shots = out[0]
        self.assertEqual([shots[i].device for i in (1, 2, 3)], ["B", "A", "C"])     # the cursor's first, max 3
        self.assertEqual([list(i) for i in infos], [["n", "w", "h", "primary", "cursor"]] * 3)
        self.assertEqual([i["n"] for i in infos], [1, 2, 3])
        self.assertEqual([i["primary"] for i in infos], [True, False, False])
        self.assertEqual([i["cursor"] is None for i in infos], [False, True, True])
        self.assertEqual((infos[1]["w"], infos[1]["h"]), (1024, 576))
        self.assertEqual((infos[2]["w"], infos[2]["h"]), (800, 600))
        for i in infos:
            im = Image.open(io.BytesIO(shots[i["n"]].jpeg))
            self.assertEqual(im.size, (i["w"], i["h"]))

    def test_coordinates_round_trip(self):
        infos, shots = capture.capture_screens(1568)
        x, y = shots[1].to_phys(*infos[0]["cursor"])
        self.assertLessEqual(abs(x - 3000), shots[1].scale)
        self.assertLessEqual(abs(y - 500), shots[1].scale)
        for sh in shots.values():
            px, py = sh.to_phys(*sh.from_phys(sh.phys_left + 123, sh.phys_top + 45))
            self.assertAlmostEqual(px, sh.phys_left + 123, places=6)
            self.assertAlmostEqual(py, sh.phys_top + 45, places=6)

    def test_smaller_upload_on_a_bad_connection(self):
        good = capture.grab(0, 0, 2560, 1440)
        net.health.note_ok("claude", 30)
        slow = capture.grab(0, 0, 2560, 1440)
        for _ in range(2):
            net.health.note_fail("claude")
        self.assertEqual(net.health.state(), net.OFFLINE)
        off = capture.grab(0, 0, 2560, 1440)
        self.assertLess(len(slow.jpeg), len(good.jpeg) * 0.8)
        self.assertEqual(len(off.jpeg), len(slow.jpeg))
        self.assertEqual((slow.img_w, slow.img_h, slow.scale), (good.img_w, good.img_h, good.scale))

    def test_threaded_resize_gives_the_same_picture(self):
        im = picture(2560, 1440)
        for size in ((1430, 804), (1024, 576), (1429, 803)):
            a, b = (np.asarray(x, np.int16) for x in (capture._shrink(im, size), im.resize(size, Image.LANCZOS)))
            self.assertLessEqual(int(np.abs(a - b).max()), 1)       # (rounding)
            self.assertLess(float(np.mean(a != b)), 0.001)

    def test_black_and_tiny(self):
        with mock.patch.object(screen, "grab_rect", lambda *a: Image.new("RGB", a[2:])):
            self.assertRaises(RuntimeError, capture.grab, 0, 0, 2560, 1440)
        self.assertRaises(ValueError, capture.grab, 0, 0, 4, 4)

    def test_off_gui_only_where_it_is_safe(self):
        for linux in (True, False):
            with mock.patch.object(capture, "IS_LINUX", linux):
                self.assertEqual(capture.can_capture_off_gui(), not linux)


class FakeGrabber:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def grab(self, m):
        w, h = m["width"], m["height"]
        px = np.random.default_rng(w).integers(0, 255, (h, w, 4), np.uint8)
        return types.SimpleNamespace(width=w, height=h, size=(w, h), raw=bytearray(px.tobytes()))


class SmallGrayTests(unittest.TestCase):
    def test_same_as_through_an_image(self):
        with mock.patch.object(screen, "_mss", FakeGrabber), mock.patch.object(screen, "fast", lambda: True):
            for w, h, step in ((640, 360, 8), (641, 363, 8), (100, 50, 4)):
                img = screen.grab_rect(5, 6, w, h)
                want = stepwatch.small_gray(img.tobytes("raw", "BGRX"), w, h, step)
                got = screen.grab_small_gray(5, 6, w, h, step)
                self.assertEqual((got.shape, got.dtype), (want.shape, want.dtype))
                self.assertTrue(np.array_equal(got, want))

    def test_wayland_goes_through_the_portal(self):
        im = picture(160, 80)
        with mock.patch.object(screen, "fast", lambda: False), mock.patch.object(screen, "grab_rect", lambda *a: im):
            got = screen.grab_small_gray(0, 0, 160, 80)
        self.assertTrue(np.array_equal(got, stepwatch.small_gray(im.tobytes("raw", "BGRX"), 160, 80)))


if __name__ == "__main__":
    unittest.main()
