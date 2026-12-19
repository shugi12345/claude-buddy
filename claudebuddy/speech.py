"""Speech output + the timeline that keeps drawings in sync with what is being said.

Everything Claude sends becomes an ordered queue of speech chunks and draw commands. A player thread
walks the queue: it plays each chunk's audio and fires each command exactly when it's reached, so a
box appears when the sentence about it starts. Audio is synthesized ahead (Edge neural voices, free),
falling back to Windows SAPI voices when offline.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import queue
import tempfile
import threading
import time
import wave

import numpy as np
import sounddevice as sd
from PySide6.QtCore import QObject, Signal

from . import audio_devices
from .protocol import SentenceChunker

log = logging.getLogger(__name__)

VOICES = {
    "en": ["en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural", "en-US-EmmaMultilingualNeural",
           "en-US-BrianMultilingualNeural", "en-GB-SoniaNeural"],
    "he": ["he-IL-HilaNeural", "he-IL-AvriNeural"],
}


def is_hebrew(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    heb = sum(1 for c in letters if "\u0590" <= c <= "\u05ff")
    return heb / len(letters) > 0.3


def reading_time(text: str) -> float:
    return min(8.0, 0.35 + len(text) * 0.055)


class _Item:
    __slots__ = ("kind", "text", "cmd", "future", "pcm", "rate")

    def __init__(self, kind, text="", cmd=None):
        self.kind, self.text, self.cmd = kind, text, cmd
        self.future = None
        self.pcm = None
        self.rate = 24000


class SpeechOut(QObject):
    speaking = Signal(str)          # a chunk started playing (for captions)
    command = Signal(object)        # a draw command reached in the timeline
    turn_done = Signal(int)         # everything queued for that turn has been played
    level = Signal(float)           # output level for the buddy's "talking" pulse
    notice = Signal(str)

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.chunker = SentenceChunker()
        self.q: queue.Queue = queue.Queue()
        self.gen = 0                 # bumping this invalidates everything queued before
        self.turn = 0
        self.record: list[_Item] = []   # last turn's timeline (for replay)
        self._stop = threading.Event()
        self._edge_ok = True
        self._sapi_warned = False
        self._busy = False
        self.loop = asyncio.new_event_loop()
        self._sem = None
        threading.Thread(target=self._run_loop, daemon=True).start()
        threading.Thread(target=self._player, daemon=True).start()

    # ------------------------------------------------------------ public API (GUI thread)
    def begin_turn(self) -> int:
        self.stop()
        self.turn += 1
        self.chunker = SentenceChunker()
        self.record = []
        return self.turn

    def add_text(self, text: str):
        for chunk in self.chunker.feed(text):
            self._enqueue_speech(chunk)

    def add_command(self, cmd):
        for chunk in self.chunker.flush():      # keep order: text before the command is spoken first
            self._enqueue_speech(chunk)
        it = _Item("cmd", cmd=cmd)
        self.record.append(it)
        self.q.put((self.gen, it))

    def end_turn(self):
        for chunk in self.chunker.flush():
            self._enqueue_speech(chunk)
        self.q.put((self.gen, _Item("end", text=str(self.turn))))

    def say(self, text: str):
        """Speak a one-off line now (errors, prompts)."""
        self.begin_turn()
        self.add_text(text)
        self.end_turn()

    def replay(self):
        rec = list(self.record)
        self.stop()
        self.turn += 1
        for it in rec:
            self.q.put((self.gen, it))
        self.record = rec
        self.q.put((self.gen, _Item("end", text=str(self.turn))))

    def stop(self):
        self.gen += 1
        self._stop.set()
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    # ------------------------------------------------------------ synthesis
    def _enqueue_speech(self, text: str):
        it = _Item("speech", text=text)
        if self.s.speak_answers:
            it.future = asyncio.run_coroutine_threadsafe(self._synth(text), self.loop)
        self.record.append(it)
        self.q.put((self.gen, it))

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self._sem = asyncio.Semaphore(3)
        self.loop.run_forever()

    def voice_for(self, text: str) -> str:
        return self.s.voice_he if is_hebrew(text) else self.s.voice_en

    async def _synth(self, text: str):
        while self._sem is None:
            await asyncio.sleep(0.01)
        async with self._sem:
            if self._edge_ok or time.time() % 60 < 1:   # retry Edge now and then after a failure
                try:
                    return await asyncio.wait_for(self._edge(text), timeout=12)
                except Exception as e:  # noqa: BLE001
                    log.warning("edge-tts failed (%s); using Windows voices", e)
                    if self._edge_ok:
                        self.notice.emit("Online voice unavailable - using the built-in Windows voice.")
                    self._edge_ok = False
            return await asyncio.get_running_loop().run_in_executor(None, self._sapi, text)

    async def _edge(self, text: str):
        import edge_tts
        import miniaudio
        rate = f"{self.s.speech_rate:+d}%"
        com = edge_tts.Communicate(text, self.voice_for(text), rate=rate)
        buf = bytearray()
        async for ch in com.stream():
            if ch["type"] == "audio":
                buf += ch["data"]
        if not buf:
            raise RuntimeError("no audio returned")
        self._edge_ok = True
        dec = miniaudio.decode(bytes(buf), output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                               sample_rate=24000)
        return np.frombuffer(dec.samples.tobytes(), dtype=np.int16), 24000

    def _sapi(self, text: str):
        if sys.platform != "win32":
            return self._espeak(text)
        import comtypes
        import comtypes.client
        comtypes.CoInitialize()
        try:
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            heb = is_hebrew(text)
            try:
                toks = voice.GetVoices()
                for i in range(toks.Count):
                    d = toks.Item(i).GetDescription().lower()
                    if ("hebrew" in d) == heb:
                        voice.Voice = toks.Item(i)
                        break
            except Exception:  # noqa: BLE001
                pass
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            fs = comtypes.client.CreateObject("SAPI.SpFileStream")
            fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
            fmt.Type = 22   # SAFT22kHz16BitMono
            fs.Format = fmt
            fs.Open(path, 3)  # SSFMCreateForWrite
            voice.AudioOutputStream = fs
            voice.Speak(text)
            fs.Close()
            with wave.open(path, "rb") as w:
                rate = w.getframerate()
                data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
                if w.getnchannels() == 2:
                    data = data[::2]
            os.remove(path)
            return data, rate
        finally:
            comtypes.CoUninitialize()

    @staticmethod
    def _espeak(text: str):
        """Linux offline voice: espeak-ng (robotic, but works without internet)."""
        import shutil
        import subprocess
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        if not exe:
            raise RuntimeError("no offline voice (install espeak-ng)")
        p = subprocess.run([exe, "-v", "he" if is_hebrew(text) else "en-us", "-s", "165", "--stdout", text],
                           capture_output=True, timeout=30)
        import io
        with wave.open(io.BytesIO(p.stdout), "rb") as w:
            rate = w.getframerate()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data, rate

    # ------------------------------------------------------------ player thread
    def _player(self):
        while True:
            gen, it = self.q.get()
            if gen != self.gen:
                continue
            self._stop.clear()
            if it.kind == "cmd":
                self.command.emit(it.cmd)
                continue
            if it.kind == "end":
                self.turn_done.emit(int(it.text))
                continue
            # speech: wait for the audio first so the caption and the voice start together
            self._busy = True
            pcm, rate = it.pcm, it.rate
            if pcm is None and it.future is not None:
                try:
                    pcm, rate = it.future.result(timeout=20)
                    it.pcm, it.rate = pcm, rate
                except Exception as e:  # noqa: BLE001
                    log.warning("synthesis failed: %s", e)
                    pcm = None
            if gen != self.gen:
                self._busy = False
                continue
            self.speaking.emit(it.text)
            if pcm is None or not self.s.speak_answers:
                self._wait(reading_time(it.text), gen)
            else:
                self._play(pcm, rate, gen)
            self.level.emit(0.0)
            self._busy = False

    def busy(self) -> bool:
        return self._busy or not self.q.empty()

    def _wait(self, secs: float, gen: int):
        end = time.monotonic() + secs
        while time.monotonic() < end and gen == self.gen and not self._stop.is_set():
            time.sleep(0.03)

    def _play(self, pcm: np.ndarray, rate: int, gen: int):
        """Play on the current default output. If the device goes away mid-sentence (headphones
        unplugged), reload the device list and carry on from the same spot on the new default."""
        block = int(rate * 0.05)
        pos = 0
        for attempt in range(3):
            if attempt:
                audio_devices.mark_dirty()
                audio_devices.refresh()
            try:
                with audio_devices.using(), sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as out:
                    while pos < len(pcm):
                        if gen != self.gen or self._stop.is_set():
                            out.abort()
                            return
                        b = pcm[pos:pos + block]
                        out.write(b.reshape(-1, 1))
                        pos += len(b)
                        if len(b):
                            self.level.emit(min(1.0, float(np.sqrt(np.mean((b / 32768.0) ** 2))) * 6))
                return
            except Exception as e:  # noqa: BLE001
                log.warning("audio output failed (try %d, at %.1fs): %s", attempt + 1, pos / rate, e)
                pos = max(0, pos - rate // 2)       # repeat the last half second
        self._wait((len(pcm) - pos) / rate, gen)


def synth_blocking(text: str, voice: str) -> tuple[np.ndarray, int]:
    """Helper for tests/preview."""
    import edge_tts
    import miniaudio

    async def go():
        buf = bytearray()
        async for ch in edge_tts.Communicate(text, voice).stream():
            if ch["type"] == "audio":
                buf += ch["data"]
        return bytes(buf)
    data = asyncio.run(go())
    dec = miniaudio.decode(data, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
    return np.frombuffer(dec.samples.tobytes(), dtype=np.int16), 24000


_ = io  # (kept for potential in-memory decoding paths)
