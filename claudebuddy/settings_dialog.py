"""Settings window (v2)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                               QSpinBox, QVBoxLayout)

from . import winutil
from .config import MODELS, Settings
from .hotkeys import parse_hotkey
from .hooks import parse_combo

STT_MODELS = [("large-v3-turbo", "Best balance, English + Hebrew (recommended)"),
              ("ivrit-ai/whisper-large-v3-turbo-ct2", "Best Hebrew (English a bit weaker)"),
              ("small", "Fast and small, weaker Hebrew")]


class SettingsDialog(QDialog):
    sign_in = Signal()
    check_auth = Signal()

    def __init__(self, s: Settings, parent=None):
        super().__init__(parent, Qt.WindowStaysOnTopHint)
        self.s = s
        self.setWindowTitle("Claude Buddy - Settings")
        self.setMinimumWidth(980)
        top = QVBoxLayout(self)
        cols = QHBoxLayout()
        top.addLayout(cols)
        lay = QVBoxLayout()
        right = QVBoxLayout()
        cols.addLayout(lay, 1)
        cols.addLayout(right, 1)

        # ---------------- talking
        g1 = QGroupBox("Talking")
        f1 = QFormLayout(g1)
        self.ptt = QLineEdit(s.ptt_combo)
        self.ptt.setToolTip("Hold these keys while you speak, e.g. Ctrl+Win, RightAlt, F8, Ctrl+Shift")
        f1.addRow("Hold to talk:", self.ptt)
        self.mic = QComboBox()
        self.reload_mics(s.mic_name)
        f1.addRow("Microphone:", self.mic)
        self.stt_model = QComboBox()
        for name, desc in STT_MODELS:
            self.stt_model.addItem(f"{name}  -  {desc}", name)
        i = self.stt_model.findData(s.stt_model)
        if i < 0:
            self.stt_model.addItem(s.stt_model, s.stt_model)
            i = self.stt_model.count() - 1
        self.stt_model.setCurrentIndex(i)
        f1.addRow("Speech recognition:", self.stt_model)
        self.stt_dev = QComboBox()
        for d in ("auto", "cuda", "cpu"):
            self.stt_dev.addItem({"auto": "Automatic (graphics card if possible)", "cuda": "Graphics card (NVIDIA)",
                                  "cpu": "Processor"}[d], d)
        self.stt_dev.setCurrentIndex(max(0, self.stt_dev.findData(s.stt_device)))
        f1.addRow("Run it on:", self.stt_dev)
        self.chat_hk = QLineEdit(s.hotkey_ask)
        self.chat_hk.setPlaceholderText("e.g. Ctrl+Alt+Q (empty = off)")
        f1.addRow("Open text chat:", self.chat_hk)
        lay.addWidget(g1)

        # ---------------- voice out
        g2 = QGroupBox("Buddy's voice")
        f2 = QFormLayout(g2)
        from .speech import VOICES
        self.speak = QCheckBox("Answer out loud")
        self.speak.setChecked(s.speak_answers)
        f2.addRow("", self.speak)
        self.v_en = QComboBox()
        self.v_en.setEditable(True)
        self.v_en.addItems(VOICES["en"])
        self.v_en.setCurrentText(s.voice_en)
        self.v_he = QComboBox()
        self.v_he.setEditable(True)
        self.v_he.addItems(VOICES["he"])
        self.v_he.setCurrentText(s.voice_he)
        f2.addRow("English voice:", self.v_en)
        f2.addRow("Hebrew voice:", self.v_he)
        self.rate = QSpinBox()
        self.rate.setRange(-50, 80)
        self.rate.setSuffix(" % speed")
        self.rate.setValue(s.speech_rate)
        f2.addRow("Speed:", self.rate)
        self.captions = QCheckBox("Show captions of what Buddy says")
        self.captions.setChecked(s.captions)
        f2.addRow("", self.captions)
        lay.addWidget(g2)

        # ---------------- screen
        g3 = QGroupBox("Screen")
        f3 = QFormLayout(g3)
        self.always = QCheckBox("Keep Buddy visible next to the mouse all the time (off = only when needed)")
        self.always.setChecked(s.buddy_always)
        self.snap = QCheckBox("Snap pointers onto the real buttons (more precise)")
        self.snap.setChecked(s.snap_to_ui)
        self.refine = QCheckBox("Take a second, zoomed-in look when a button can't be found")
        self.refine.setChecked(s.refine_pointing)
        self.secs = QSpinBox()
        self.secs.setRange(0, 3600)
        self.secs.setSuffix(" s (0 = until cleared)")
        self.secs.setValue(s.annotation_seconds)
        self.privacy = QCheckBox("Don't capture the screen in password / bank / login windows")
        self.privacy.setChecked(s.privacy_guard)
        self.patterns = QLineEdit(s.privacy_patterns)
        self.patterns.setToolTip("Window titles matching this (regular expression) are never captured")
        for w in (self.always, self.snap, self.refine):
            f3.addRow("", w)
        f3.addRow("Pointers stay for:", self.secs)
        f3.addRow("", self.privacy)
        f3.addRow("Private windows:", self.patterns)
        right.addWidget(g3)

        # ---------------- claude
        g4 = QGroupBox("Claude")
        f4 = QFormLayout(g4)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(MODELS)
        self.model.setCurrentText(s.model)
        self.model.setToolTip("sonnet = fast and smart (recommended), opus = smartest but slower, haiku = fastest")
        f4.addRow("Model:", self.model)
        self.web = QCheckBox("Let Claude search the web when needed")
        self.web.setChecked(s.allow_web)
        f4.addRow("", self.web)
        self.extra = QPlainTextEdit(s.extra_instructions)
        self.extra.setPlaceholderText("Optional, e.g. 'I'm a beginner, explain simply'")
        self.extra.setFixedHeight(50)
        f4.addRow("Extra instructions:", self.extra)
        self.path = QLineEdit(s.claude_path)
        self.path.setPlaceholderText("Auto-detect")
        f4.addRow("claude.exe:", self.path)
        acct = QHBoxLayout()
        self.acct_label = QLabel("")
        b_check = QPushButton("Check sign-in")
        b_check.clicked.connect(self.check_auth.emit)
        b_login = QPushButton("Sign in with my Claude membership")
        b_login.clicked.connect(self.sign_in.emit)
        acct.addWidget(self.acct_label, 1)
        acct.addWidget(b_check)
        acct.addWidget(b_login)
        f4.addRow(acct)
        right.addWidget(g4)

        # ---------------- hands
        g5 = QGroupBox("Doing things for you")
        f5 = QFormLayout(g5)
        self.do_mode = QCheckBox("Let Buddy click, type and run commands when I ask it to do something")
        self.do_mode.setChecked(s.do_mode)
        f5.addRow("", self.do_mode)
        shake = QHBoxLayout()
        self.shake = QCheckBox("Shake the mouse to stop Buddy and clear the screen")
        self.shake.setChecked(s.shake_to_stop)
        self.shake_sens = QSpinBox()
        self.shake_sens.setRange(1, 5)
        self.shake_sens.setPrefix("sensitivity ")
        self.shake_sens.setValue(s.shake_sensitivity)
        shake.addWidget(self.shake, 1)
        shake.addWidget(self.shake_sens)
        f5.addRow(shake)
        self.h_model = QComboBox()
        self.h_model.setEditable(True)
        self.h_model.addItems(MODELS)
        self.h_model.setCurrentText(s.hands_model)
        self.h_simple = QComboBox()
        self.h_simple.setEditable(True)
        self.h_simple.addItems(MODELS)
        self.h_simple.setCurrentText(s.hands_simple_model)
        self.h_simple.setToolTip("Used for short click/type jobs - haiku uses the least of your limit")
        f5.addRow("Model for tasks:", self.h_model)
        f5.addRow("Model for quick tasks:", self.h_simple)
        self.turns = QSpinBox()
        self.turns.setRange(5, 200)
        self.turns.setSuffix(" steps, then ask me")
        self.turns.setValue(s.task_turn_limit)
        f5.addRow("Check in after:", self.turns)
        self.confirm_t = QSpinBox()
        self.confirm_t.setRange(10, 120)
        self.confirm_t.setSuffix(" s (no answer = no)")
        self.confirm_t.setValue(s.confirm_timeout)
        f5.addRow("Wait for yes/no:", self.confirm_t)
        self.folders = QPlainTextEdit(s.allowed_folders)
        self.folders.setPlaceholderText("One folder per line, e.g. D:\\Coding  (Buddy may change files there "
                                        "without asking; its own Buddy folder is always allowed)")
        self.folders.setFixedHeight(56)
        f5.addRow("Folders Buddy may edit:", self.folders)
        b_log = QPushButton("Open the action log")
        b_log.clicked.connect(lambda: __import__("os").startfile(__import__("os").path.dirname(
            __import__("claudebuddy.safety", fromlist=["LOG"]).LOG)))
        f5.addRow("", b_log)
        right.addWidget(g5)
        right.addStretch(1)
        lay.addStretch(1)

        self.autostart = QCheckBox("Start Claude Buddy when I log in")
        try:
            self.autostart.setChecked(winutil.get_autostart())
        except Exception:  # noqa: BLE001
            self.autostart.setEnabled(False)
        top.addWidget(self.autostart)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        top.addWidget(bb)

    def on_devices_changed(self, kind: str, _name: str = ""):
        if kind == "mic":
            self.reload_mics(self.mic.currentData() or "")

    def reload_mics(self, keep: str = ""):
        """Fill the microphone list; called again when a mic is plugged in or removed."""
        self.mic.blockSignals(True)
        self.mic.clear()
        self.mic.addItem("Automatic (skips virtual mics)", "")
        try:
            from . import audio_devices
            from .audio_in import list_mics
            audio_devices.refresh()
            for m in list_mics():
                self.mic.addItem(m, m)
        except Exception:  # noqa: BLE001
            pass
        i = self.mic.findData(keep)
        if keep and i < 0:
            self.mic.addItem(f"{keep} (not connected)", keep)
            i = self.mic.count() - 1
        self.mic.setCurrentIndex(max(0, i))
        self.mic.blockSignals(False)

    def set_account(self, text: str):
        self.acct_label.setText(text)

    def _save(self):
        try:
            parse_combo(self.ptt.text())
        except ValueError as e:
            QMessageBox.warning(self, "Talk keys", f"'{self.ptt.text()}' isn't valid: {e}")
            return
        hk = self.chat_hk.text().strip()
        if hk:
            try:
                parse_hotkey(hk)
            except ValueError as e:
                QMessageBox.warning(self, "Chat shortcut", f"'{hk}' isn't valid: {e}")
                return
        s = self.s
        s.ptt_combo = self.ptt.text().strip()
        s.mic_name = self.mic.currentData() or ""
        s.stt_model = self.stt_model.currentData() or "large-v3-turbo"
        s.stt_device = self.stt_dev.currentData() or "auto"
        s.hotkey_ask = hk
        s.speak_answers = self.speak.isChecked()
        s.voice_en = self.v_en.currentText().strip() or s.voice_en
        s.voice_he = self.v_he.currentText().strip() or s.voice_he
        s.speech_rate = self.rate.value()
        s.captions = self.captions.isChecked()
        s.buddy_always = self.always.isChecked()
        s.snap_to_ui = self.snap.isChecked()
        s.refine_pointing = self.refine.isChecked()
        s.annotation_seconds = self.secs.value()
        s.privacy_guard = self.privacy.isChecked()
        s.privacy_patterns = self.patterns.text().strip() or s.privacy_patterns
        s.model = self.model.currentText().strip() or "sonnet"
        s.allow_web = self.web.isChecked()
        s.extra_instructions = self.extra.toPlainText().strip()
        s.claude_path = self.path.text().strip().strip('"')
        s.do_mode = self.do_mode.isChecked()
        s.shake_to_stop = self.shake.isChecked()
        s.shake_sensitivity = self.shake_sens.value()
        s.hands_model = self.h_model.currentText().strip() or "sonnet"
        s.hands_simple_model = self.h_simple.currentText().strip() or "haiku"
        s.task_turn_limit = self.turns.value()
        s.confirm_timeout = self.confirm_t.value()
        s.allowed_folders = self.folders.toPlainText().strip()
        if self.autostart.isEnabled():
            try:
                winutil.set_autostart(self.autostart.isChecked(), winutil.autostart_command())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Start automatically", f"Couldn't change the startup setting: {e}")
        self.accept()
