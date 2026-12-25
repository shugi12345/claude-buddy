"""Settings stored as JSON in %APPDATA%\\ClaudeBuddy\\settings.json."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, fields

log = logging.getLogger(__name__)

if os.name == "nt":
    APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "ClaudeBuddy")
else:
    APP_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "ClaudeBuddy")
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
LOG_PATH = os.path.join(APP_DIR, "claudebuddy.log")
WORK_DIR = os.path.join(APP_DIR, "workdir")  # neutral cwd for claude (no project CLAUDE.md)

MODELS = ["sonnet", "opus", "haiku"]


@dataclass
class Settings:
    hotkey_ask: str = "Ctrl+Alt+Q"            # screenshot of the monitor under the mouse + ask
    hotkey_region: str = "Ctrl+Alt+R"         # drag a rectangle, then ask about it
    hotkey_voice: str = "Ctrl+Alt+V"          # screenshot + open panel + Windows voice typing
    hotkey_clear: str = "Ctrl+Alt+C"          # clear drawings on screen
    model: str = "sonnet"
    attach_screen_on_followups: bool = True   # fresh screenshot with every message
    draw_annotations: bool = True
    animate_pointer: bool = True
    annotation_seconds: int = 45              # 0 = keep until cleared
    snap_to_ui: bool = True                   # snap pointers to real UI elements (UI Automation)
    speak_answers: bool = True                # talk out loud (v2 is voice-first)
    ptt_combo: str = "Ctrl+Win" if os.name == "nt" else "Ctrl+Super"   # hold to talk
    voice_en: str = "en-US-AvaNeural"
    voice_he: str = "he-IL-HilaNeural"
    speech_rate: int = 5                      # percent faster/slower than normal
    captions: bool = True
    buddy_always: bool = False                # show the buddy next to the mouse all the time (default: only when needed)
    mic_name: str = ""                        # blank = automatic (skips virtual mics)
    stt_model: str = "large-v3-turbo"
    stt_device: str = "auto"                  # auto | cuda | cpu
    refine_pointing: bool = True              # zoom-in second look when snapping fails
    privacy_guard: bool = True
    privacy_patterns: str = ("password|passwd|1password|bitwarden|keepass|lastpass|bank|login|log in|sign in|"
                             "signin|\\.env|סיסמה|בנק|התחברות")
    idle_reset_minutes: int = 10
    # v3: stopping / doing
    shake_to_stop: bool = True
    shake_sensitivity: int = 3            # 1 (big shake needed) .. 5 (easy)
    do_mode: bool = True                  # Buddy may control the PC when asked
    hands_model: str = "sonnet"
    hands_simple_model: str = "haiku"
    task_turn_limit: int = 30
    task_token_budget: int = 60000        # input tokens per task before Buddy asks to continue
    allowed_folders: str = ""             # extra folders (one per line) Buddy may work in
    confirm_timeout: int = 30
    allow_web: bool = False                   # let Claude use WebSearch/WebFetch
    claude_path: str = ""                     # blank = auto-detect
    max_image_edge: int = 1568
    panel_width: int = 440
    panel_height: int = 560
    panel_opacity: float = 0.97
    extra_instructions: str = ""
    first_run_done: bool = False
    settings_rev: int = 3                     # bumped when a default changes for everyone

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and "settings_rev" not in data:
                s.settings_rev = 1             # saved by an older version
            names = {f.name: f.type for f in fields(cls)}
            for k, v in data.items():
                if k in names and type(v) is type(getattr(s, k)):
                    setattr(s, k, v)
                elif k in names and isinstance(getattr(s, k), float) and isinstance(v, int):
                    setattr(s, k, float(v))
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("settings file unreadable; using defaults")
        if s.settings_rev < 2:
            s.buddy_always = False             # rev 2: the cursor shows only when it's needed
            s.settings_rev = 2
        if s.settings_rev < 3:
            if s.voice_en == "en-US-AvaMultilingualNeural":
                s.voice_en = "en-US-AvaNeural"     # rev 3: same speaker, starts talking 2-3x sooner
            s.settings_rev = 3
        if s.model not in MODELS and not s.model.startswith("claude-"):
            s.model = "sonnet"
        s.max_image_edge = max(512, min(2576, s.max_image_edge))
        s.panel_opacity = max(0.6, min(1.0, s.panel_opacity))
        return s

    def save(self) -> None:
        os.makedirs(APP_DIR, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)
        os.replace(tmp, SETTINGS_PATH)
