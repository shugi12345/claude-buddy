"""Local speech-to-text with faster-whisper. English + Hebrew, auto-detected. GPU if it works, else CPU."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time

import numpy as np

log = logging.getLogger(__name__)
MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
VAD = {"min_silence_duration_ms": 500}
MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")
WAKE_AFTER_S = 5.0          # the GPU drops to its idle clocks after a few seconds without work


def _add_cuda_dll_dirs():
    """pip's nvidia-cublas/cudnn wheels put DLLs in site-packages/nvidia/*/bin; make them loadable."""
    for base in sys.path:
        nv = os.path.join(base, "nvidia")
        if not os.path.isdir(nv):
            continue
        for sub in os.listdir(nv):
            if sys.platform != "win32":
                _preload_linux(os.path.join(nv, sub, "lib"))
                continue
            b = os.path.join(nv, sub, "bin")
            if os.path.isdir(b):
                try:
                    os.add_dll_directory(b)
                except OSError:
                    pass
                os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def _preload_linux(libdir: str):
    """Linux: CTranslate2 dlopens libcublas/libcudnn by name; preload pip's copies so they're found."""
    import ctypes
    import glob
    if not os.path.isdir(libdir):
        return
    for so in sorted(glob.glob(os.path.join(libdir, "lib*.so*"))):
        try:
            ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
        except OSError:
            pass


def local_model(name: str) -> str | None:
    """Folder of an already downloaded model, found without touching the internet (None = not complete)."""
    if os.path.isdir(name):
        return name
    try:
        from faster_whisper.utils import download_model
        path = download_model(name, local_files_only=True, cache_dir=MODELS_DIR)
    except Exception as e:  # noqa: BLE001
        log.info("speech model isn't downloaded yet (%s)", type(e).__name__)
        return None
    # an interrupted download leaves a folder without some of the files
    return path if all(os.path.isfile(os.path.join(path, f)) for f in MODEL_FILES) else None


def one_pass(base):
    """WhisperModel that picks the language among `langs` and decodes from the same encoder output.

    The encoder is most of the work, and detect_language() + transcribe() run it twice on the same audio.
    """
    from faster_whisper.audio import pad_or_trim

    class OnePassWhisper(base):
        langs: tuple = ()
        _kept = None            # (features, encoder output) of the detection, for the first decode

        def detect_language(self, audio=None, features=None, **kw):
            if features is None or not self.langs:
                return super().detect_language(audio=audio, features=features, **kw)
            self._kept = None
            frames = min(self.feature_extractor.nb_max_frames, features.shape[-1] - 1)   # as generate_segments does
            if frames < 1:
                return self.langs[0], 0.0, []       # nothing was said
            seg = pad_or_trim(features[:, :frames])
            enc = self.encode(seg)
            probs = [(token[2:-2], p) for token, p in self.model.detect_language(enc)[0]]
            p = dict(probs)
            lang = max(self.langs, key=lambda c: p.get(c, 0.0))
            self._kept = (seg, enc)
            return lang, p.get(lang, 0.0), probs

        def encode(self, features):
            kept, self._kept = self._kept, None
            if kept is not None and np.array_equal(kept[0], features):
                return kept[1]
            return super().encode(features)

    return OnePassWhisper


class Transcriber:
    def __init__(self, model_name: str = "large-v3-turbo", device: str = "auto"):
        self.model_name = model_name
        self.device_pref = device
        self.model = None
        self.device = ""
        self.ready = threading.Event()
        self.error = ""
        self.status = "not loaded"
        self._lock = threading.Lock()
        self._one_pass = True
        self._used_at = 0.0

    def load_async(self, on_done=None):
        threading.Thread(target=self._load, args=(on_done,), daemon=True).start()

    def _load(self, on_done=None):
        from faster_whisper import WhisperModel
        os.makedirs(MODELS_DIR, exist_ok=True)
        # The files on disk first: asking the hub costs up to 20 s on a bad connection. If they turn out to be
        # broken, the second round goes online, which repairs them.
        local = local_model(self.model_name)
        for source in ([local] if local else []) + [self.model_name]:
            if self._load_from(one_pass(WhisperModel), source):
                break
        if self.model is None:
            self.status = "speech recognition unavailable"
        self.ready.set()
        if on_done:
            on_done(self.model is not None)

    def _load_from(self, cls, source: str) -> bool:
        tries = []
        if self.device_pref in ("auto", "cuda"):
            tries.append(("cuda", "float16"))
        if self.device_pref in ("auto", "cpu"):
            tries.append(("cpu", "int8"))
        for dev, ctype in tries:
            try:
                if dev == "cuda":
                    _add_cuda_dll_dirs()
                    import ctranslate2
                    if ctranslate2.get_cuda_device_count() < 1:
                        continue
                self.status = f"loading speech model on {dev.upper()}…"
                t = time.time()
                m = cls(source, device=dev, compute_type=ctype, download_root=MODELS_DIR,
                        cpu_threads=min(8, max(4, (os.cpu_count() or 4) // 2)))      # (its default is 4)
                self._warm_up(m, dev)
                self.model, self.device = m, dev
                self.status = f"ready ({dev.upper()})"
                log.info("whisper %s loaded on %s in %.1fs", self.model_name, dev, time.time() - t)
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("whisper on %s failed: %s", dev, e)
                self.error = str(e)
        return False

    def _warm_up(self, m, dev: str):
        """Run everything a real question uses (voice detector, language, encoder, decoder), so the first one
        is as fast as the rest. It also proves the GPU really works."""
        self._run(m, dev, np.zeros(32000, np.float32), ("en", "he"), "")
        if dev != "cuda":
            return              # no start-up cost there worth 3 s of CPU before the first question
        noise = np.random.default_rng(0).normal(0, 0.05, 48000).astype(np.float32)
        self._run(m, dev, noise, ("en", "he"), "", vad_filter=False, temperature=0.0, max_new_tokens=24)

    def wake(self) -> None:
        """Call when the user starts talking: brings an idle GPU back to full speed by the time they stop."""
        if self.model is None or self.device != "cuda" or time.monotonic() - self._used_at < WAKE_AFTER_S:
            return
        self._used_at = time.monotonic()
        threading.Thread(target=self._wake, daemon=True).start()

    def _wake(self):
        if not self._lock.acquire(blocking=False):
            return                      # already transcribing
        try:
            fe = self.model.feature_extractor
            self.model.encode(np.zeros((fe.mel_filters.shape[0], fe.nb_max_frames), np.float32))
        except Exception as e:  # noqa: BLE001
            log.debug("wake failed: %s", e)
        finally:
            self._lock.release()

    def transcribe(self, audio: np.ndarray, langs=("en", "he"), hint: str = "") -> tuple[str, str]:
        """Returns (text, language). Empty text if nothing was said."""
        if len(audio) < 16000 * 0.3:
            return "", ""
        if not self.ready.wait(120) or self.model is None:
            raise RuntimeError("Speech recognition isn't available: " + (self.error or "model not loaded"))
        # normalise quiet mics
        peak = float(np.max(np.abs(audio))) or 1.0
        if peak < 0.5:
            audio = audio * min(8.0, 0.5 / peak)
        with self._lock:
            segs, lang, probs = self._run(self.model, self.device, audio, tuple(langs), hint)
            self._used_at = time.monotonic()
        log.info("lang probs: %s", {c: round(probs.get(c, 0), 3) for c in langs})
        text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()
        return _clean_hallucinations(text), lang

    def _run(self, m, dev: str, audio, langs: tuple, hint: str, **over) -> tuple[list, str, dict]:
        """(segments, language, language probabilities), with the language restricted to `langs`."""
        opts = {"beam_size": 5 if dev == "cuda" else 1, "vad_filter": True, "vad_parameters": VAD,
                "condition_on_previous_text": False, "initial_prompt": hint or None, "no_speech_threshold": 0.6}
        opts.update(over)
        if self._one_pass:
            try:
                m.langs = langs
                segs, info = m.transcribe(audio, language=None, **opts)
                return list(segs), info.language, dict(info.all_language_probs or [])
            except Exception as e:  # noqa: BLE001
                log.warning("one-pass transcription failed, using two passes: %s", e)
        lang, p = langs[0], {}
        try:
            m.langs = ()
            _, _, probs = m.detect_language(audio, vad_filter=opts["vad_filter"])
            p = dict(probs or [])
            lang = max(langs, key=lambda c: p.get(c, 0.0))
        except Exception as e:  # noqa: BLE001
            log.debug("detect_language failed: %s", e)
        segs, _info = m.transcribe(audio, language=lang, **opts)
        segs = list(segs)
        self._one_pass = False          # two passes work where one didn't: stay with them
        return segs, lang, p


_HALLUCINATIONS = {"thank you.", "thanks for watching!", "thank you for watching.", "you", ".",
                   "תודה רבה.", "תודה.", "כתוביות", "subtitles by the amara.org community"}


def _clean_hallucinations(text: str) -> str:
    """Whisper invents these on silence/noise."""
    t = text.strip()
    if t.lower() in _HALLUCINATIONS or len(t) <= 1:
        return ""
    return t
