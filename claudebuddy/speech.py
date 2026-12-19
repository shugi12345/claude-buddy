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


class PCMStream:
    """Audio that is still arriving: the player starts on the first slice instead of the whole sentence."""

    def __init__(self, rate: int = 24000):
        self.rate = rate
        self.parts: list[np.ndarray] = []
        self.n = 0
        self.done = False
        self.failed = False
        self.cv = threading.Condition()

    def add(self, pcm: np.ndarray, rate: int | None = None):
        with self.cv:
            if rate:
                self.rate = rate
            if len(pcm):
                self.parts.append(pcm)
                self.n += len(pcm)
            self.cv.notify_all()

    def finish(self, failed: bool = False):
        with self.cv:
            self.done = True
            self.failed = failed and self.n == 0
            self.cv.notify_all()

    def wait_for(self, samples: int, timeout: float) -> bool:
        """True once `samples` are buffered or the stream ended (False = timed out)."""
        with self.cv:
            return self.cv.wait_for(lambda: self.n >= samples or self.done, timeout)

    def all(self) -> np.ndarray:
        with self.cv:
            return np.concatenate(self.parts) if self.parts else np.zeros(0, np.int16)


MP3_FRAME = 1152          # samples per MP3 frame; the last couple of frames of a partial file are held back


class _Item:
    __slots__ = ("kind", "text", "cmd", "future", "pcm", "rate", "stream")

    def __init__(self, kind, text="", cmd=None):
        self.kind, self.text, self.cmd = kind, text, cmd
        self.future = None
        self.pcm = None
        self.rate = 24000
        self.stream: PCMStream | None = None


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
        self._last_edge = 0.0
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
    def warm(self):
        """Open a connection to the online voice ahead of time, so the first answer after start-up or a
        long pause doesn't wait for it (that first connection takes ~3 s instead of ~0.8 s)."""
        if not self.s.speak_answers or not self._edge_ok or time.monotonic() - self._last_edge < 120:
            return
        self._last_edge = time.monotonic()
        asyncio.run_coroutine_threadsafe(self._warm(), self.loop)

    async def _warm(self):
        try:
            import edge_tts
            async for _ch in edge_tts.Communicate(".", self.s.voice_en).stream():
                pass
        except Exception as e:  # noqa: BLE001
            log.debug("voice warm-up failed: %s", e)

    def _enqueue_speech(self, text: str):
        it = _Item("speech", text=text)
        if self.s.speak_answers:
            it.stream = PCMStream()
            it.future = asyncio.run_coroutine_threadsafe(self._synth(text, it.stream), self.loop)
        self.record.append(it)
        self.q.put((self.gen, it))

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self._sem = asyncio.Semaphore(3)
        self.loop.run_forever()

    def voice_for(self, text: str) -> str:
        return self.s.voice_he if is_hebrew(text) else self.s.voice_en

    async def _synth(self, text: str, stream: PCMStream | None = None):
        stream = stream or PCMStream()
        try:
            while self._sem is None:
                await asyncio.sleep(0.01)
            async with self._sem:
                if self._edge_ok or time.time() % 60 < 1:   # retry Edge now and then after a failure
                    try:
                        out = await asyncio.wait_for(self._edge(text, stream), timeout=12)
                        stream.finish()
                        return out
                    except Exception as e:  # noqa: BLE001
                        if stream.n:                        # part of it already playing: keep that
                            log.warning("edge-tts stopped mid-sentence (%s)", e)
                            stream.finish()
                            return stream.all(), stream.rate
                        log.warning("edge-tts failed (%s); using Windows voices", e)
                        if self._edge_ok:
                            self.notice.emit("Online voice unavailable - using the built-in Windows voice.")
                        self._edge_ok = False
                pcm, rate = await asyncio.get_running_loop().run_in_executor(None, self._sapi, text)
                stream.add(pcm, rate)
                stream.finish()
                return pcm, rate
        except BaseException:
            stream.finish(failed=True)
            raise

    async def _edge(self, text: str, stream: PCMStream):
        """Stream the MP3 from the online voice and hand decoded audio to the player as it arrives."""
        import edge_tts
        import miniaudio
        rate = f"{self.s.speech_rate:+d}%"
        com = edge_tts.Communicate(text, self.voice_for(text), rate=rate)
        buf = bytearray()
        sent = 0
        last_dec = 0

        def decode(final: bool):
            nonlocal sent
            dec = miniaudio.decode(bytes(buf), output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                   sample_rate=24000)
            pcm = np.frombuffer(dec.samples.tobytes(), dtype=np.int16)
            upto = len(pcm) if final else max(0, len(pcm) - 2 * MP3_FRAME)
            if upto > sent:
                stream.add(pcm[sent:upto].copy(), 24000)
                sent = upto
        async for ch in com.stream():
            if ch["type"] == "audio":
                buf += ch["data"]
                if len(buf) - last_dec >= 3000:          # ~0.5 s of audio
                    last_dec = len(buf)
                    try:
                        decode(False)
                    except Exception:  # noqa: BLE001
                        pass                              # not enough frames yet
        if not buf:
            raise RuntimeError("no audio returned")
        self._edge_ok = True
        self._last_edge = time.monotonic()
        decode(True)
        return stream.all(), 24000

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
            # speech: wait for the first slice of audio so the caption and the voice start together
            self._busy = True
            pcm, rate, stream = it.pcm, it.rate, None
            if pcm is None and it.stream is not None:
                st = it.stream
                st.wait_for(int(st.rate * 0.35), 20)
                if st.done and st.n:
                    pcm, rate = st.all(), st.rate
                elif st.n:
                    stream = st
            if gen != self.gen:
                self._busy = False
                continue
            self.speaking.emit(it.text)
            if stream is not None:
                self._play_stream(stream, gen)
                if stream.done and stream.n:
                    it.pcm, it.rate = stream.all(), stream.rate      # for replay
            elif pcm is None or not self.s.speak_answers:
                self._wait(reading_time(it.text), gen)
            else:
                it.pcm, it.rate = pcm, rate
                self._play(pcm, rate, gen)
            self.level.emit(0.0)
            self._busy = False

    def busy(self) -> bool:
        return self._busy or not self.q.empty()

    def _wait(self, secs: float, gen: int):
        end = time.monotonic() + secs
        while time.monotonic() < end and gen == self.gen and not self._stop.is_set():
            time.sleep(0.03)

    def _play_stream(self, st: PCMStream, gen: int):
        """Play audio that is still arriving. If the connection stalls we wait (the device plays silence)."""
        rate = st.rate
        block = int(rate * 0.05)
        pos = 0
        try:
            with audio_devices.using(), sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as out:
                cur, cur_i, cur_off = None, 0, 0
                while True:
                    if gen != self.gen or self._stop.is_set():
                        out.abort()
                        return
                    with st.cv:
                        if cur_i < len(st.parts):
                            cur = st.parts[cur_i]
                        else:
                            cur = None
                            if st.done:
                                break
                            st.cv.wait(0.1)
                            continue
                    b = cur[cur_off:cur_off + block]
                    cur_off += len(b)
                    if cur_off >= len(cur):
                        cur_i, cur_off = cur_i + 1, 0
                    if len(b):
                        out.write(b.reshape(-1, 1))
                        pos += len(b)
                        self.level.emit(min(1.0, float(np.sqrt(np.mean((b / 32768.0) ** 2))) * 6))
        except Exception as e:  # noqa: BLE001
            log.warning("audio output failed while streaming (at %.1fs): %s", pos / rate, e)
            st.wait_for(1 << 62, 15)
            rest = st.all()[max(0, pos - rate // 2):]
            if len(rest):
                self._play(rest, rate, gen)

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
