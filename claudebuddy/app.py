"""Claude Buddy v2 - voice-first screen explainer & guide.

Hold the talk keys, speak, release -> Buddy answers out loud, points at things, draws explainer
diagrams on a dimmed screen, or walks you through a task step by step, noticing when you've done
each step. Uses the user's Claude membership through the Claude Code CLI.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCursor, QGuiApplication, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import __version__, capture, fade, refine, screen, snap, winutil
from .plat import IS_WIN, popen_flags
from .audio_devices import DeviceWatcher
from .audio_in import Recorder
from .buddy import Buddy
from .canvas import ExplainCanvas
from .claude_client import ClaudeSession, auth_status, find_claude, is_membership
from .config import APP_DIR, LOG_PATH, Settings
from .drivebar import DriveBar, Glows
from .hands import Hands
from .hotkeys import HotkeyManager
from .hooks import Hooks
from .overlay import Item, OverlayController, phys_to_logical
from .panel import Panel, make_icon_pixmap
from .prompts import SYSTEM_PROMPT, guide_followup, turn_text
from .protocol import Command, Speech, StreamParser, clean_speech
from .settings_dialog import SettingsDialog
from .speech import SpeechOut
from .stepbar import StepBar
from .stepwatch import AsyncFrames, Settler, StepWatch, Target, grab_small, voice_command
from .stt import Transcriber

log = logging.getLogger("claudebuddy")
_pool = ThreadPoolExecutor(2, thread_name_prefix="screens")
_USER = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
INSTANCE_KEY = "ClaudeBuddy2-" + _USER
V1_KEY = "ClaudeBuddy-" + _USER


def _close_v1():
    """An older v1 copy holds the hotkeys and would fight with v2: close it (it's this same app)."""
    if not IS_WIN:
        return
    sock = QLocalSocket()
    sock.connectToServer(V1_KEY)
    if not sock.waitForConnected(300):
        return
    sock.close()
    import subprocess
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__))).replace("'", "''")
    ps = (f"Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | Where-Object {{ $_.CommandLine -like "
          f"'*{here}*run.pyw*' -and $_.ProcessId -ne {os.getpid()} -and $_.ProcessId -ne {os.getppid()} }} | "
          f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=20, capture_output=True,
                       **popen_flags())
        log.info("closed an older Claude Buddy (v1)")
        time.sleep(0.5)
    except Exception as e:  # noqa: BLE001
        log.warning("couldn't close v1: %s", e)
INSTALL_URL = "https://docs.claude.com/en/docs/claude-code/setup"
MAX_GUIDE_STEPS = 25
NUDGE = "Still with me? Do the highlighted step, or say next, or stop."
GUIDE_STOP = "Okay, stopping the guide."
LOST = "I lost my connection to Claude. Ask again and I'll reconnect."
FIXED_LINES = [NUDGE, GUIDE_STOP, LOST]        # spoken instantly, even offline


def setup_logging():
    os.makedirs(APP_DIR, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)
    if sys.stderr:
        root.addHandler(logging.StreamHandler())
    for noisy in ("httpx", "httpx2", "faster_whisper", "huggingface_hub", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    sys.excepthook = lambda t, v, tb: log.error("unhandled", exc_info=(t, v, tb))


def active_window_title() -> str:
    try:
        return winutil.active_window_title()
    except Exception:  # noqa: BLE001
        return ""


def detect_lang(text: str) -> str:
    return "he" if re.search(r"[\u0590-\u05ff]", text) else "en"


class Bridge(QObject):
    transcribed = Signal(str, str)
    stt_error = Signal(str)
    auth = Signal(dict)
    resolved = Signal(object)        # dict: target resolution for @point/@step
    stt_ready = Signal(bool)
    mic_failed = Signal(str)
    screens = Signal(int, object)    # ask token, Screens


# After a step's click, wait this long with no more clicks/keys before looking at the result. A plain click may
# be the first half of a double click (Windows allows 0.5 s between them); the other endings are unambiguous.
GUIDE_QUIET_S = 0.65
GUIDE_QUIET_SURE_S = 0.4


class Screens:
    """What was on screen when the user finished asking: the window's title and, unless private, screenshots."""

    def __init__(self, s: Settings, want: bool = True):
        self.title = active_window_title()
        self.infos, self.shots, self.jpegs = [], {}, []
        self.private = bool(s.privacy_guard and re.search(s.privacy_patterns, self.title, re.I))
        if self.private:
            log.info("privacy guard: no screenshot (%s)", self.title)
        elif want:
            try:
                self.infos, self.shots = capture.capture_screens(s.max_image_edge)
                self.jpegs = [sh.b64() for sh in self.shots.values()]
            except Exception as e:  # noqa: BLE001
                log.warning("capture failed: %s", e)


class Guide:
    def __init__(self):
        self.active = False
        self.goal = ""
        self.step: dict = {}
        self.count = 0
        self.token = 0                 # bumps whenever a step changes, to drop stale async results
        self.waiting = False           # a step is shown and we're waiting for the user to act
        self.settling = ""             # "", "hit", "next", "off"...
        self.off_extra = ""
        self.screen_bounds = None      # physical rect of the step's monitor
        self.done_turn = -1            # turn in which @done arrived: later plan/step commands of it are ignored
        self.last_input = 0.0          # last click/key while we wait for the screen to settle

    def summary(self) -> str:
        return f"goal '{self.goal}', {self.count} step(s) given so far" if self.active else ""


YES = re.compile(r"^(yes|yeah|yep|yup|sure|ok|okay|go|go ahead|do it|confirm|correct|please do|כן|בטח|אוקיי|"
                 r"סבבה|יאללה|תעשה|קדימה|אשר)\b")
NO = re.compile(r"^(no|nope|nah|don't|do not|stop|cancel|wait|never mind|לא|אל|עצור|בטל|רגע)\b")


def yes_no(text: str) -> bool | None:
    t = text.lower().strip(" .!?,")
    if NO.search(t):
        return False
    if YES.search(t):
        return True
    return None


def _is_he(app) -> bool:
    return getattr(app, "last_lang", "en") == "he"


def _utilization(info: dict) -> float | None:
    try:
        u = info.get("utilization")
        if u is None:
            u = (info.get("unifiedWindows") or {}).get("five_hour", {}).get("utilization")
        return float(u) if u is not None else None
    except (TypeError, ValueError, AttributeError):
        return None


class App(QObject):
    def __init__(self, qapp: QApplication, mock: bool = False):
        super().__init__()
        self.qapp, self.mock = qapp, mock
        self.s = Settings.load()
        self.br = Bridge()
        self.br.transcribed.connect(self._on_transcribed)
        self.br.stt_error.connect(self._error)
        self.br.auth.connect(self._on_auth)
        self.br.resolved.connect(self._on_resolved)
        self.br.stt_ready.connect(self._on_stt_ready)
        self.br.mic_failed.connect(self._on_mic_failed)
        self.br.screens.connect(self._on_screens)

        self.claude_path = find_claude(self.s.claude_path)
        self.logged_in = mock
        self.auth_known = mock                 # until then we assume the last sign-in still holds
        self.session: ClaudeSession | None = None
        self.parser = StreamParser()
        self.turn = 0
        self.turn_lang = "en"
        self.last_lang = "en"
        self.turn_mode = "answer"
        self.turn_had_step = False
        self.turn_text = ""
        self.pending: tuple | None = None
        self.asking: tuple | None = None       # question waiting for its screenshot
        self.ask_token = 0
        self.early = None                      # screenshot started when the talk keys were released
        self.shots: dict[int, capture.Shot] = {}
        self.last_turn_at = 0.0
        self.listening = False
        self.guide = Guide()
        self.watch = StepWatch()
        self.settler = Settler(calm_s=0.2)
        self.frames = AsyncFrames()

        # parts
        self.buddy = Buddy(self.s)
        self.overlay = OverlayController()
        self.overlay.on_bound_visible = self._on_drawings_window
        self.canvas = ExplainCanvas()
        self.canvas.closed.connect(self._canvas_closed)
        self.canvas.replay.connect(self._replay)
        self.stepbar = StepBar()
        self.stepbar.next.connect(lambda: self._guide_command("next"))
        self.stepbar.back.connect(lambda: self._guide_command("back"))
        self.stepbar.repeat.connect(lambda: self._guide_command("repeat"))
        self.stepbar.stop.connect(lambda: self._guide_command("stop"))
        self.panel = Panel(self.s)
        self._adapt_panel()
        self.speech = SpeechOut(self.s)
        self.speech.speaking.connect(self._on_speaking)
        self.speech.command.connect(self._on_command)
        self.speech.turn_done.connect(self._on_turn_spoken)
        self.speech.level.connect(lambda v: setattr(self.buddy, "level", v))
        self.speech.notice.connect(self._notice)
        self.recorder = Recorder()
        self.devices = DeviceWatcher(self)
        self.devices.changed.connect(self._on_audio_devices)
        self.stt = Transcriber(self.s.stt_model, self.s.stt_device)
        try:
            self.hooks = Hooks(self.s.ptt_combo)
        except ValueError:
            self.s.ptt_combo = "Ctrl+Win"
            self.hooks = Hooks("Ctrl+Win")
        self.hooks.ptt.connect(self._on_ptt)
        self.hooks.esc.connect(self._on_esc)
        self.hooks.mouse.connect(self._on_mouse)
        self.hooks.key.connect(self._on_key)
        self.hooks.shake.connect(self._on_shake)
        self.hooks.shaker.enabled = self.s.shake_to_stop
        self.hooks.shaker.set_sensitivity(self.s.shake_sensitivity)
        self.hooks.takeover.connect(self._on_takeover)
        self.hooks.esc2.connect(self._on_esc2)
        self.hotkeys = HotkeyManager()
        self.hotkeys.triggered.connect(self._on_hotkey)
        self._init_hands()
        self._make_tray()
        self._register_hotkeys()
        self._single_instance()

        self.level_timer = QTimer(self)
        self.level_timer.setInterval(33)
        self.level_timer.timeout.connect(self._feed_level)
        self.settle_timer = QTimer(self)
        self.settle_timer.setInterval(50 if screen.fast() else 600)
        self.settle_timer.timeout.connect(self._settle_tick)
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(5000)
        self.watch_timer.timeout.connect(self._watch_tick)
        self.watch_timer.start()

        self.buddy.keep_visible = lambda: bool(self.guide.active or self.hands.active)
        self.buddy.set_state("idle" if self.s.buddy_always else "hidden")
        self.stt.load_async(on_done=lambda ok: self.br.stt_ready.emit(ok))
        if mock:
            self.panel.add_note("Mock mode: scripted answers, no Claude usage.")
            self._new_session()
        elif not self.claude_path:
            self.panel.show_banner("Claude Code isn't installed. Install it, sign in, then restart.", "How to install")
            self.panel.sign_in.connect(lambda: webbrowser.open(INSTALL_URL))
        else:
            self.panel.sign_in.connect(self.sign_in)
            self._new_session()                # starts Claude Code now; it sends nothing until you ask
            self._check_auth()
        if not self.s.first_run_done:
            self.s.first_run_done = True
            self.s.save()
            QTimer.singleShot(800, self._first_run)

    # ================================================================ setup helpers
    def _adapt_panel(self):
        p = self.panel
        for w in (p.thumb, p.shot_label, p.btn_retake, p.btn_region, p.btn_drop):
            w.hide()
        p.auto_shot.setChecked(True)
        p.input.setPlaceholderText(f"Type here, or hold {self.s.ptt_combo} and talk")
        p.send.connect(lambda t: self.ask(t, detect_lang(t), via="text"))
        p.input.textChanged.connect(self._typing)
        p.stop.connect(self.stop_all)
        p.new_chat.connect(self.new_topic)
        p.open_settings.connect(self.open_settings)
        p.voice.connect(lambda: self.panel.set_status(f"Hold {self.s.ptt_combo} and talk, release to send."))
        p.speak_last.connect(self._replay)
        p.clear_drawings.connect(self._clear_visuals)
        p.btn_mic.setToolTip(f"Hold {self.s.ptt_combo} anywhere to talk")
        p.set_hotkey_hint("")
        p.view.setMarkdown(
            f"### Hi, I'm Buddy\n\nHold **{self.s.ptt_combo}**, ask out loud, let go.\n\n"
            "Ask me what something is, how something works, how to do something, or to just do it for you. "
            "Esc or a quick mouse shake stops me.")

    def _make_tray(self):
        self.icon = QIcon(make_icon_pixmap(64))
        self.icon_busy = QIcon(make_icon_pixmap(64, busy=True))
        self.qapp.setWindowIcon(self.icon)
        self.tray = QSystemTrayIcon(self.icon)
        self.tray.setToolTip(f"Claude Buddy - hold {self.s.ptt_combo} to talk")
        m = QMenu()
        m.addAction(QAction(f"Hold {self.s.ptt_combo} to talk", m, enabled=False))
        m.addAction(QAction("Open chat", m, triggered=self.panel.show_near_cursor))
        m.addAction(QAction("Stop talking / clear", m, triggered=self.stop_all))
        m.addAction(QAction("New topic", m, triggered=self.new_topic))
        m.addSeparator()
        m.addAction(QAction("Settings…", m, triggered=self.open_settings))
        m.addAction(QAction("Sign in to Claude…", m, triggered=self.sign_in))
        m.addAction(QAction("Open log folder", m, triggered=lambda: winutil.open_path(APP_DIR)))
        m.addSeparator()
        m.addAction(QAction("Quit Claude Buddy", m, triggered=self.quit))
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.panel.show_near_cursor() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    def _register_hotkeys(self):
        self.hotkeys.unregister_all()
        if self.s.hotkey_ask:
            err = self.hotkeys.register("chat", self.s.hotkey_ask)
            if err:
                log.info("chat hotkey: %s", err)

    def _on_hotkey(self, action):
        if action == "chat":
            self.panel.show_near_cursor()

    def _single_instance(self):
        self.server = QLocalServer(self)
        QLocalServer.removeServer(INSTANCE_KEY)
        self.server.listen(INSTANCE_KEY)
        self.server.newConnection.connect(self._on_instance)

    def _on_instance(self):
        """Another launch of the app: show the chat, or run a command (`claude-buddy --talk` / `--quit`)."""
        c = self.server.nextPendingConnection()
        cmd = ""
        if c.waitForReadyRead(200):
            cmd = bytes(c.readAll()).decode("utf-8", "ignore").strip()
        c.close()
        if cmd == "talk":
            self._on_ptt("release" if self.listening else "press")
        elif cmd == "quit":
            self.quit()
        else:
            self.panel.show_near_cursor()

    def _first_run(self):
        self.tray.showMessage("Claude Buddy is running",
                              f"Hold {self.s.ptt_combo}, ask out loud, and let go. The first start downloads the "
                              "speech model (one time).", QSystemTrayIcon.Information, 9000)
        self.panel.show_near_cursor()

    def _on_stt_ready(self, ok: bool):
        if ok:
            log.info("speech recognition ready (%s)", self.stt.device)
            self.speech.warm()
            self.speech.prefetch(FIXED_LINES)
        else:
            self._error("Voice recognition couldn't start: " + self.stt.error[:200] +
                        " You can still type in the chat window.")

    # ================================================================ auth / session
    def _check_auth(self):
        threading.Thread(target=lambda: self.br.auth.emit(auth_status(self.claude_path)), daemon=True).start()

    def _on_auth(self, st: dict):
        log.info("auth: %s", {k: st.get(k) for k in ("loggedIn", "authMethod", "subscriptionType", "error")})
        known, self.auth_known = self.auth_known, True
        if not st.get("loggedIn"):
            self.logged_in = False
            self.panel.show_banner("Sign Claude Code in with your Claude membership (one time).", "Sign in")
            return
        if not is_membership(st):
            self.panel.show_banner(f"Signed in with '{st.get('authMethod')}' - that bills the API. Sign in with "
                                   "your Claude account instead.", "Switch")
        else:
            self.panel.hide_banner()
        was = self.logged_in
        self.logged_in = True
        if not was and (known or self.session is None):      # just signed in: start over with the new account
            self._new_session()
        if not self.hands.claude_path:
            self.hands.claude_path = self.claude_path or ""
        QTimer.singleShot(1500, self.hands.prewarm)

    def sign_in(self):
        if not self.claude_path:
            webbrowser.open(INSTALL_URL)
            return
        winutil.open_console([self.claude_path, "auth", "login", "--claudeai"], "Sign in to Claude")
        for i in range(1, 61):
            QTimer.singleShot(5000 * i, lambda: None if self.logged_in else self._check_auth())

    def _new_session(self):
        if self.session:
            self.session.close()
            self.session.deleteLater()
        sp = SYSTEM_PROMPT + (f"\n\n# User preferences\n{self.s.extra_instructions}" if self.s.extra_instructions else "")
        self.session = ClaudeSession(self.claude_path or "", self.s.model, sp, self.s.allow_web, mock=self.mock)
        self.session.delta.connect(self._on_delta)
        self.session.finished.connect(self._on_finished)
        self.session.failed.connect(self._on_failed)
        self.session.rate_limit.connect(self._on_rate_limit)
        self.session.stalled.connect(self._on_stalled)
        self.session.retrying.connect(self._on_retrying)
        if self.logged_in or not self.auth_known:
            try:
                self.session.start()
            except Exception as e:  # noqa: BLE001
                self._error(f"Couldn't start Claude Code: {e}")

    def new_topic(self):
        self.stop_all()
        self._guide_end(quiet=True)
        self.pending = None
        self.tray.setIcon(self.icon)
        self.panel.clear_chat()
        self._fresh_conversation()

    def _fresh_conversation(self):
        if self.session:
            self.session.reset()               # (the next one starts right away, so asking stays quick)
        else:
            self._new_session()
        self.last_turn_at = 0.0

    def _idle_too_long(self) -> bool:
        return bool(self.last_turn_at) and time.time() - self.last_turn_at > self.s.idle_reset_minutes * 60 \
            and not self.guide.active and not self.canvas.is_open and not self._answering()

    def _on_stalled(self, secs: float):
        log.info("nothing from Claude for %.0f s", secs)
        if self._answering() or self._hands_running():
            self.buddy.caption("האינטרנט איטי, עוד רגע…" if _is_he(self) else
                               "Slow connection, still working on it…", 8)

    def _on_retrying(self, attempt: int, msg: str):
        log.info("retry %d: %s", attempt, msg)
        if attempt > 1:                        # the first one usually recovers in half a second
            self.buddy.caption(msg, 8)

    def _typing(self):
        """A question is being typed: get the connections ready meanwhile."""
        if self.panel.input.toPlainText().strip():
            self.speech.warm()
            self._start_session()

    def _start_session(self):
        if self.session and not self.mock and (self.logged_in or not self.auth_known):
            try:
                self.session.start()           # does nothing if it's running
            except Exception as e:  # noqa: BLE001
                log.warning("couldn't start claude: %s", e)

    # ================================================================ push-to-talk
    def _on_ptt(self, act: str):
        if act == "press":
            take = self.recorder.arm()
            self.listening = True
            self.buddy.set_state("listening")        # instant feedback; the rest may take a moment
            winutil.probe_cursor()
            self._barge_in()
            threading.Thread(target=self._open_mic, args=(self.s.mic_name, take), daemon=True).start()
            self.speech.warm()
            self.stt.wake()
            self._start_session()
            if not self.stt.ready.is_set():
                self.buddy.caption("Still getting my ears ready (first start downloads the speech model)…", 4)
            self.level_timer.start()
        elif act == "release":
            if not self.listening:
                return
            self._t = {"release": time.monotonic()}
            self.listening = False
            self.level_timer.stop()
            self.buddy.set_state("transcribing")
            threading.Thread(target=self._transcribe_worker, daemon=True).start()
        elif act in ("tap", "cancel"):
            self.listening = False
            self.level_timer.stop()
            self.recorder.cancel()
            self.buddy.set_state("idle")
            if act == "tap":
                if self.panel.isVisible():
                    self.panel.hide()
                else:
                    self.panel.show_near_cursor()

    def _open_mic(self, name: str, take):
        """Worker thread: a Bluetooth headset can take over a second to open."""
        if not self.recorder.start(name, take) and self.recorder.error:
            self.br.mic_failed.emit(self.recorder.error)

    def _on_mic_failed(self, msg: str):
        if self.listening:
            self.listening = False
            self.level_timer.stop()
        self._error(msg)

    def _feed_level(self):
        self.buddy.level = self.recorder.level

    def _transcribe_worker(self):
        # The screenshot is taken while the words are being recognised, so it costs no extra time - and it
        # shows the screen as it was when the user finished asking.
        self.early = None
        if capture.can_capture_off_gui() and not self.hands.active:
            self.early = _pool.submit(Screens, self.s)
        audio = self.recorder.stop(tail=0.25)
        if self.recorder.lost and len(audio) < 16000 * 0.5:
            self.br.stt_error.emit("The microphone disconnected while you were talking. Try again.")
            return
        if self.recorder.late:
            self.br.stt_error.emit("The microphone wasn't ready yet. Hold the keys a moment longer.")
            return
        try:
            hint = self.guide.step.get("text", "") if self.guide.active else ""
            text, lang = self.stt.transcribe(audio, hint=hint)
        except Exception as e:  # noqa: BLE001
            log.exception("transcription failed")
            self.br.stt_error.emit(str(e))
            return
        self.br.transcribed.emit(text, lang)

    def _on_transcribed(self, text: str, lang: str):
        log.info("heard (%s): %s", lang, text)
        if getattr(self, "_t", None):
            self._t["heard"] = time.monotonic()
        if not text:
            self.buddy.set_state("idle")
            self.buddy.caption("I didn't catch that - hold the keys while you talk.", 3)
            return
        self.last_lang = lang or detect_lang(text)
        if self._hands_voice_input(text):
            self.buddy.set_state("idle")
            self.buddy.caption(f"🎤 {text}", 2)
            return
        if self.guide.active:
            cmd = voice_command(text)
            if cmd:
                self.buddy.set_state("idle")
                self.buddy.caption(f"🎤 {text}", 2)
                self._guide_command(cmd)
                return
        self.ask(text, lang or detect_lang(text), via="voice")

    def _answering(self) -> bool:
        return self.asking is not None or bool(self.session and self.session.busy)

    def _interrupt(self):
        """Stop the answer being prepared or written, if any."""
        if self.asking is not None:             # not sent yet: just forget it
            self.asking = self.pending = None
            self.tray.setIcon(self.icon)
            self.panel.end_answer("(stopped)", kind="answer")
        elif self.session and self.session.busy:
            self.session.interrupt()

    def _barge_in(self):
        """New push-to-talk interrupts whatever Buddy is doing (but keeps a diagram / guide in place)."""
        self.speech.stop()
        self._interrupt()
        if not self.guide.active:
            self.overlay.clear()
        self.buddy.release()
        self.buddy.hide_caption()

    def _on_shake(self):
        """Shake the mouse = dismiss everything: stops speech, any answer being written and any task Buddy
        is doing, and clears the drawings, the sketch tab, the guide and the captions."""
        showing = (self.speech.busy() or self._answering() or self._hands_running()
                   or self.overlay.active or self.canvas.is_open or self.guide.active
                   or self.stepbar.isVisible() or self.buddy.cap.isVisible())
        if not showing:
            return
        log.info("shake: dismissing everything")
        self.speech.stop()
        self._interrupt()
        if self._hands_running():
            self.hands_stop("shake")
        self._guide_end(quiet=True)
        self._clear_visuals()
        self.buddy.dismiss()
        self.buddy.set_state("idle")
        self.buddy.wobble()

    def _on_drawings_window(self, visible: bool):
        """The window the drawings belong to went behind another program (or came back)."""
        if not visible:
            self.buddy.release()
            self.buddy.hide_caption()
        elif self.guide.active and self.overlay.items:
            it = self.overlay.items[-1]
            if it.snapped:
                cx, cy = (it.snapped[0] + it.snapped[2]) / 2, (it.snapped[1] + it.snapped[3]) / 2
            else:
                cx, cy = it.x, it.y
            tip = phys_to_logical(cx + self.overlay.dx, cy + self.overlay.dy)
            self.buddy.fly(QPointF(tip.x() + 6, tip.y() + 6), pin=True)

    # ================================================================ hands ("do it for me")
    def _init_hands(self):
        self.pending_do: dict | None = None
        self.hands_voice = False
        self.rate_info: dict = {}
        self.hands = Hands(self.s, self.claude_path or "", mock=self.mock)
        if hasattr(self.hooks, "note_injection"):
            self.hands.on_activity = self.hooks.note_injection
        self.drivebar = DriveBar()
        self.glows = Glows()
        h = self.hands
        h.status.connect(self._hands_status)
        h.state_changed.connect(self._hands_state)
        h.target.connect(self._hands_target)
        h.say.connect(self._hands_say)
        h.turn_finished.connect(self._hands_turn_done)
        h.confirm_needed.connect(self._hands_confirm)
        h.question.connect(self._hands_question)
        h.finished.connect(self._hands_finished)
        h.failed.connect(self._on_failed)
        h.rate_limit.connect(self._on_rate_limit)
        h.stalled.connect(self._on_stalled)
        h.retrying.connect(self._on_retrying)
        self.drivebar.pause.connect(lambda: self.hands.pause("button"))
        self.drivebar.resume.connect(self.hands.resume)
        self.drivebar.stop.connect(lambda: self.hands_stop("button"))
        self.drivebar.yes.connect(lambda: self.hands.answer_confirm(True))
        self.drivebar.no.connect(lambda: self.hands.answer_confirm(False))

    def _hands_running(self) -> bool:
        return self.hands.active

    def hands_stop(self, why: str):
        if self.hands.active:
            self.speech.stop()
            self.hands_voice = False
            self.hands.stop(why)
            self.drivebar.set_mode("done", "Stopped")

    def _start_do(self, args: dict, lang: str):
        task = str(args.get("task", "")).strip()
        if not task:
            return
        if not self.s.do_mode:
            self.speech.say("Doing things for you is turned off in Settings. I can walk you through it instead.")
            return
        self.canvas.close_canvas()
        self._guide_end(quiet=True)
        self.overlay.clear()
        self.panel.add_note(f"🖐 Doing: {task}")
        self.hands.start_task(task, bool(args.get("simple")), lang)

    def _hands_status(self, text: str):
        if self.hands.state in ("run", "done"):
            self.drivebar.set_text(text)

    def _hands_state(self, st: str):
        self.hooks.set_driving(st == "run")
        if st == "run":
            self.drivebar.set_mode("run")
            self.glows.show()
            self.tray.setIcon(self.icon_busy)
        elif st == "paused":
            self.drivebar.set_mode("paused", "Paused - you have control. Say \"continue\" when ready.")
            self.glows.show(paused=True)
        elif st == "done":
            self.drivebar.set_mode("done", "Done ✓")
            self.glows.hide()
        elif st == "idle":
            self.glows.hide()
            QTimer.singleShot(1500, lambda: None if self.hands.active else fade.fade_out(self.drivebar))
            self.tray.setIcon(self.icon)
            self.buddy.release()
            if self.buddy.state not in ("listening", "transcribing", "speaking"):
                self.buddy.set_state("idle")

    def _hands_target(self, x: float, y: float, label: str, action: str):
        p = phys_to_logical(x, y)
        self.buddy.fly(QPointF(p.x() + 6, p.y() + 6), pin=False, hold=1.2, fast=True)

    def _hands_say(self, chunk: str):
        if not self.hands_voice:
            self.hands_voice = True
            self.speech.begin_turn()
        self.speech.add_text(chunk)
        self.panel.append_delta(chunk) if self.panel.isVisible() else None

    def _hands_turn_done(self):
        if self.hands_voice:
            self.speech.end_turn()
            self.hands_voice = False

    def _hands_confirm(self, what: str):
        self.drivebar.set_mode("confirm", f"OK to {what}?")
        self.hooks.set_driving(False)
        self.hands_voice = False
        self.speech.say(f"Should I {what}? Say yes or no." if not _is_he(self) else
                        f"לבצע: {what}? תגיד כן או לא.")
        self.buddy.caption(f"OK to {what}?  (say yes / no)", self.s.confirm_timeout)

    def _hands_question(self, q: str):
        self.hands_voice = False
        self.speech.say(q)
        self.buddy.caption(f"❓ {q}", 30)
        self.drivebar.set_text(f"❓ {q}")

    def _hands_finished(self, summary: str):
        if summary:
            self.panel.add_note(f"✓ {summary[:300]}")
        log.info("hands finished; tokens this task: %d", self.hands.task_tokens)

    def _on_rate_limit(self, info: dict):
        self.rate_info = info or {}
        used = _utilization(self.rate_info)
        if used is not None:
            self.tray.setToolTip(f"Claude Buddy - hold {self.s.ptt_combo} to talk\n"
                                 f"Claude usage this 5-hour window: {int(used * 100)}%")
        if used is not None and used >= 0.8 and not getattr(self, "_warned_limit", False):
            self._warned_limit = True
            self.panel.add_note(f"Heads up: you've used about {int(used * 100)}% of your current Claude "
                                f"usage window.")

    def _on_takeover(self, how: str):
        if self.hands.state == "run":
            log.info("takeover by %s", how)
            self.hands.pause(how)
            self.speech.stop()
            self.hands_voice = False
            self.buddy.caption("You've got it. Say \"continue\" when you want me back.", 4)

    def _on_esc2(self):
        if self.hands.active:
            self.hands_stop("esc")
            self.buddy.caption("Stopped.", 1.5)

    def _hands_voice_input(self, text: str) -> bool:
        """Spoken input while a task is running. True if handled."""
        h = self.hands
        if not h.active:
            return False
        low = text.lower().strip(" .!?,")
        wait = h.waiting_for_user
        if wait == "confirm":
            yn = yes_no(low)
            if yn is None:
                self.buddy.caption("Say yes or no.", 3)
                return True
            h.answer_confirm(yn)
            self.buddy.caption("👍" if yn else "OK, not doing that.", 1.5)
            return True
        if wait == "question":
            h.answer_question(text)
            return True
        if re.fullmatch(r"(stop|cancel|abort|enough|עצור|תפסיק|בטל|די)( it| now| please)?", low):
            self.hands_stop("voice")
            return True
        if h.state == "paused" and re.fullmatch(r"(continue|go on|go ahead|resume|carry on|keep going|"
                                                r"המשך|תמשיך|קדימה)( please)?", low):
            h.resume()
            return True
        if re.fullmatch(r"(pause|wait|hold on|רגע|חכה)", low):
            h.pause("voice")
            return True
        h.tell(text)
        return True

    def _on_esc(self):
        if self.listening:
            self._on_ptt("cancel")
            return
        if self.hands.active:
            self.speech.stop()
            self.hands_voice = False
            self.buddy.caption("Press Esc again to stop the task.", 2)
            return
        busy = self._answering() or self.canvas.is_open or self.guide.active \
            or self.overlay.active
        if busy:
            self.stop_all()
            self._guide_end(quiet=True)

    def stop_all(self):
        self.speech.stop()
        self.hands_stop("stop all")
        self._interrupt()
        self._clear_visuals()
        self.buddy.set_state("idle")

    def _clear_visuals(self):
        self.overlay.clear()
        self.canvas.close_canvas()
        self.buddy.release()
        self.buddy.fade_caption()

    # ================================================================ asking Claude
    def ask(self, question: str, lang: str, via: str = "voice", internal: bool = False):
        if not self.claude_path and not self.mock:
            self._error("Claude Code isn't installed yet.")
            return
        if not self.logged_in and self.auth_known:
            self._error("Sign in to Claude first (button in the chat window).")
            self.panel.show_near_cursor()
            self._check_auth()
            return
        if self.session is None:
            self._new_session()
        if self._answering():
            self.pending = (question, lang, via, internal)
            return
        early, self.early = self.early, None
        if self._idle_too_long():
            log.info("idle: starting a fresh conversation")
            self._fresh_conversation()
        self.turn_lang = lang
        self.turn += 1
        self.parser = StreamParser()
        self.turn_mode = "guide" if self.guide.active else "answer"
        self.turn_had_step = False
        self.turn_text = ""
        self.speech.begin_turn()
        self.buddy.set_state("thinking")
        self.tray.setIcon(self.icon_busy)
        want = via != "text" or self.panel.auto_shot.isChecked()
        if not internal:
            self.panel.add_user(question, want)
        self.panel.begin_answer(self.turn_mode)
        self.last_turn_at = time.time()
        self.asking = (question, lang, via)
        self.ask_token += 1
        token = self.ask_token
        if not capture.can_capture_off_gui():
            self._on_screens(token, Screens(self.s, want))
            return
        job = early if early is not None and via == "voice" else _pool.submit(Screens, self.s, want)
        job.add_done_callback(lambda j: self.br.screens.emit(token, j.result()))

    def _on_screens(self, token: int, scr: Screens):
        """The screenshot is ready: send the question with it."""
        if token != self.ask_token or self.asking is None:
            return                              # interrupted meanwhile
        (question, lang, via), self.asking = self.asking, None
        ctx = {"window": scr.title[:120], "lang": lang, "via": via, "guide": self.guide.summary()}
        if scr.private:
            ctx["privacy"] = True
        text = turn_text(question, scr.infos, ctx)
        if scr.shots:
            self.shots = scr.shots
        try:
            self.session.ask(text, images=scr.jpegs)
        except Exception as e:  # noqa: BLE001
            log.exception("ask failed")
            self._on_failed("error", str(e))

    def _on_delta(self, chunk: str):
        t = getattr(self, "_t", None)
        if t is not None and "first_text" not in t:
            t["first_text"] = time.monotonic()
        self._dispatch(self.parser.feed(chunk))

    def _dispatch(self, events):
        for e in events:
            if isinstance(e, Speech):
                self.turn_text += e.text
                self.speech.add_text(e.text)
                self.panel.append_delta(e.text)
            elif isinstance(e, Command):
                if e.name == "mode" and isinstance(e.args, str):
                    self.turn_mode = e.args.strip().lower()
                    self.panel.stream_kind = self.turn_mode
                if e.name in ("step", "done"):
                    self.turn_had_step = True        # (a step to show, or the guide's own ending)
                if e.name == "do":
                    self.pending_do = e.args if isinstance(e.args, dict) else {"task": str(e.args)}
                    if self.s.do_mode:
                        self.hands.prepare(simple=bool(self.pending_do.get("simple")))
                    continue
                self.speech.add_command(e)

    def _on_finished(self, full: str, info: dict):
        cut = bool(info.get("interrupted"))         # by the user (or @done): don't act on what's left of it
        if cut:
            self.pending_do = None
        else:
            self._dispatch(self.parser.flush())
        if self.parser.errors:
            log.info("protocol issues: %s", self.parser.errors)
        self.speech.end_turn()
        self.tray.setIcon(self.icon)
        self.panel.end_answer(self.turn_text.strip(), kind=self.turn_mode)
        log.info("turn %d done (%s) in %s ms", self.turn, self.turn_mode, info.get("duration_ms"))
        if (not cut and self.turn_mode == "guide" and self.guide.active and not self.turn_had_step
                and not self.guide.waiting and not self.guide.settling
                and not (self.pending and self.pending[2] == "guide")):
            # No next step and no @done: nothing is left to show, so close the guide instead of leaving
            # the last step hanging (after the answer has been spoken).
            log.info("guide: turn ended without a next step - finishing")
            self._guide_finish("")
        if self.pending_do:
            do, self.pending_do = self.pending_do, None
            self._start_do(do, self.turn_lang)
        if self.pending:
            q, lang, via, internal = self.pending
            self.pending = None
            QTimer.singleShot(50, lambda: self.ask(q, lang, via, internal))

    def _on_failed(self, kind: str, msg: str):
        self.tray.setIcon(self.icon)
        self.panel.set_busy(False)
        log.warning("claude failed (%s): %s", kind, msg)
        if kind == "auth":
            self.logged_in = False
            self.panel.show_banner("Sign Claude Code in with your Claude membership to continue.", "Sign in")
            self._error("I'm not signed in to your Claude account. Click Sign in in the chat window.")
        elif kind == "limit":
            self._error(f"You've hit your Claude usage limit. {msg}")
        elif kind == "crash":
            self._error(LOST)
        else:
            self._error(msg[:300])
        if self.pending:
            self.pending = None

    def _on_audio_devices(self, kind: str, name: str):
        """A mic or speaker was plugged in / removed / made the default while Buddy was running."""
        if not name:
            return
        if kind == "mic" and self.s.mic_name:
            from .audio_in import list_mics
            if any(self.s.mic_name.lower() in m.lower() for m in list_mics()):
                return          # the user picked a specific mic and it's still there
        icon = "🎤" if kind == "mic" else "🔊"
        self.buddy.caption(f"{icon} Now using {name}", 3)

    def _notice(self, msg: str):
        self.panel.add_note(msg)

    def _error(self, msg: str):
        log.info("error shown: %s", msg)
        self.panel.add_error(msg)
        self.buddy.set_state("idle")
        self.speech.say(msg.split("(")[0][:200])
        self.buddy.caption(msg, 6)

    # ================================================================ timeline callbacks
    def _reaim(self, nid: str):
        if not self.canvas.is_open or self.canvas.focus_id != str(nid).partition(".")[0]:
            return
        p = self.canvas.node_center(nid)
        if p is not None and self.buddy.pinned:
            self.buddy.fly(p, pin=True, fast=True)

    def _on_speaking(self, text: str):
        t = getattr(self, "_t", None)
        if t and "release" in t and "voice" not in t:
            t["voice"] = time.monotonic()
            r = t["release"]
            log.info("timing: heard %.2fs, first words from Claude %.2fs, answer shown/spoken %.2fs after you let go",
                     t.get("heard", r) - r, t.get("first_text", r) - r, t["voice"] - r)
        if self.buddy.state != "listening":
            self.buddy.set_state("speaking")
        if self.canvas.is_open:
            self.canvas.set_caption(text)
        else:
            self.buddy.caption(text)

    def _on_turn_spoken(self, turn: int):
        if self.listening or self.buddy.state == "transcribing":
            return
        self.buddy.set_state("idle")
        if self.canvas.is_open:
            self.canvas.show_all()
            self.canvas.set_caption("")
            self.canvas.unfocus()
            self.buddy.release()
        if self.guide.active and self.guide.step.get("action") == "look" and self.guide.waiting:
            QTimer.singleShot(1200, lambda: self._guide_step_done("look"))

    def _on_command(self, cmd: Command):
        n = cmd.name
        try:
            if n == "mode":
                mode = str(cmd.args).strip().lower()
                if mode == "explain":
                    self._open_canvas()
                elif mode == "guide":
                    self.buddy.wake()
                    if self.s.refine_pointing and not self.mock:
                        refine.prewarm(self.claude_path)
                    if not self.guide.active:
                        self.guide.active, self.guide.count, self.guide.goal = True, 0, ""
                    self.canvas.close_canvas()
                else:
                    self.canvas.close_canvas()
            elif n == "scene":
                self._open_canvas()
                if isinstance(cmd.args, dict):
                    self.canvas.set_scene(cmd.args)
            elif n == "show":
                self.canvas.show_ids(cmd.ids())
            elif n == "focus":
                ids = cmd.ids()
                if ids:
                    self.canvas.focus(ids[0])
                    p = self.canvas.node_center(ids[0])
                    if p is not None:
                        self.buddy.fly(p, pin=True)
                    # the whiteboard may still be gliding to it: re-aim once it has settled
                    for ms in (450, 1000):
                        QTimer.singleShot(ms, lambda nid=ids[0]: self._reaim(nid))
            elif n == "unfocus":
                self.canvas.unfocus()
            elif n == "note":
                self.canvas.note(str(cmd.arg("near", "")), str(cmd.arg("text", "")))
            elif n == "point" and isinstance(cmd.args, dict):
                self._resolve_target(cmd.args, kind="point")
            elif n in ("plan", "step") and self.guide.done_turn == self.turn:
                log.info("guide: ignoring @%s after @done", n)
            elif n == "plan":
                self.guide.active = True
                self.guide.goal = str(cmd.arg("goal", ""))
            elif n == "step" and isinstance(cmd.args, dict):
                self._guide_show_step(cmd.args)
            elif n == "done":
                self._guide_finish(str(cmd.arg("summary", "")))
        except Exception:  # noqa: BLE001
            log.exception("command %s failed", n)

    def _open_canvas(self):
        if not self.canvas.is_open:
            scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            self.overlay.clear()
            self.canvas.open_on(scr)
            self.canvas.hint = f"Click anywhere or Esc to close  ·  hold {self.s.ptt_combo} to ask a follow-up"
            self.buddy.raise_all()

    def _canvas_closed(self):
        self.buddy.release()
        if self.turn_mode == "explain" and (self._answering() or self.speech.q.qsize()):
            self.speech.stop()
            self._interrupt()
            self.buddy.set_state("idle")

    def _replay(self):
        if self.speech.record:
            if self.turn_mode == "explain" and not self.canvas.is_open:
                self._open_canvas()
            if self.canvas.is_open and self.canvas.lay:
                self.canvas.visible = {}
            self.speech.replay()

    # ================================================================ pointing (answer + guide)
    def _resolve_target(self, args: dict, kind: str):
        """Map Claude's image coords to the real screen, then snap/refine in a thread."""
        n = int(args.get("screen", 1) or 1)
        shot = self.shots.get(n) or self.shots.get(1)
        if not shot:
            return
        try:
            x, y = float(args.get("x")), float(args.get("y"))
        except (TypeError, ValueError):
            return
        x = min(max(x, 0), shot.img_w - 1)
        y = min(max(y, 0), shot.img_h - 1)
        px, py = shot.to_phys(x, y)
        token = self.guide.token
        bounds = (shot.phys_left, shot.phys_top, shot.phys_w, shot.phys_h)
        text = str(args.get("text", "") or "")
        label = str(args.get("label", "") or text)
        action = str(args.get("action", "click"))

        def work():
            rect = None
            if self.s.snap_to_ui:
                rect = snap.snap(px, py, text, shot.phys_w * shot.phys_h,
                                 radius=max(140, 100 * shot.scale + 60), budget=1.2)
            fx, fy = px, py
            if rect is None and self.s.refine_pointing and not self.mock and \
                    (kind == "step" and action in ("click", "double_click", "right_click", "type", "drag")):
                r = refine.refine(self.claude_path, px, py, text, label, bounds)
                if r:
                    fx, fy = r
                    rect = snap.snap(fx, fy, text, shot.phys_w * shot.phys_h, radius=60, budget=0.6) if text else None
            self.br.resolved.emit({"kind": kind, "token": token, "turn": self.turn, "x": fx, "y": fy,
                                   "rect": rect, "label": label, "args": args, "bounds": bounds})
        threading.Thread(target=work, daemon=True).start()

    def _on_resolved(self, r: dict):
        if r["kind"] == "step" and (r["token"] != self.guide.token or not self.guide.active):
            return
        if r["kind"] == "point" and r["turn"] != self.turn:
            return
        rect = r["rect"]
        it = Item("point", r["x"], r["y"], label=r["label"], snapped=rect)
        if r["kind"] == "point":
            items = [i for i in self.overlay.items if i.label != it.label][-2:] + [it]
            self.overlay.show_items(items, self.s.annotation_seconds or 30, False, winutil.cursor_pos())
        else:
            self.overlay.show_items([it], 0, False, winutil.cursor_pos())
        cx, cy = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2) if rect else (r["x"], r["y"])
        tip = phys_to_logical(cx, cy)
        self.buddy.fly(QPointF(tip.x() + 6, tip.y() + 6), pin=r["kind"] == "step", hold=3.0)
        if r["kind"] == "step":
            if rect:
                tgt = Target(rect[0], rect[1], rect[2], rect[3], snapped=True)
            else:
                tgt = Target(r["x"], r["y"], r["x"], r["y"])
            step = r["args"]
            self.guide.screen_bounds = r["bounds"]
            self.watch.arm(str(step.get("action", "click")), tgt, keys=str(step.get("keys", "")))
            self.guide.waiting = True
            self.hooks.set_mouse_watch(self.watch.needs_mouse())
            self.hooks.watch_keys = self.watch.needs_keys()
            self._grab_baseline()
            log.info("guide step %s armed: %s %s snapped=%s", step.get("n"), step.get("action"), step.get("text"),
                     bool(rect))

    # ================================================================ guide mode
    def _guide_show_step(self, step: dict):
        g = self.guide
        g.active = True
        g.count += 1
        g.token += 1
        g.step = step
        g.waiting = False
        g.settling = ""
        if g.count > MAX_GUIDE_STEPS:
            self._guide_end(say="That's a lot of steps - let's pause here. Ask me again if you want to continue.")
            return
        verb = {"click": "Click", "double_click": "Double-click", "right_click": "Right-click", "type": "Type in",
                "key": "Press", "scroll": "Scroll", "drag": "Drag", "look": "Look at"}.get(step.get("action"), "")
        what = step.get("keys") if step.get("action") == "key" else (step.get("text") or step.get("label") or "")
        scr = QGuiApplication.screenAt(QCursor.pos())
        self.stepbar.show_step(int(step.get("n", g.count) or g.count), f"{verb} {what}".strip(), scr)
        self.panel.add_step(int(step.get("n", g.count) or g.count), f"{verb} {what}".strip())
        if step.get("action") == "key":
            self.watch.arm("key", None, keys=str(step.get("keys", "")))
            self.guide.waiting = True
            self.hooks.watch_keys = True
            self.hooks.set_mouse_watch(False)
            return
        if step.get("action") == "look" and "x" not in step:
            self.guide.waiting = True
            return
        self._resolve_target(step, kind="step")

    def _on_mouse(self, kind: str, x: int, y: int):
        g = self.guide
        if not g.active or not (g.waiting or g.settling):
            return
        if g.settling:
            if kind in ("ldown", "rdown", "mdown", "wheel"):
                self._guide_more_input()
            return
        if x < 0 or y < 0:
            # Wayland: we know a click happened but not where - look at the screen to see what it did
            if kind in ("ldown", "rdown") and self.watch.needs_mouse():
                log.info("guide: click at unknown position -> checking the screen")
                self._guide_step_done("next")
            return
        sb = self.stepbar.phys_rect()
        if sb and sb[0] <= x <= sb[2] and sb[1] <= y <= sb[3]:
            return
        if self.panel.isVisible():
            g = self.panel.frameGeometry()
            from .overlay import logical_to_phys
            l, t = logical_to_phys(QPointF(g.left(), g.top()))
            r_, b = logical_to_phys(QPointF(g.right(), g.bottom()))
            if l <= x <= r_ and t <= y <= b:
                return
        res = self.watch.on_mouse(kind, x, y)
        if res:
            log.info("guide mouse %s at %d,%d -> %s", kind, x, y, res)
        if res == "hit":
            self._guide_step_done("hit")
        elif res == "off":
            self._start_off_target(x, y)

    def _on_key(self, vk: int, down: bool):
        if self.guide.active and self.guide.settling and down:
            self._guide_more_input()
            return
        if not self.guide.active or not self.guide.waiting:
            return
        if self.watch.on_key(vk, down) == "hit":
            self._guide_step_done("hit")

    def _guide_step_done(self, reason: str):
        g = self.guide
        if not g.active or g.settling:
            return
        g.waiting = False
        g.settling = reason
        g.last_input = time.monotonic()
        self.watch.disarm()
        self.hooks.set_mouse_watch(True)     # more clicks (a double click, a menu, then its item) restart
        self.hooks.watch_keys = True         # the wait, so Buddy only looks after the LAST one
        self.overlay.clear()                 # the step's highlight disappears right away
        self.buddy.release()
        if reason in ("hit", "next", "skip"):
            self.speech.stop()
        self.stepbar.set_text("Nice - checking what happened…" if reason in ("hit", "next") else "One moment…")
        self.buddy.set_state("thinking")
        self._settle_again()
        self.settle_timer.start()

    def _start_off_target(self, x: int, y: int):
        g = self.guide
        g.settling = "off"
        g.last_input = time.monotonic()
        g.off_extra = "somewhere else"

        def work(token=g.token):
            name = snap.name_at(x, y)[:60]
            if name and g.token == token:
                g.off_extra = f'"{name}"'
        threading.Thread(target=work, daemon=True).start()
        self._settle_again()
        self.settle_timer.start()

    def _frame_bounds(self) -> tuple:
        b = self.guide.screen_bounds
        if not b:
            m = winutil.monitor_at(*winutil.cursor_pos())
            b = (m["left"], m["top"], m["width"], m["height"])
        return b

    def _next_frame(self):
        """(small picture of the guide's screen, when it was taken), or None if there's no new one yet."""
        try:
            if capture.can_capture_off_gui():
                return self.frames.poll(self._frame_bounds())
            return grab_small(*self._frame_bounds()), time.monotonic()
        except Exception:  # noqa: BLE001
            return None

    def _grab_baseline(self):
        """Remember how the screen looks before the user acts on this step."""
        self.settler.baseline = None
        token = self.guide.token

        def work():
            try:
                f = grab_small(*self._frame_bounds())
            except Exception:  # noqa: BLE001
                return
            if self.guide.token == token and self.guide.waiting:
                self.settler.baseline = f
        if capture.can_capture_off_gui():
            _pool.submit(work)
        else:
            work()

    def _settle_again(self):
        self.settler.start(baseline=self.settler.baseline)
        self.frames.reset()

    def _quiet_needed(self) -> float:
        g = self.guide
        sure = g.settling in ("next", "skip", "look") or \
            g.settling == "hit" and g.step.get("action") in ("double_click", "key", "type")
        return GUIDE_QUIET_SURE_S if sure else GUIDE_QUIET_S

    def _guide_more_input(self):
        """Another click/key while we wait: start waiting again so the screenshot shows the end result."""
        g = self.guide
        g.last_input = time.monotonic()
        self._settle_again()

    def _settle_tick(self):
        r = self._next_frame()
        if r is None or not self.settler.feed(r[0], now=r[1]):
            return
        f = r[0]
        if time.monotonic() - self.guide.last_input < self._quiet_needed():
            return                           # you're still clicking/typing: wait for a quiet moment
        self.settle_timer.stop()
        self.hooks.set_mouse_watch(False)
        self.hooks.watch_keys = False
        g = self.guide
        reason, g.settling = g.settling, ""
        if not g.active:
            return
        if reason == "off":
            if self.settler.changed_since_baseline(f, 0.02):
                self.watch.disarm()
                self.hooks.set_mouse_watch(False)
                self.overlay.clear()
                self.buddy.release()
                self.speech.stop()
                self._guide_continue("off", g.off_extra)
            else:
                self.settler.baseline = f      # nothing happened (focus click) - keep waiting
                self.hooks.set_mouse_watch(self.watch.needs_mouse())
                self.hooks.watch_keys = self.watch.needs_keys()
            return
        self._guide_continue(reason)

    def _guide_continue(self, event: str, extra: str = ""):
        msg = guide_followup(event, self.guide.step, extra)
        self.ask(msg, detect_lang(self.turn_text or ""), via="guide", internal=True)

    def _guide_command(self, cmd: str):
        g = self.guide
        if not g.active:
            return
        if cmd == "stop":
            self._guide_end(say=GUIDE_STOP)
        elif cmd == "repeat":
            self.speech.replay()
        elif cmd == "back":
            self.overlay.clear()
            self.watch.disarm()
            self._guide_continue("back")
        elif cmd in ("next", "skip"):
            if g.settling:
                return
            if not g.waiting:          # step not armed yet: just continue
                self._guide_continue(cmd)
                return
            self._guide_step_done(cmd)

    def _guide_finish(self, summary: str):
        self.guide.done_turn = self.turn
        if self.pending and self.pending[2] == "guide":
            self.pending = None                 # no more guide follow-ups / screenshots
        if self._answering():
            self._interrupt()                   # nothing more to explain after @done
        self.stepbar.show_step(0, "✓ Done" + (f" - {summary}" if summary else ""),
                               QGuiApplication.screenAt(QCursor.pos()))
        QTimer.singleShot(5000, lambda: None if self.guide.active else fade.fade_out(self.stepbar))
        self.panel.add_note("✓ Done" + (f" - {summary}" if summary else ""))
        self._guide_end(quiet=True, keep_bar=True)

    def _guide_end(self, quiet: bool = False, say: str = "", keep_bar: bool = False):
        g = self.guide
        g.active, g.waiting, g.settling, g.step = False, False, "", {}
        g.token += 1
        g.goal, g.count, g.off_extra, g.screen_bounds = "", 0, "", None
        if self.pending and self.pending[2] == "guide":
            self.pending = None
        self.watch.disarm()
        self.settle_timer.stop()
        self.hooks.set_mouse_watch(False)
        self.hooks.watch_keys = False
        self.overlay.clear()
        self.buddy.release()
        self.buddy.hide_now()
        if not keep_bar:
            fade.fade_out(self.stepbar)
        if say:
            self.speech.say(say)

    def _watch_tick(self):
        if self.session and self._idle_too_long():
            log.info("idle: next question starts a fresh conversation")
            self._fresh_conversation()         # now, so that question doesn't wait for it
        if not self.guide.active or not self.guide.waiting:
            return
        r = self.watch.tick()
        if r == "nudge":
            self.speech.say(NUDGE)
        elif r == "expire":
            self._guide_end(quiet=True)

    # ================================================================ settings / quit
    def open_settings(self):
        before = (self.s.model, self.s.allow_web, self.s.extra_instructions, self.s.claude_path)
        before_stt = (self.s.stt_model, self.s.stt_device)
        before_hands = (self.s.hands_model, self.s.hands_simple_model, self.s.allowed_folders, self.s.confirm_timeout)
        dlg = SettingsDialog(self.s)
        self.devices.changed.connect(dlg.on_devices_changed)
        dlg.sign_in.connect(self.sign_in)
        dlg.check_auth.connect(self._check_auth)
        ok = dlg.exec()
        self.devices.changed.disconnect(dlg.on_devices_changed)
        if not ok:
            return
        self.s.save()
        self._register_hotkeys()
        try:
            self.hooks.set_combo(self.s.ptt_combo)
        except ValueError as e:
            self._error(f"Talk keys '{self.s.ptt_combo}' aren't valid: {e}")
        self.tray.setToolTip(f"Claude Buddy - hold {self.s.ptt_combo} to talk")
        if (self.s.stt_model, self.s.stt_device) != before_stt:
            self.stt = Transcriber(self.s.stt_model, self.s.stt_device)
            self.stt.load_async(on_done=lambda ok: self.br.stt_ready.emit(ok))
        if self.s.claude_path != before[3]:
            self.claude_path = find_claude(self.s.claude_path)
        if (self.s.model, self.s.allow_web, self.s.extra_instructions) != before[:3]:
            self._new_session()
        self.hooks.shaker.enabled = self.s.shake_to_stop
        self.hooks.shaker.set_sensitivity(self.s.shake_sensitivity)
        if (self.s.hands_model, self.s.hands_simple_model, self.s.allowed_folders,
                self.s.confirm_timeout) != before_hands and not self.hands.active:
            self.hands.reconfigure()
        self.buddy.set_state(self.buddy.state if self.buddy.state != "hidden" else
                             ("idle" if self.s.buddy_always else "hidden"))

    def quit(self):
        self.s.save()
        self.speech.stop()
        self.hotkeys.unregister_all()
        self.hooks.close()
        if self.session:
            self.session.close()
        self.hands.close()
        refine.close()
        self.overlay.clear()
        self.canvas.close_canvas()
        self.tray.hide()
        QTimer.singleShot(400, self.qapp.quit)


def main():
    mock = "--mock" in sys.argv or os.environ.get("CLAUDEBUDDY_MOCK") == "1"
    if not IS_WIN and os.environ.get("DISPLAY") and "QT_QPA_PLATFORM" not in os.environ:
        # X11 (XWayland on Wayland desktops) lets overlays sit on top, click-through, anywhere on screen
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qapp = QApplication(sys.argv)
    qapp.setApplicationName("Claude Buddy")
    qapp.setQuitOnLastWindowClosed(False)
    setup_logging()
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(400):
        cmd = "talk" if "--talk" in sys.argv else ("quit" if "--quit" in sys.argv else "show")
        sock.write(cmd.encode())
        sock.waitForBytesWritten(400)
        sock.close()
        return 0
    if "--quit" in sys.argv:
        return 0
    _close_v1()
    app = App(qapp, mock=mock)
    qapp._buddy = app
    log.info("Claude Buddy %s started (mock=%s, claude=%s)", __version__, mock, app.claude_path)
    return qapp.exec()


if __name__ == "__main__":
    sys.exit(main())


_ = clean_speech  # re-exported for tests
