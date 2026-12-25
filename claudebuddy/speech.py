"""Speech output + the timeline that keeps drawings in sync with what is being said.

Everything Claude sends becomes an ordered queue of speech chunks and draw commands. A player thread
walks the queue: it plays each chunk's audio and fires each command exactly when it's reached, so a
box appears when the sentence about it starts. Audio is synthesized ahead (Edge neural voices, free),
falling back to the voices built into the computer when the online one is slow or unreachable.

Threads: the GUI thread queues and stops, one asyncio thread talks to the online voice, one thread owns the
Windows voice, and the player thread owns the speaker. `gen` ties them together: stop() bumps it, and anything
carrying an older number is dropped.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import io
import logging
import queue
import sys
import threading
import time
import wave
from collections import OrderedDict

import numpy as np
import sounddevice as sd
from PySide6.QtCore import QObject, Signal, Slot

from . import audio_devices
from .net import SLOW, health
from .protocol import SentenceChunker

log = logging.getLogger(__name__)

VOICES = {
    # The Multilingual versions are the same speakers, but the service takes 2-3x longer to start talking.
    "en": ["en-US-AvaNeural", "en-US-AndrewNeural", "en-US-EmmaNeural", "en-US-BrianNeural", "en-GB-SoniaNeural",
           "en-US-AvaMultilingualNeural", "en-US-AndrewMultilingualNeural", "en-US-EmmaMultilingualNeural",
           "en-US-BrianMultilingualNeural"],
    "he": ["he-IL-HilaNeural", "he-IL-AvriNeural"],
}
RATE = 24000                # everything is played at the online voice's rate, so one output stream fits all

# Online voice timing (seconds)
PATIENCE = 2.8              # the listener is waiting: after this long without sound, use the offline voice
PATIENCE_SHAKY = 1.5        # ... when the previous try already failed
HEDGE = 1.2                 # no sound yet: ask a second time on a new connection, first answer wins
SAPI_LEAD = 0.6             # start preparing the offline voice this long before it's needed
GIVE_UP = 12.0              # no sound, and nobody is waiting for it yet
GIVE_UP_MUTE = 10.0         # somebody is waiting, but there is no offline voice for the language
CAPTION_LATE = 0.8          # still no sound: show the sentence already, the voice follows
STALL = 1.0                 # the sound stopped arriving: ask again and continue from the same spot
STALL_GIVE_UP = 2.2         # ... and after this long let the offline voice finish the sentence
SPARE_AGE = 22.0            # the service hangs up on an idle connection after ~30 s
LINGER = 3.0                # after the last text, sentences still being requested may use the spare connections


def is_hebrew(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    heb = sum(1 for c in letters if "\u0590" <= c <= "\u05ff")
    return heb / len(letters) > 0.3


def reading_time(text: str) -> float:
    return min(8.0, 0.35 + len(text) * 0.055)


def resample(pcm: np.ndarray, rate: int, to: int = RATE) -> np.ndarray:
    if rate == to or not len(pcm):
        return pcm
    x = np.arange(int(len(pcm) * to / rate)) * (rate / to)
    return np.interp(x, np.arange(len(pcm)), pcm).astype(np.int16)


def rest_of(text: str, secs: float) -> str:
    """The words still unsaid after `secs` of speech (a slight underestimate: better to repeat a word than skip)."""
    k = int(secs * 13)
    if k >= len(text):
        return ""
    return text[text.rfind(" ", 0, k + 1) + 1:]


class PCMStream:
    """Audio that is still arriving: the player starts on the first slice instead of the whole sentence."""

    def __init__(self, rate: int = RATE):
        self.rate = rate
        self.parts: list[np.ndarray] = []
        self.n = 0
        self.done = False
        self.failed = False         # ended without any audio
        self.complete = False       # ended with all of it
        self.claimed = False        # the player started on it: from now on it can only be appended to
        self.wanted = 0.0           # when the player started waiting for it
        self.played = 0
        self.last_add = 0.0
        self.cv = threading.Condition()

    @classmethod
    def of(cls, pcm: np.ndarray, rate: int = RATE) -> "PCMStream":
        st = cls(rate)
        st.add(pcm)
        st.finish()
        return st

    def add(self, pcm: np.ndarray, rate: int | None = None):
        self.extend(None, pcm, rate)

    def extend(self, start: int | None, pcm: np.ndarray, rate: int | None = None):
        """Add audio that begins at sample `start`; whatever is already here is skipped (None = append)."""
        with self.cv:
            if rate:
                self.rate = rate
            if start is not None:
                pcm = pcm[max(0, self.n - start):]
            if len(pcm):
                self.parts.append(pcm)
                self.n += len(pcm)
                self.last_add = time.monotonic()
            self.cv.notify_all()

    def finish(self, failed: bool = False):
        with self.cv:
            if not self.done:
                self.done = True
                self.failed = failed and self.n == 0
                self.complete = not failed
            self.cv.notify_all()

    def claim(self) -> bool:
        with self.cv:
            self.claimed = self.claimed or self.n > 0
            return self.claimed

    def restart(self, pcm: np.ndarray | None = None) -> bool:
        """Swap what has arrived for `pcm` (another voice). False = too late, it's being played."""
        with self.cv:
            if self.claimed:
                return False
            self.parts = [pcm] if pcm is not None and len(pcm) else []
            self.n = sum(map(len, self.parts))
            return True

    def wait_for(self, samples: int, timeout: float) -> bool:
        """True once `samples` are buffered or the stream ended (False = timed out)."""
        with self.cv:
            return self.cv.wait_for(lambda: self.n >= samples or self.done, timeout)

    def read(self, pos: int, count: int, timeout: float) -> np.ndarray | None:
        """Up to `count` samples from `pos`; empty = the end, None = nothing has arrived yet."""
        with self.cv:
            if self.n <= pos and not self.done:
                self.cv.wait(timeout)
            if self.n <= pos:
                return np.zeros(0, np.int16) if self.done else None
            at = self.n
            for part in reversed(self.parts):       # (the newest part is nearly always the right one)
                at -= len(part)
                if pos >= at:
                    return part[pos - at:pos - at + count]
        return None

    def all(self) -> np.ndarray:
        with self.cv:
            if len(self.parts) > 1:
                self.parts = [np.concatenate(self.parts)]
            return self.parts[0] if self.parts else np.zeros(0, np.int16)


class _Take:
    """One attempt at a sentence. All attempts produce the same audio, so each one only adds what is still missing."""

    def __init__(self, out: PCMStream):
        self.out: PCMStream | None = out
        self.n = 0

    def add(self, pcm: np.ndarray, rate: int | None = None):
        start, self.n = self.n, self.n + len(pcm)
        if self.out is not None:
            self.out.extend(start, pcm, rate)

    def all(self) -> np.ndarray:
        return self.out.all() if self.out is not None else np.zeros(0, np.int16)


def _decode_mp3(data: bytes) -> np.ndarray:
    import miniaudio
    dec = miniaudio.decode(data, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=RATE)
    return np.frombuffer(dec.samples.tobytes(), dtype=np.int16)


class _Mp3:
    """Decodes the MP3 as it arrives. The service sends fixed-size frames, so each step decodes only the new ones
    (plus a few before them, which the decoder needs to get going): the result is identical to one big decode."""
    HEAD = b"\xff\xf3\x64"      # MPEG-2 layer III, 48 kbit/s, 24 kHz
    FRAME, SAMPLES, WARM = 144, 576, 8

    def __init__(self):
        self.buf = bytearray()
        self.frames = 0             # frames already decoded

    def feed(self, data: bytes = b"", final: bool = False) -> np.ndarray:
        self.buf += data
        none = np.zeros(0, np.int16)
        if self.buf[:3] == self.HEAD:
            have = len(self.buf) // self.FRAME
            new = have - self.frames
            if new < (1 if final else 6):               # 6 frames = 0.14 s of sound
                return none
            pcm = _decode_mp3(bytes(self.buf[max(0, self.frames - self.WARM) * self.FRAME:have * self.FRAME]))
            self.frames = have
            return pcm[-new * self.SAMPLES:]
        if not final:                                    # some other format: wait for all of it
            return none
        return _decode_mp3(bytes(self.buf))


class _Trim:
    """Cuts the silence the service puts around every chunk (0.1-0.2 s before, 0.3-0.9 s after), which delays the
    first word and leaves holes between sentences. Pauses inside a chunk are kept."""
    LEVEL = 60
    LEAD = int(RATE * 0.02)

    def __init__(self, tail: float):
        self.tail = int(RATE * tail)
        self.started = False
        self.quiet = np.zeros(0, np.int16)

    def feed(self, pcm: np.ndarray, final: bool = False) -> np.ndarray:
        pcm = np.concatenate((self.quiet, pcm))
        loud = np.flatnonzero(np.abs(pcm.astype(np.int32)) > self.LEVEL)
        if not len(loud):
            self.quiet = pcm
            return pcm[:self.tail] if final and self.started else pcm[:0]
        start = 0 if self.started else max(0, int(loud[0]) - self.LEAD)
        end = int(loud[-1]) + 1
        self.started = True
        self.quiet = pcm[end:]
        return pcm[start:end + self.tail] if final else pcm[start:end]


class _Spares:
    """Connections to the online voice opened ahead of time. Opening one takes ~0.6 s of the ~0.8 s until a short
    sentence can be heard. Each is used once; edge_tts itself makes the request when there is no spare."""
    WANT = 2

    def __init__(self):
        self.items: list[tuple[float, object]] = []
        self.until = 0.0
        self.refill = True
        self.session = None
        self.task = None
        self.wake: asyncio.Event | None = None
        self.closing: set = set()

    def keep(self, secs: float, refill: bool = True):
        """(voice thread) Have spares ready for the next `secs` seconds; 0 = stop. refill=False: only use up the
        ones there are."""
        self.until, self.refill = time.monotonic() + secs, refill
        if secs and refill and (self.task is None or self.task.done()):
            self.wake = asyncio.Event()
            self.task = asyncio.get_running_loop().create_task(self._run())
        elif self.wake is not None:
            self.wake.set()

    async def _run(self):
        errors = 0
        while time.monotonic() < self.until and errors < 3:
            for old in [i for i in self.items if i[1].closed or time.monotonic() - i[0] > SPARE_AGE]:
                self.items.remove(old)
                self._close(old[1])
            missing = self.WANT - len(self.items) if self.refill else 0
            if missing > 0:
                got = await asyncio.gather(*(self._add() for _ in range(missing)), return_exceptions=True)
                bad = [g for g in got if g is not None]
                errors = errors + 1 if bad else 0
                if bad:
                    log.debug("no spare voice connection: %r", bad[0])
            self.wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.wake.wait(), 1.0)
        while self.items:
            self._close(self.items.pop()[1])

    async def _add(self):
        ws = await asyncio.wait_for(self._connect(), 5)
        self.items.append((time.monotonic(), ws))

    async def _connect(self):
        import aiohttp
        from edge_tts import communicate as c
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(trust_env=True,
                                                 timeout=aiohttp.ClientTimeout(total=None, sock_connect=4))
        ws = await self.session.ws_connect(
            f"{c.WSS_URL}&ConnectionId={c.connect_id()}&Sec-MS-GEC={c.DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={c.SEC_MS_GEC_VERSION}",
            compress=15, headers=c.DRM.headers_with_muid(c.WSS_HEADERS), ssl=c.SSL_CTX)
        await ws.send_str(
            f"X-Timestamp:{c.date_to_string()}\r\nContent-Type:application/json; charset=utf-8\r\n"
            'Path:speech.config\r\n\r\n{"context":{"synthesis":{"audio":{"metadataoptions":{'
            '"sentenceBoundaryEnabled":"false","wordBoundaryEnabled":"false"},'
            '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n')
        return ws

    def take(self):
        while self.items:
            born, ws = self.items.pop(0)
            if self.wake is not None:
                self.wake.set()                 # get the next one ready
            if not ws.closed and time.monotonic() - born < SPARE_AGE:
                return ws
            self._close(ws)
        return None

    def _close(self, ws):
        t = asyncio.get_running_loop().create_task(ws.close())     # (waits for the other side: not our problem)
        self.closing.add(t)
        t.add_done_callback(lambda t: (self.closing.discard(t), t.cancelled() or t.exception()))

    async def speak(self, ws, text: str, voice: str, rate: str):
        """MP3 data of `text` over a spare connection."""
        import aiohttp
        from edge_tts import communicate as c
        try:
            body = c.escape(c.remove_incompatible_characters(text))
            await ws.send_str(c.ssml_headers_plus_data(
                c.connect_id(), c.date_to_string(),
                c.mkssml(c.TTSConfig(voice, rate, "+0%", "+0Hz", "SentenceBoundary"), body)))
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY:
                    data = m.data[2 + int.from_bytes(m.data[:2], "big"):]
                    if data:
                        yield data
                elif m.type == aiohttp.WSMsgType.TEXT:
                    if "Path:turn.end" in m.data:
                        return
                else:
                    break
            raise ConnectionError("the voice service hung up")
        finally:
            self._close(ws)


class _CantSay(Exception):
    """The online voice works but has no sound for this text."""


class _Item:
    __slots__ = ("kind", "text", "cmd", "say", "stream")

    def __init__(self, kind, text="", cmd=None, say=""):
        self.kind, self.text, self.cmd = kind, text, cmd
        self.say = say or text              # what the voice gets (the caption shows `text`)
        self.stream: PCMStream | None = None


class _Turn:
    """Which voice an answer uses. It may change voice when it has to, but doesn't go back and forth."""

    def __init__(self):
        self.items: list[_Item] = []
        self.futures: list = []
        self.slipped = False        # the first sentence needed the offline voice; the online one may still take over
        self.offline = False        # the rest of this answer uses the offline voice


class SpeechOut(QObject):
    speaking = Signal(str)          # a chunk started playing (for captions)
    command = Signal(object)        # a draw command reached in the timeline
    turn_done = Signal(int)         # everything queued for that turn has been played
    level = Signal(float)           # output level for the buddy's "talking" pulse
    notice = Signal(str)
    _reached = Signal(int, str, object)     # player thread -> GUI thread: (gen, signal, value)

    CACHE_CHARS, CACHE_SAMPLES = 120, RATE * 120       # remember short phrases, up to two minutes of them (6 MB)

    # The open speaker (player thread only)
    _dev = None
    _dev_ctx = None
    _dev_rate = 0
    _dev_gen = 0
    _tail_at = 0.0
    _poll = True

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.chunker = SentenceChunker()
        self.q: queue.Queue = queue.Queue()
        self.gen = 0                 # bumping this invalidates everything queued before
        self.turn = 0
        self.record: list[_Item] = []   # last turn's timeline (for replay)
        self._turn = _Turn()
        self._edge_ok = True
        self._misses = 0             # tries in a row without sound from the online voice
        self._last_use = 0.0
        self._noticed_at = None      # told the user about the current outage
        self._warmed = False
        self._probing = None
        self._probe_now: asyncio.Event | None = None
        self._outages: tuple[float, float] = (float("-inf"), 2.0)     # (when the last one ended, its last probe interval)
        self._cache: OrderedDict = OrderedDict()            # (voice, rate, text) -> audio; memory only
        self._bg: set = set()
        self._spares = _Spares()
        self._sem = asyncio.Semaphore(3)
        self._local = threading.local()                     # the Windows voice lives on its own thread
        self._offline_langs = None
        self._offline_pool = concurrent.futures.ThreadPoolExecutor(1, "offline-voice")
        self._reached.connect(self._relay)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run_loop, daemon=True).start()
        threading.Thread(target=self._player, daemon=True).start()

    # ------------------------------------------------------------ public API (GUI thread)
    def begin_turn(self) -> int:
        self._new_turn()
        if self._warmed and self.s.speak_answers:
            self.loop.call_soon_threadsafe(self._get_ready, 90)
        return self.turn

    def _new_turn(self):
        self.stop()
        self.turn += 1
        self._turn = _Turn()
        self.chunker = SentenceChunker()
        self.record = []

    def add_text(self, text: str):
        for chunk in self.chunker.feed(text):
            soft, self.chunker.soft = self.chunker.soft, False
            self._enqueue_speech(chunk, chunk + "," if soft else chunk)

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
        self.loop.call_soon_threadsafe(self._spares.keep, LINGER, False)

    def say(self, text: str):
        """Speak a one-off line now (errors, prompts)."""
        self._new_turn()
        self.add_text(text)
        self.end_turn()

    def replay(self):
        rec = list(self.record)
        self.stop()
        self.turn += 1
        self._turn = _Turn()
        for it in rec:
            if it.kind == "speech" and it.stream is not None:
                if it.stream.complete:
                    it.stream = PCMStream.of(it.stream.all(), it.stream.rate)
                else:                           # was interrupted before it had all arrived
                    self._synthesize(it)
            self.q.put((self.gen, it))
        self.record = rec
        self.q.put((self.gen, _Item("end", text=str(self.turn))))

    def stop(self):
        """Silence now: the player notices the new `gen` within a few ms, and unfinished synthesis is cancelled."""
        self.gen += 1
        for f in self._turn.futures:
            f.cancel()
        self._turn.futures = []
        try:
            while True:
                self.q.get_nowait()
                self.q.task_done()
        except queue.Empty:
            pass

    def busy(self) -> bool:
        return self.q.unfinished_tasks > 0

    def warm(self):
        """The user is about to ask something: connect to the online voice now, so the answer's first sentence
        doesn't wait for that. During an outage, check right away whether it is back."""
        if not self.s.speak_answers:
            return
        self._warmed = True
        self._last_use = time.monotonic()
        asyncio.run_coroutine_threadsafe(self._warm(), self.loop)

    def prefetch(self, phrases: list[str]):
        """Get the app's own fixed lines ready in the background, so say() can start them at once, even offline."""
        chunks = []
        for p in phrases:
            c = SentenceChunker()
            chunks += c.feed(p) + c.flush()
        if self.s.speak_answers:
            asyncio.run_coroutine_threadsafe(self._prefetch(chunks), self.loop)

    # ------------------------------------------------------------ synthesis (voice thread, self.loop)
    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _spawn(self, coro):
        t = self.loop.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(lambda t: (self._bg.discard(t), t.cancelled() or t.exception()))
        return t

    async def _warm(self):
        try:
            await self.loop.run_in_executor(None, _import_voice)       # (~0.4 s the first time)
        except Exception as e:  # noqa: BLE001
            log.warning("online voice unavailable: %s", e)
            return
        self._get_ready(45)

    def _get_ready(self, secs: float):
        if self._edge_ok:
            self._spares.keep(secs)
        else:
            self._start_probe()

    async def _prefetch(self, chunks: list[str]):
        for text in chunks:
            if not self._edge_ok or len(text) > self.CACHE_CHARS:
                continue
            while self.busy() or time.monotonic() < self._spares.until:     # a real answer goes first
                await asyncio.sleep(0.5)
            key = self._key(text)
            if key not in self._cache:
                st = PCMStream()
                try:
                    await asyncio.wait_for(self._edge(text, st), 15)
                    self._remember(key, st)
                except Exception as e:  # noqa: BLE001
                    log.debug("prefetch stopped: %s", e)
                    return

    def _key(self, text: str) -> tuple:
        return self.voice_for(text), self.s.speech_rate, text

    def _remember(self, key: tuple, st: PCMStream):
        if len(key[2]) > self.CACHE_CHARS:
            return
        self._cache[key] = st.all()
        self._cache.move_to_end(key)
        while sum(map(len, self._cache.values())) > self.CACHE_SAMPLES:
            self._cache.popitem(last=False)

    def _enqueue_speech(self, text: str, say: str = ""):
        it = _Item("speech", text=text, say=say)
        # (nothing to pronounce in e.g. "—" or an emoji: the service answers those with an error)
        if self.s.speak_answers and any(c.isalnum() for c in text):
            self._synthesize(it)
        self.record.append(it)
        self.q.put((self.gen, it))

    def _synthesize(self, it: _Item):
        it.stream = PCMStream()
        self._turn.items.append(it)
        self._last_use = time.monotonic()
        self._turn.futures.append(asyncio.run_coroutine_threadsafe(self._synth(it, self._turn), self.loop))

    def voice_for(self, text: str) -> str:
        return self.s.voice_he if is_hebrew(text) else self.s.voice_en

    async def _synth(self, it: _Item, turn: _Turn):
        """Fill it.stream: from memory, the online voice, or the offline one. Always ends the stream."""
        st, ok = it.stream, False
        try:
            key = self._key(it.say)
            # An answer that went over to the offline voice stays there, except in a language that voice can't read.
            offline = turn.offline and await self._can_offline(it.say)
            if not offline and key in self._cache:
                self._cache.move_to_end(key)
                st.add(self._cache[key], RATE)
                ok = True
                return
            just_this = False
            if not offline and self._edge_ok:
                try:
                    async with self._sem:
                        ok = await self._online(it, turn)
                except _CantSay:
                    just_this = True
                if ok:
                    self._remember(key, st)
                    return
            ok = await self._offline(it, turn, just_this)
        except Exception as e:  # noqa: BLE001
            log.warning("no voice for a sentence: %s", e)
        finally:
            st.finish(failed=not ok)

    async def _online(self, it: _Item, turn: _Turn) -> bool:
        """The online voice, with a second try when the first is slow or breaks off. False = the caller should let
        the offline voice say it, or the rest of it."""
        st, t0 = it.stream, time.monotonic()
        takes: dict[asyncio.Task, _Take] = {}
        tries = resumed = 0
        heard = False
        spare_voice = None

        def attempt():
            take = _Take(st)
            t = self.loop.create_task(self._edge(it.say, take))
            t.add_done_callback(lambda t: t.cancelled() or t.exception())
            takes[t] = take

        try:
            while True:
                now = time.monotonic()
                if (turn.offline and not st.claimed and await self._can_offline(it.say)):
                    return False
                for t in [t for t in takes if t.done()]:
                    take = takes.pop(t)
                    if not t.exception():
                        if take.n:
                            if not heard:
                                self._online_works(now - t0, it.say)
                            return True
                        raise _CantSay
                    log.info("online voice: %s: %s", type(t.exception()).__name__, str(t.exception())[:200])
                    if type(t.exception()).__name__ == "NoAudioReceived":
                        raise _CantSay
                if st.n:
                    if not heard:
                        heard = True
                        self._online_works(st.last_add - t0, it.say)
                        for t in [t for t, take in takes.items() if not take.n]:
                            takes.pop(t).out = None
                            t.cancel()
                    idle = now - st.last_add
                    if not resumed and (not takes or idle > STALL):
                        resumed = 1
                        attempt()
                    elif not takes or (idle > STALL_GIVE_UP and (st.n - st.played < RATE * 0.3 or idle > 6)):
                        log.warning("online voice stopped mid-sentence")
                        self._online_missed()
                        return False
                else:
                    if not takes:
                        if tries >= 2:
                            self._online_missed(sure=True)
                            return False
                        tries += 1
                        attempt()
                    elif tries < 2 and now - t0 > (HEDGE if st.wanted else 4):
                        tries += 1
                        attempt()
                    if now - t0 > GIVE_UP or (st.wanted and now - max(t0, st.wanted) > GIVE_UP_MUTE):
                        self._online_missed()
                        return False
                    if st.wanted:
                        due = max(st.wanted, t0) + (PATIENCE_SHAKY if self._misses else PATIENCE)
                        if turn.slipped:        # already on the offline voice: don't leave a hole in the answer
                            due = max(st.wanted + 0.3, t0 + PATIENCE)
                        if now > due - SAPI_LEAD and spare_voice is None and await self._can_offline(it.say):
                            spare_voice = self._prepare(it.say)
                        if now > due and spare_voice is not None:
                            self._online_missed()
                            # Let the requests run on: if one still answers, the connection is only slow.
                            for take in takes.values():
                                take.out = None
                            self._spawn(self._late(dict(takes), t0, it.say))
                            takes.clear()
                            return False
                await asyncio.wait(takes, timeout=0.04)
        finally:
            for t, take in takes.items():
                take.out = None
                t.cancel()

    async def _late(self, takes: dict, t0: float, text: str):
        try:
            end = time.monotonic() + 6
            while time.monotonic() < end and any(not t.done() for t in takes):
                if any(take.n for take in takes.values()):
                    self._online_works(time.monotonic() - t0, text)
                    return
                await asyncio.sleep(0.1)
        finally:
            for t in takes:
                t.cancel()

    def _online_works(self, secs: float, text: str = ""):
        # The service computes a whole chunk before sending any of it (~0.035 s per character): leave that out, so
        # a long sentence doesn't look like a bad connection.
        health.note_ok("voice", max(0.05, secs - 0.035 * max(0, len(text) - 25)))
        if not self._edge_ok:
            log.info("online voice is back")
            self._edge_ok = True
            self._misses = 1            # on probation: the next miss counts as an outage again
        else:
            self._misses = 0
        if self._noticed_at is not None and time.monotonic() - self._noticed_at > 120:
            self._noticed_at = None

    def _online_missed(self, sure: bool = False):
        health.note_fail("voice")
        self._misses += 1
        if self._edge_ok and (sure or self._misses >= 2):
            log.warning("online voice unavailable; using the offline voice")
            self._edge_ok = False
            self._spares.keep(0)
            self._start_probe()

    def _start_probe(self):
        if self._probing is None or self._probing.done():
            self._probe_now = asyncio.Event()
            self._probing = self._spawn(self._probe())
        else:
            self._probe_now.set()

    async def _probe(self):
        """During an outage: check now and then whether the online voice is back (not while Buddy is unused)."""
        ended, last = self._outages
        delay = min(60.0, last * 2) if time.monotonic() - ended < 120 else 2.0
        while not self._edge_ok:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._probe_now.wait(), delay)
            self._probe_now.clear()
            if self._edge_ok or time.monotonic() - self._last_use > 600:
                break
            t0 = time.monotonic()
            try:
                await asyncio.wait_for(self._edge("Hello.", PCMStream()), 4)
                self._online_works(time.monotonic() - t0)
                break
            except Exception as e:  # noqa: BLE001
                log.debug("online voice still unavailable: %s", e)
                health.note_fail("voice")
                delay = min(60.0, delay * 2)
        self._outages = (time.monotonic(), delay)

    async def _edge(self, text: str, stream):
        """Stream the MP3 from the online voice and hand decoded audio to the player as it arrives."""
        mp3, trim = _Mp3(), _Trim(0.1 if text.endswith((",", "،", "-", "–", "—")) else 0.25)
        async with contextlib.aclosing(self._edge_mp3(text)) as chunks:
            async for data in chunks:
                pcm = mp3.feed(data)
                if len(pcm):
                    pcm = trim.feed(pcm)
                    if len(pcm):
                        stream.add(pcm, RATE)
        if not mp3.buf:
            raise RuntimeError("no audio returned")
        stream.add(trim.feed(mp3.feed(final=True), final=True), RATE)
        return stream.all(), RATE

    async def _edge_mp3(self, text: str):
        import edge_tts
        voice, rate = self.voice_for(text), f"{self.s.speech_rate:+d}%"
        ws = self._spares.take()
        if ws is not None:
            got = False
            try:
                async for data in self._spares.speak(ws, text, voice, rate):
                    got = True
                    yield data
                return
            except Exception as e:  # noqa: BLE001
                if got:
                    raise
                log.debug("spare voice connection failed: %r", e)
        com = edge_tts.Communicate(text, voice, rate=rate, connect_timeout=5, receive_timeout=10)
        async with contextlib.aclosing(com.stream()) as chunks:
            async for ch in chunks:
                if ch["type"] == "audio":
                    yield ch["data"]

    # ------------------------------------------------------------ offline voice
    async def _offline(self, it: _Item, turn: _Turn, just_this: bool = False) -> bool:
        """Say it, or what the online voice didn't get to, with the offline voice."""
        st = it.stream
        rest = it.say if st.restart() else rest_of(it.say, st.n / RATE)
        if not await self._can_offline(it.say):
            if not self._edge_ok:
                self._notify("Online voice unavailable, and this computer has no built-in voice for this "
                             "language - showing the text instead.")
            return False
        if not just_this:
            # Slow for the first sentence only: the next ones are already on their way and may still be on time.
            if not self._edge_ok or turn.slipped or st.n or turn.items[0] is not it:
                turn.offline = True
                self._notify("Online voice unavailable - using the built-in voice.")
                self._spawn(self._convert([i for i in turn.items if i is not it]))
            turn.slipped = True
        if any(c.isalnum() for c in rest):
            st.add(await self._prepare(rest), RATE)
        return st.n > 0

    async def _convert(self, items: list[_Item]):
        """The answer switched to the offline voice: also for sentences that are ready but not started yet."""
        for it in items:
            st = it.stream
            if st.complete and not st.claimed and await self._can_offline(it.say):
                st.restart(await self._prepare(it.say))

    def _notify(self, msg: str):
        if self._noticed_at is None:
            self._noticed_at = time.monotonic()
            self.notice.emit(msg)

    def _prepare(self, text: str) -> asyncio.Future:
        """Offline speech for `text` (asking twice for the same text gives the same result)."""
        last = getattr(self, "_prepared", None)
        if last is None or last[0] != text or (last[1].done() and (last[1].cancelled() or last[1].exception())):
            def run():
                pcm, rate = self._sapi(text)
                return resample(pcm, rate)
            f = self.loop.run_in_executor(self._offline_pool, run)
            f.add_done_callback(lambda f: f.cancelled() or f.exception())
            last = self._prepared = (text, f)
        return asyncio.shield(last[1])

    async def _can_offline(self, text: str) -> bool:
        if self._offline_langs is None:
            try:
                self._offline_langs = await self.loop.run_in_executor(self._offline_pool, self._find_offline)
            except Exception as e:  # noqa: BLE001
                log.warning("no offline voice: %s", e)
                self._offline_langs = set()
        return ("he" if is_hebrew(text) else "en") in self._offline_langs

    def _find_offline(self) -> set:
        """Languages the offline voice can read (offline-voice thread)."""
        if sys.platform != "win32":
            import shutil
            return {"en", "he"} if shutil.which("espeak-ng") or shutil.which("espeak") else set()
        return set(self._sapi_voice()[1])

    def _sapi_voice(self):
        """(voice, {"en"/"he": token}, format): made once, kept on the offline-voice thread."""
        if not hasattr(self._local, "sapi"):
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            found, toks = {}, voice.GetVoices()
            for i in range(toks.Count):
                tok = toks.Item(i)
                found.setdefault("he" if "hebrew" in tok.GetDescription().lower() else "en", tok)
            fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
            fmt.Type = 26       # SAFT24kHz16BitMono
            self._local.sapi = voice, found, fmt
        return self._local.sapi

    def _sapi(self, text: str):
        if sys.platform != "win32":
            return self._espeak(text)
        import comtypes.client
        voice, found, fmt = self._sapi_voice()
        voice.Voice = found["he" if is_hebrew(text) else "en"]
        voice.Rate = max(-10, min(10, round(self.s.speech_rate / 12)))
        mem = comtypes.client.CreateObject("SAPI.SpMemoryStream")
        mem.Format = fmt
        voice.AudioOutputStream = mem
        voice.Speak(text, 16)       # SVSFIsNotXML
        return np.frombuffer(bytes(mem.GetData()), dtype=np.int16), RATE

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
        with wave.open(io.BytesIO(p.stdout), "rb") as w:
            rate = w.getframerate()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data, rate

    # ------------------------------------------------------------ player thread
    @Slot(int, str, object)
    def _relay(self, gen: int, name: str, value):
        """(GUI thread) Pass on what the player reached, unless stop() came first."""
        if gen == self.gen:
            getattr(self, name).emit(value)

    def _player(self):
        while True:
            try:
                gen, it = self.q.get(timeout=0.02) if self._dev is not None else self.q.get()
            except queue.Empty:         # nothing to say: silence at once after stop(), else let the end play out
                if self._dev_gen != self.gen or time.monotonic() > self._tail_at + 0.5:
                    self._close_out(abort=self._dev_gen != self.gen)
                continue
            try:
                if self._dev is not None and self._dev_gen != self.gen:
                    self._close_out(abort=True)
                if gen == self.gen:
                    self._step(gen, it)
            except Exception:  # noqa: BLE001
                log.exception("speech timeline step failed")
            finally:
                self.q.task_done()

    def _step(self, gen: int, it: _Item):
        if it.kind == "cmd":
            self._reached.emit(gen, "command", it.cmd)
            return
        if it.kind == "end":
            self._drain(gen)
            self._close_out(abort=gen != self.gen)
            self._reached.emit(gen, "turn_done", int(it.text))
            return
        # speech: wait for the first slice of audio so the caption and the voice start together
        if getattr(audio_devices, "_dirty", False):
            self._drain(gen)
            self._close_out()           # another speaker: the next stream opens on it
        st = it.stream if self.s.speak_answers else None
        shown: list = []
        ready = st is not None and self._await_audio(st, gen, it.text, shown)
        if gen != self.gen:
            self._close_out(abort=True)
            return
        if not shown:
            self._reached.emit(gen, "speaking", it.text)
        if ready:
            self._run(st, gen)
        elif any(c.isalnum() for c in it.text):
            self._wait(reading_time(it.text), gen)
        self.level.emit(0.0)

    def _await_audio(self, st: PCMStream, gen: int, text: str = "", shown: list | None = None) -> bool:
        """Wait until there is enough audio to start on. False = there won't be any (or stop() was called)."""
        st.wanted = time.monotonic()
        need = int(st.rate * (0.5 if health.service_state("voice") == SLOW else 0.2))
        end = st.wanted + GIVE_UP + 4
        if not st.n and not st.done:
            with contextlib.suppress(Exception):    # open the speaker meanwhile (errors: handled when playing)
                self._open_out(RATE, gen)
        while gen == self.gen and time.monotonic() < end:
            if shown is not None and not shown and time.monotonic() - st.wanted > CAPTION_LATE:
                shown.append(True)
                self._reached.emit(gen, "speaking", text)
            if st.wait_for(need, 0.05):
                if st.claim():
                    return True
                if st.done:
                    return False
            elif st.n and time.monotonic() - st.last_add > 0.3 and st.claim():
                return True                         # a trickle: start with what there is
        return False

    def _wait(self, secs: float, gen: int):
        end = time.monotonic() + secs
        while time.monotonic() < end and gen == self.gen:
            time.sleep(0.03)

    def _play_stream(self, st: PCMStream, gen: int):
        """Play one stream on its own (the player keeps the speaker open between sentences instead)."""
        try:
            self._run(st, gen)
            self._drain(gen)
        finally:
            self._close_out(abort=gen != self.gen)

    def _play(self, pcm: np.ndarray, rate: int, gen: int):
        self._play_stream(PCMStream.of(pcm, rate), gen)

    def _run(self, st: PCMStream, gen: int):
        """Play audio, which may still be arriving (during a stall the device plays silence), on the current default
        output. If the device goes away mid-sentence (headphones unplugged), reload the device list and carry on
        from the same spot on the new default."""
        rate = st.rate
        block = int(rate * 0.05)
        pos = tries = 0
        shown = -block
        while True:
            b = st.read(pos, block, 0.02)
            if gen != self.gen:
                self._close_out(abort=True)
                return
            if b is None:
                if time.monotonic() - max(st.last_add, st.wanted) > GIVE_UP + 4:
                    return              # (synthesis always ends the stream; never hang if it didn't)
                continue
            if not len(b):
                return
            try:
                self._open_out(rate, gen)
                n = self._write(b, gen)
            except Exception as e:  # noqa: BLE001
                tries += 1
                log.warning("audio output failed (try %d, at %.1fs): %s", tries, pos / rate, e)
                self._close_out(abort=True)
                pos = max(0, pos - rate // 2)       # repeat the last half second
                if tries >= 3:
                    self._wait((st.n - pos) / rate, gen)
                    return
                audio_devices.mark_dirty()
                audio_devices.refresh()
                continue
            pos += n
            st.played = pos
            if n and pos - shown >= block:
                shown = pos
                self.level.emit(min(1.0, float(np.sqrt(np.mean((b[:n] / 32768.0) ** 2))) * 6))

    def _open_out(self, rate: int, gen: int):
        self._dev_gen = gen
        if self._dev is not None and self._dev_rate == rate:
            return
        self._close_out()
        with contextlib.ExitStack() as ctx:
            ctx.enter_context(audio_devices.using())
            self._dev = ctx.enter_context(sd.OutputStream(samplerate=rate, channels=1, dtype="int16"))
            self._dev_ctx = ctx.pop_all()
        self._dev_rate, self._poll, self._tail_at = rate, True, 0.0

    def _write(self, b: np.ndarray, gen: int) -> int:
        """Write as much of `b` as the device has room for. Waits for room here rather than inside PortAudio, so
        stop() is noticed within a few ms however large the device's buffer is."""
        out = self._dev
        if self._poll:
            want, end = min(len(b), int(self._dev_rate * 0.02)), time.monotonic() + 0.4
            while True:
                room = getattr(out, "write_available", None)
                if not isinstance(room, int):
                    self._poll = False
                    break
                if room >= want:
                    b = b[:room]
                    break
                if gen != self.gen:
                    return 0
                if time.monotonic() > end:          # this device doesn't report its free space
                    self._poll = False
                    break
                time.sleep(0.005)
        out.write(b.reshape(-1, 1))
        lat = getattr(out, "latency", 0.0)
        self._tail_at = time.monotonic() + (min(lat, 1.0) if isinstance(lat, float) else 0.0)
        return len(b)

    def _drain(self, gen: int):
        """Let what is already in the device's buffer be heard."""
        while self._dev is not None and time.monotonic() < self._tail_at and gen == self.gen:
            time.sleep(0.005)

    def _close_out(self, abort: bool = False):
        dev, ctx = self._dev, self._dev_ctx
        self._dev = self._dev_ctx = None
        if dev is None:
            return
        try:
            if abort:
                dev.abort()
        except Exception as e:  # noqa: BLE001
            log.debug("audio abort failed: %s", e)
        try:
            ctx.close()
        except Exception as e:  # noqa: BLE001
            log.debug("audio close failed: %s", e)


def _import_voice():
    import edge_tts  # noqa: F401
    import miniaudio  # noqa: F401


def synth_blocking(text: str, voice: str) -> tuple[np.ndarray, int]:
    """Helper for tests/preview."""
    import edge_tts

    async def go():
        buf = bytearray()
        async for ch in edge_tts.Communicate(text, voice).stream():
            if ch["type"] == "audio":
                buf += ch["data"]
        return bytes(buf)
    return _decode_mp3(asyncio.run(go())), RATE
