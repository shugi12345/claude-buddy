"""Hands: runs a "do it for me" task in its own Claude Code session that can see and act on the PC
(buddy-pc MCP server) and use Claude Code's shell/file/web tools.

- Fresh, short-lived session per task (small context = fewer tokens); one is pre-started so tasks begin fast.
- Claude Code asks *us* before any tool that needs permission (--permission-prompts host); safety.py decides
  allow / ask the user / never.
- The buddy-pc server calls back over a local pipe: gate (paused?), target (where it's about to click),
  confirm (risky click), ask (question for the user).
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import secrets
import sys
import threading
import time
from multiprocessing.connection import Listener

from PySide6.QtCore import QObject, QTimer, Signal

from . import safety
from .claude_client import ClaudeSession, _workdir
from .prompts import HANDS_PROMPT

log = logging.getLogger(__name__)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MCP_TOOLS = ["look", "find", "read_text", "screenshot", "act", "open", "ask_user"]
BUILTIN_TOOLS = "Bash,Read,Write,Edit,Glob,Grep,WebFetch,WebSearch"
ALWAYS_ALLOWED = [f"mcp__buddy__{t}" for t in MCP_TOOLS] + ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]


def workspace() -> str:
    p = os.path.join(os.path.expanduser("~"), "Buddy")
    os.makedirs(p, exist_ok=True)
    return p


def python_exe() -> str:
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.isfile(cand):
            exe = cand
    venv = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
    return venv if os.path.isfile(venv) else exe


class _Bridge(QObject):
    """Signals emitted from the pipe thread, delivered on the GUI thread."""
    target = Signal(float, float, str, str)
    confirm = Signal(str, object)          # text, holder dict {"event","answer"}
    question = Signal(str, object)


class Hands(QObject):
    status = Signal(str)                   # pill text
    state_changed = Signal(str)            # idle | run | paused | confirm | done
    target = Signal(float, float, str, str)
    say = Signal(str)                      # narration text chunks
    turn_finished = Signal()               # the agent finished speaking a turn
    confirm_needed = Signal(str)           # ask the user yes/no (text describes the action)
    question = Signal(str)                 # agent asks the user something
    finished = Signal(str)                 # task over (summary text)
    failed = Signal(str, str)
    usage = Signal(dict)
    rate_limit = Signal(dict)
    stalled = Signal(float)                # see ClaudeSession
    retrying = Signal(int, str)

    def __init__(self, settings, claude_path: str, mock: bool = False):
        super().__init__()
        self.s = settings
        self.claude_path = claude_path
        self.mock = mock
        self.state = "idle"
        self.session: ClaudeSession | None = None
        self.spare: ClaudeSession | None = None
        self.task = ""
        self.tool_count = 0
        self.task_tokens = 0
        self.t0 = 0.0
        self._text = []
        self._run = 0                      # which task we're on: a late timer of an old one must not end a new one
        self._tells: list[str] = []        # said by the user while the agent was being interrupted
        self.simple_spare: ClaudeSession | None = None
        self._pending_confirm = None       # callable(bool)
        self._pending_question = None      # holder dict
        self.allowed_dirs = [d.strip() for d in (settings.allowed_folders or "").splitlines() if d.strip()]
        # pipe for the buddy-pc server
        self._key = secrets.token_bytes(16)
        if sys.platform == "win32":
            self._addr = rf"\\.\pipe\ClaudeBuddyHands-{os.getpid()}-{secrets.token_hex(4)}"
        else:
            run = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
            self._addr = os.path.join(run, f"claude-buddy-hands-{os.getpid()}-{secrets.token_hex(4)}.sock")
        self.on_activity = None            # called whenever buddy-pc is about to act (Linux X11 needs it)
        self._listener = Listener(self._addr, authkey=self._key)
        self._br = _Bridge()
        self._br.target.connect(self.target.emit)
        self._br.confirm.connect(self._ipc_confirm)
        self._br.question.connect(self._ipc_question)
        threading.Thread(target=self._accept_loop, daemon=True, name="hands-pipe").start()
        self._mcp_file = self._write_mcp_config()

    # ------------------------------------------------------------------ config
    def _write_mcp_config(self) -> str:
        path = os.path.join(_workdir(), "hands_mcp.json")
        env = {"PYTHONPATH": ROOT, "BUDDY_IPC": self._addr, "BUDDY_IPC_KEY": self._key.hex(),
               "BUDDY_PIDS": str(os.getpid()), "BUDDY_CONFIRM_TIMEOUT": str(self.s.confirm_timeout + 5),
               "PYTHONIOENCODING": "utf-8"}
        cfg = {"mcpServers": {"buddy": {"command": python_exe(), "args": ["-m", "claudebuddy.pcserver"],
                                        "cwd": ROOT, "env": env}}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        return path

    def _new_session(self, model: str, simple: bool = False) -> ClaudeSession:
        args = ["--permission-prompt-tool", "stdio", "--allowedTools", ",".join(ALWAYS_ALLOWED),
                "--setting-sources", "", "--disable-slash-commands"]
        for d in self.allowed_dirs:
            if os.path.isdir(d):
                args += ["--add-dir", d]
        prompt = HANDS_PROMPT.replace("{WORKSPACE}", workspace()).replace(
            "{FOLDERS}", ", ".join(self.allowed_dirs) or "(none besides the workspace)")
        s = ClaudeSession(self.claude_path, model, prompt, False, mock=self.mock,
                          tools="" if simple else BUILTIN_TOOLS,
                          cwd=workspace(), mcp_config=self._mcp_file, extra_args=args, name="hands")
        s.safe_mode = False
        s.delta.connect(self._on_delta)
        s.finished.connect(self._on_finished)
        s.failed.connect(self._on_failed)
        s.tool_use.connect(self._on_tool_use)
        s.permission.connect(self._on_permission)
        s.usage.connect(self._on_usage)
        s.rate_limit.connect(self.rate_limit.emit)
        s.stalled.connect(self.stalled.emit)
        s.retrying.connect(self.retrying.emit)
        return s

    def reconfigure(self):
        """Settings changed: rebuild the tool server config and drop the pre-started session."""
        self.allowed_dirs = [d.strip() for d in (self.s.allowed_folders or "").splitlines() if d.strip()]
        self._mcp_file = self._write_mcp_config()
        self._drop_simple_spare()
        if self.spare:
            self.spare.close()
            self.spare = None
        QTimer.singleShot(0, self.prewarm)

    def prewarm(self):
        """Start a spare session in the background so the next task starts ~1-2 s faster."""
        if self.mock or not self.claude_path or not self.s.do_mode:
            return
        if self.spare is not None and self.spare.proc and self.spare.proc.poll() is None:
            return
        try:
            self.spare = self._new_session(self.s.hands_model)
            self.spare.start()
        except Exception as e:  # noqa: BLE001
            log.warning("prewarm failed: %s", e)
            self.spare = None

    def prepare(self, simple: bool = False):
        """A task is about to start (the brain is still talking): have its session ready."""
        if not simple:
            self.prewarm()
        elif self.simple_spare is None and self.claude_path and self.s.do_mode and not self.mock and not self.active:
            try:
                self.simple_spare = s = self._new_session(self.s.hands_simple_model, True)
                s.start()
                QTimer.singleShot(60000, lambda: self.simple_spare is s and self._drop_simple_spare())
            except Exception as e:  # noqa: BLE001
                log.warning("prepare failed: %s", e)
                self.simple_spare = None

    def _drop_simple_spare(self):
        s, self.simple_spare = self.simple_spare, None
        if s:
            s.close()

    def _take_session(self, model: str, simple: bool) -> ClaudeSession:
        spare = self.simple_spare if simple else self.spare
        if spare is None or spare.model != model or not spare.proc or spare.proc.poll() is not None:
            return self._new_session(model, simple)     # (an unsuitable spare stays for the next task)
        if simple:
            self.simple_spare = None
        else:
            self.spare = None
        return spare

    # ------------------------------------------------------------------ task lifecycle
    @property
    def active(self) -> bool:
        return self.state in ("run", "paused", "confirm")

    def start_task(self, task: str, simple: bool = False, lang: str = "en"):
        if self.active:
            self.tell(task)
            return
        model = self.s.hands_simple_model if simple else self.s.hands_model
        if self.session:                   # the last task is still winding down
            self.session.close()
        self.session = self._take_session(model, simple)
        self._run += 1
        self._tells = []
        self.task = task
        self.tool_count = 0
        self.task_tokens = 0
        self.simple = simple
        self.t0 = time.time()
        self._text = []
        self._set_state("run")
        self.status.emit("On it…")
        safety.log_action("task", {"task": task, "model": model})
        log.info("hands task (%s): %s", model, task)
        lang_note = "Speak Hebrew." if lang == "he" else "Speak English."
        self.session.ask(f"{task}\n\n[{lang_note} Workspace: {workspace()}]")

    def tell(self, text: str):
        """New instruction from the user mid-task."""
        if not self.session:
            return
        self._set_state("run")
        msg = f"The user says: {text}"
        if self.session.busy:
            self._tells.append(msg)        # goes out as soon as the agent has stopped (_on_finished)
            self.session.interrupt()
        else:
            self.session.send_text(msg)

    def pause(self, why: str = "user"):
        if self.state == "run":
            self._set_state("paused")
            self.status.emit("Paused - you have control. Say \"continue\" or press Continue.")

    def resume(self):
        if self.state != "paused" or not self.session:
            return
        self._set_state("run")
        self.status.emit("Continuing…")
        if not self.session.busy:
            self.session.send_text("The user says continue. They may have changed things - look again "
                                   "before acting.")

    def stop(self, why: str = "user"):
        if not self.active:
            return
        log.info("hands stop (%s)", why)
        self._set_state("stop")
        self._answer_pending(False)
        self._tells = []
        run, busy = self._run, bool(self.session and self.session.busy)
        # normally over within milliseconds: _on_finished ends it once the agent has stopped
        QTimer.singleShot(2000 if busy else 0, lambda: self._end("", run))
        if busy:
            self.session.interrupt()

    def _end(self, summary: str = "", run: int | None = None):
        if run is not None and run != self._run:
            return                          # that task is long over
        self._run += 1
        s, self.session = self.session, None
        if s:
            s.close()
        prev = self.state
        self._set_state("idle")
        if prev != "idle":
            self.finished.emit(summary)
        QTimer.singleShot(200, self.prewarm)

    def _set_state(self, st: str):
        self.state = st
        self.state_changed.emit(st)

    # ------------------------------------------------------------------ session events
    def _on_delta(self, chunk: str):
        self._text.append(chunk)
        self.say.emit(chunk)

    def _on_tool_use(self, name: str, inp: dict):
        self.tool_count += 1
        short = name.replace("mcp__buddy__", "")
        label = {"look": "Looking…", "find": "Searching the window…", "read_text": "Reading…",
                 "screenshot": "Taking a quick look…", "open": f"Opening {inp.get('target', '')[:40]}…",
                 "ask_user": "Asking you…", "Bash": "Running a command…", "Read": "Reading a file…",
                 "Write": "Writing a file…", "Edit": "Editing a file…", "Glob": "Finding files…",
                 "Grep": "Searching files…", "WebSearch": "Searching the web…", "WebFetch": "Reading a web page…"}
        if short == "act":
            steps = inp.get("steps") or []
            first = steps[0] if steps and isinstance(steps[0], dict) else {}
            verb = next(iter(first), "act")
            label[short] = {"click": "Clicking…", "type": "Typing…", "key": "Pressing keys…",
                            "open": "Opening…", "scroll": "Scrolling…"}.get(verb, "Working…")
            if len(steps) > 1:
                label[short] = label[short][:-1] + f" (+{len(steps) - 1} more)"
        self.status.emit(label.get(short, f"{short}…"))
        if self.tool_count == self.s.task_turn_limit and self.state == "run":
            self.pause("limit")
            self.status.emit(f"{self.tool_count} steps so far - say \"continue\" to keep going.")
            self.say.emit(" This is taking a while. Say continue if you want me to keep going.")

    def _on_usage(self, u: dict):
        tot = int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)) + \
            int(u.get("cache_read_input_tokens", 0))
        self.task_tokens += tot
        self.usage.emit(u)

    def _on_finished(self, full: str, info: dict):
        self.turn_finished.emit()
        if self._tells and self.active and self.session:
            msg, self._tells = "\n".join(self._tells), []
            self.session.send_text(msg)
            return
        if self.state == "paused":
            return                          # waiting for "continue"
        if self.state in ("run", "confirm"):
            took = time.time() - self.t0
            log.info("hands task done in %.1fs, %d tool calls, %d input tokens", took, self.tool_count,
                     self.task_tokens)
            safety.log_action("done", {"secs": round(took, 1), "tools": self.tool_count,
                                       "tokens": self.task_tokens})
            self._set_state("done")
            self.status.emit("Done")
            run = self._run
            QTimer.singleShot(1800, lambda: self._end(full.strip(), run))
            QTimer.singleShot(200, self.prewarm)
        elif self.state == "stop":
            self._end("")

    def _on_failed(self, kind: str, msg: str):
        log.warning("hands failed: %s %s", kind, msg)
        if self.state == "stop":            # the user already stopped it: nothing to report
            self._end("")
            return
        self.failed.emit(kind, msg)
        self._end("")

    # ------------------------------------------------------------------ permissions (Bash/Write/Edit…)
    def _on_permission(self, rid: str, tool: str, inp: dict):
        s = self.session
        if s is None:
            return
        ws = workspace()
        if tool == "Bash":
            lvl, why = safety.shell_risk(str(inp.get("command", "")), ws, self.allowed_dirs)
        elif tool in ("Write", "Edit", "NotebookEdit"):
            lvl, why = safety.file_risk(tool, str(inp.get("file_path", "")), ws, self.allowed_dirs)
        elif tool in ALWAYS_ALLOWED:
            lvl, why = "ok", ""
        else:
            lvl, why = "ask", f"use {tool}"
        safety.log_action("permission", {"tool": tool, "input": inp, "level": lvl})
        if lvl == "ok":
            s.respond_permission(rid, True, inp)
        elif lvl == "never":
            s.respond_permission(rid, False, message=f"Not allowed: {why}. Tell the user to do it themselves.")
        else:
            self.request_confirm(why, lambda yes: s.respond_permission(
                rid, yes, inp, "The user said no. Don't try another way; tell them it's not done."))

    # ------------------------------------------------------------------ confirmation / questions
    def request_confirm(self, text: str, cb):
        if self._pending_confirm:
            self._pending_confirm(False)
        self._pending_confirm = cb
        self._prev_state = self.state
        self._set_state("confirm")
        self.confirm_needed.emit(text)
        QTimer.singleShot(self.s.confirm_timeout * 1000, lambda c=cb: self._confirm_timeout(c))

    def _confirm_timeout(self, cb):
        if self._pending_confirm is cb:
            log.info("confirmation timed out -> no")
            self.answer_confirm(False)

    def answer_confirm(self, yes: bool):
        cb, self._pending_confirm = self._pending_confirm, None
        if cb:
            if self.state == "confirm":
                self._set_state("run")
            cb(yes)

    def _answer_pending(self, yes: bool):
        if self._pending_confirm:
            self.answer_confirm(yes)
        if self._pending_question:
            self.answer_question("")

    def _ipc_confirm(self, text: str, holder: dict):
        def cb(yes, h=holder):
            h["answer"] = "yes" if yes else "no"
            h["event"].set()
        self.request_confirm(text, cb)

    def _ipc_question(self, q: str, holder: dict):
        self._pending_question = holder
        self.question.emit(q)

    def answer_question(self, text: str):
        h, self._pending_question = self._pending_question, None
        if h:
            h["answer"] = text
            h["event"].set()

    @property
    def waiting_for_user(self) -> str:
        return "confirm" if self._pending_confirm else ("question" if self._pending_question else "")

    # ------------------------------------------------------------------ pipe from buddy-pc
    def _accept_loop(self):
        while True:
            try:
                conn = self._listener.accept()
            except Exception as e:  # noqa: BLE001
                log.warning("pipe accept failed: %s", e)
                time.sleep(0.5)
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            while True:
                msg = conn.recv()
                op = msg.get("op")
                if self.on_activity is not None and op in ("gate", "target"):
                    try:
                        self.on_activity()
                    except Exception:  # noqa: BLE001
                        pass
                if op == "gate":
                    st = self.state
                    conn.send({"state": "paused" if st == "paused" else ("stop" if st in ("stop", "idle")
                                                                         else "run")})
                elif op == "target":
                    self._br.target.emit(float(msg.get("x", 0)), float(msg.get("y", 0)),
                                         str(msg.get("label", "")), str(msg.get("action", "")))
                    conn.send({"ok": True})
                elif op == "confirm":
                    holder = {"event": threading.Event(), "answer": "no"}
                    self._br.confirm.emit(str(msg.get("text", "")), holder)
                    holder["event"].wait(self.s.confirm_timeout + 2)
                    conn.send({"answer": holder["answer"]})
                elif op == "ask":
                    holder = {"event": threading.Event(), "answer": ""}
                    self._br.question.emit(str(msg.get("question", "")), holder)
                    holder["event"].wait(60)
                    conn.send({"answer": holder["answer"]})
                else:
                    conn.send({"error": "unknown op"})
        except (EOFError, OSError):
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("pipe serve error: %s", e)

    def close(self):
        for s in (self.session, self.spare, self.simple_spare):
            if s:
                s.close()
        try:
            self._listener.close()
        except Exception:  # noqa: BLE001
            pass
