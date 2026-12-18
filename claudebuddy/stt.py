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

    def load_async(self, on_done=None):
        threading.Thread(target=self._load, args=(on_done,), daemon=True).start()

    def _load(self, on_done=None):
        from faster_whisper import WhisperModel
        os.makedirs(MODELS_DIR, exist_ok=True)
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
                m = WhisperModel(self.model_name, device=dev, compute_type=ctype, download_root=MODELS_DIR)
                # warm-up: forces CUDA kernels to load now, and proves the GPU really works
                m.transcribe(np.zeros(16000, np.float32), language="en", beam_size=1, vad_filter=False)
                self.model, self.device = m, dev
                self.status = f"ready ({dev.upper()})"
                log.info("whisper %s loaded on %s in %.1fs", self.model_name, dev, time.time() - t)
                break
            except Exception as e:  # noqa: BLE001
                log.warning("whisper on %s failed: %s", dev, e)
                self.error = str(e)
        if self.model is None:
            self.status = "speech recognition unavailable"
        self.ready.set()
        if on_done:
            on_done(self.model is not None)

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
            lang = langs[0]
            try:
                _, _, probs = self.model.detect_language(audio, vad_filter=True)
                p = dict(probs or [])
                lang = max(langs, key=lambda c: p.get(c, 0.0))
                log.info("lang probs: %s", {c: round(p.get(c, 0), 3) for c in langs})
            except Exception as e:  # noqa: BLE001
                log.debug("detect_language failed: %s", e)
            segs, _info = self.model.transcribe(
                audio, language=lang, beam_size=5 if self.device == "cuda" else 1, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500}, condition_on_previous_text=False,
                initial_prompt=hint or None, no_speech_threshold=0.6)
            text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()
        return _clean_hallucinations(text), lang


_HALLUCINATIONS = {"thank you.", "thanks for watching!", "thank you for watching.", "you", ".",
                   "תודה רבה.", "תודה.", "כתוביות", "subtitles by the amara.org community"}


def _clean_hallucinations(text: str) -> str:
    """Whisper invents these on silence/noise."""
    t = text.strip()
    if t.lower() in _HALLUCINATIONS or len(t) <= 1:
        return ""
    return t
