"""Talks to the Claude Code CLI (`claude -p`) so answers use the user's Claude membership.

One long-lived process per conversation (stream-json in/out), so follow-ups keep context
and replies start fast. No API key is ever used: API-key env vars are stripped.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from . import winutil
from .config import WORK_DIR
from .net import health
from .protocol import _balanced

log = logging.getLogger(__name__)

STRIP_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_")
STRIP_ENV = {"CLAUDECODE", "CLAUDE_PID", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
             "CLAUDE_PREVIEW_CLASSIFIER_FLOOR", "ANTHROPIC_MODEL"}

# Waiting for the model, in seconds without a single event from it
STALLS = (5.0, 12.0, 25.0, 45.0)    # when to tell the app about it
ASK_AGAIN = 20.0                    # nothing at all came back: the CLI may sit on that dead request for minutes
GIVE_UP = 60.0
INTERRUPT_ACK = 1.5                 # the CLI answers an interrupt within ~10 ms (measured); after this it's stuck
UPLOAD_BPS = 32 * 1024              # slowest upload still worth waiting for (the CLI assumes the same)
# The CLI waits 3 minutes on a dead connection before it tries again. With this it reconnects by itself.
DEAD_AFTER_MS = {"hands": "30000"}
DEAD_AFTER_DEFAULT = "15000"

RESEND = ("[The connection dropped before you could answer. Answer my last message now, and don't mention the "
          "connection.]")
CONTINUE = ("[The connection dropped in the middle of your answer. The user already got this part:\n<<<\n{}\n>>>\n"
            "Continue exactly where it stops. Don't repeat any of it, don't apologise, don't mention the connection.]")
UNREACHABLE = "I can't reach Claude. Check your internet connection and ask again."
CUT_OFF = "The connection dropped while I was answering. Ask me to continue once you're back online."


def find_claude(override: str = "") -> str | None:
    cands = []
    if override:
        cands.append(override)
    w = shutil.which("claude")
    if w:
        cands.append(w)
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
    if sys.platform != "win32":
        cands += [os.path.join(home, ".local", "bin", "claude"), os.path.join(home, ".claude", "local", "claude"),
                  "/usr/local/bin/claude", "/usr/bin/claude"]
        for c in cands:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return None
    cands += [
        os.path.join(home, ".local", "bin", "claude.exe"),
        os.path.join(appdata, "npm", "claude.cmd"),
        os.path.join(home, ".claude", "local", "claude.exe"),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            # npm installs ship a native claude.exe behind the .cmd shim; calling it directly avoids
            # cmd.exe quoting quirks and orphaned processes when we stop it
            base = os.path.dirname(c)
            native = os.path.join(base, "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")
            if os.path.isfile(native):
                return native
            # shutil.which may return the extension-less npm shim; prefer the .cmd next to it
            if not os.path.splitext(c)[1] and os.path.isfile(c + ".cmd"):
                return c + ".cmd"
            if os.path.splitext(c)[1].lower() in (".exe", ".cmd", ".bat"):
                return c
    return None


def clean_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in STRIP_ENV and not k.startswith(STRIP_ENV_PREFIXES)}
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    return env


def auth_status(claude: str) -> dict:
    """{'loggedIn': bool, 'authMethod': str, ...} or {'error': str}."""
    try:
        p = subprocess.run([claude, "auth", "status", "--json"], capture_output=True, timeout=40,
                           creationflags=winutil.CREATE_NO_WINDOW, env=clean_env(), cwd=_workdir())
        out = p.stdout.decode("utf-8", "replace").strip()
        start = out.find("{")
        return json.loads(out[start:]) if start != -1 else {"error": out or p.stderr.decode("utf-8", "replace")}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def is_membership(status: dict) -> bool:
    m = str(status.get("authMethod", "")).lower()
    return bool(status.get("loggedIn")) and not any(k in m for k in ("key", "console", "token_env", "bedrock", "vertex"))


def _workdir() -> str:
    os.makedirs(WORK_DIR, exist_ok=True)
    return WORK_DIR


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop a CLI process and the tool servers it started. Blocks: call it from a worker thread."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                           creationflags=winutil.CREATE_NO_WINDOW)
        elif os.getpgid(proc.pid) == proc.pid:      # we start it in its own group (see _Proc)
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(2)
    except Exception:  # noqa: BLE001
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def cli_command(path: str) -> list[str]:
    return [sys.executable, path] if path.lower().endswith(".py") else [path]     # .py: the tests' fake CLI


def lean_args(path: str, model: str, mcp_config: str = "", safe_mode: bool = True) -> list[str]:
    """Only our own MCP servers: the user's claude.ai connectors would otherwise add ~70k tokens to
    every request after the first (measured), which burns the membership limit."""
    mcp = mcp_config or os.path.join(_workdir(), "no_mcp.json")
    if not mcp_config and not os.path.isfile(mcp):
        with open(mcp, "w", encoding="utf-8") as f:
            f.write('{"mcpServers": {}}')
    return cli_command(path) + ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                                "--include-partial-messages", "--no-session-persistence", "--model", model,
                                "--strict-mcp-config", "--mcp-config", mcp] + (["--safe-mode"] if safe_mode else [])


def can_reach_claude(timeout: float = 3.0) -> bool:
    """A bare TCP connection to the API (or to the user's proxy); sends nothing."""
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    try:
        u = urlsplit(proxy if "://" in proxy else "//" + proxy) if proxy else None
        addr = (u.hostname, u.port or 80) if u and u.hostname else ("api.anthropic.com", 443)
        socket.create_connection(addr, timeout).close()
        return True
    except (OSError, ValueError):
        return False


class _Proc:
    """One CLI process and its threads. Every parsed event goes to post(self, kind, data) on a reader thread;
    everything sent goes through a writer thread, so a big screenshot never blocks the caller."""

    def __init__(self, args: list[str], cwd: str, env: dict, post):
        kw = {"creationflags": winutil.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
        self.popen = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=cwd, env=env, bufsize=0, **kw)
        self.post = post
        self.last_rx = 0.0          # when the model last sent anything (monotonic)
        self.used = False           # has it been given a message?
        self.stderr: list[str] = []
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._stop_reason = None
        for fn in (self._read, self._read_err, self._write):
            threading.Thread(target=fn, daemon=True, name=f"claude{fn.__name__}").start()

    @property
    def alive(self) -> bool:
        return self.popen.poll() is None

    def send(self, obj: dict) -> None:
        self._q.put(obj)

    def close(self, grace: float = 1.5) -> None:
        """End of input = the CLI exits by itself (~30 ms when idle); force it if it doesn't."""
        self._q.put(None)

        def reap():
            try:
                self.popen.wait(grace)
            except subprocess.TimeoutExpired:
                kill_tree(self.popen)
        threading.Thread(target=reap, daemon=True).start()

    def kill(self) -> None:
        self.close(0)

    # ---------------- threads ----------------
    def _write(self) -> None:
        pipe = self.popen.stdin
        try:
            while (obj := self._q.get()) is not None:
                view = memoryview((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                while view:
                    view = view[pipe.write(view) or 0:]     # unbuffered: may take only a part
        except Exception as e:  # noqa: BLE001
            log.warning("write to claude failed: %s", e)
            kill_tree(self.popen)       # the reader sees the end of output and reports it
        try:
            pipe.close()
        except OSError:
            pass

    def _read_err(self) -> None:
        for line in iter(self.popen.stderr.readline, b""):
            s = line.decode("utf-8", "replace").rstrip()
            if s:
                self.stderr = (self.stderr + [s])[-20:]
                log.debug("claude stderr: %s", s)
        self.popen.stderr.close()

    def _read(self) -> None:
        for line in iter(self.popen.stdout.readline, b""):
            try:
                ev = json.loads(line.decode("utf-8", "replace"))
                if isinstance(ev, dict):
                    self._event(ev)
            except json.JSONDecodeError:
                continue
            except Exception:  # noqa: BLE001
                log.exception("unexpected event from claude: %r", line[:300])     # never stop reading
        self.popen.stdout.close()
        self.post(self, "exit", self.popen.wait())

    def _event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "stream_event":
            self.last_rx = time.monotonic()
            e = ev.get("event")
            if not isinstance(e, dict):
                return
            k, d = e.get("type"), e.get("delta")
            d = d if isinstance(d, dict) else {}
            if k == "content_block_delta" and d.get("type") == "text_delta":
                if d.get("text"):
                    self.post(self, "text", str(d["text"]))
            elif k == "message_start":
                self._stop_reason = None
                self.post(self, "message_start", None)
            elif k == "message_delta":
                self._stop_reason = d.get("stop_reason") or self._stop_reason
            elif k == "message_stop" and not self._stop_reason:
                self.post(self, "cut_short", None)      # the connection died in the middle of the message
        elif t in ("assistant", "user", "result"):
            self.last_rx = time.monotonic()
            self.post(self, t, ev)
        elif t in ("control_request", "rate_limit_event"):
            self.post(self, t, ev)
        elif t == "system" and ev.get("subtype") in ("init", "api_retry"):
            self.post(self, ev["subtype"], ev)


class ClaudeSession(QObject):
    """A single conversation. Everything the CLI says is queued to the thread this object lives in (the GUI),
    which is the only one that changes its state; so nothing of a turn can arrive after interrupt()."""

    delta = Signal(str)                 # streamed text chunk
    finished = Signal(str, dict)        # full text, result info ({"interrupted": True} after interrupt())
    failed = Signal(str, str)           # kind, message   (kind: auth|missing|limit|crash|offline|error)
    started = Signal(dict)              # init info

    tool_use = Signal(str, dict)        # tool name, input  (hands sessions)
    tool_result = Signal(str, str)      # tool_use id, short text
    permission = Signal(str, str, dict)  # request_id, tool name, input  -> answer with respond_permission()
    usage = Signal(dict)                # per-turn token usage
    rate_limit = Signal(dict)           # rate_limit_info from the CLI (utilization, resetsAt…)
    stalled = Signal(float)             # seconds without a sign of life from the model (sparse: see STALLS)
    retrying = Signal(int, str)         # attempt number in this turn, short reason to show

    _event = Signal(object, str, object)    # process, kind, data (reader thread -> our thread)

    def __init__(self, claude_path: str, model: str, system_prompt: str, allow_web: bool, mock: bool = False,
                 extra_args: list | None = None, tools: str | None = None, cwd: str | None = None,
                 mcp_config: str | None = None, name: str = "brain"):
        super().__init__()
        self.extra_args = list(extra_args or [])
        self.tools = tools
        self.cwd = cwd
        self.mcp_config = mcp_config
        self.name = name
        self.safe_mode = True       # skip user CLAUDE.md/skills/plugins (also blocks MCP, so hands turn it off)
        self.claude_path = claude_path
        self.model = model
        self.system_prompt = system_prompt
        self.allow_web = allow_web
        self.mock = mock
        self.busy = False
        self.init_info: dict = {}
        self.probe = can_reach_claude
        self.acts = bool(mcp_config or tools)       # its tools change things: never redo its work
        self.hold_commands = name == "brain"        # see _out()
        self._p: _Proc | None = None
        self._history: list[tuple[str, str]] = []   # to brief a new process if this one is lost
        self._ran_tool = False
        self._turn = 0
        self._cuts = 0
        self._cutting = False       # an interrupt is on its way: ignore everything until its result
        self._then = None           # what to do after that
        self._user_cut = False
        self._new_turn("", [])
        self._event.connect(self._handle, Qt.QueuedConnection)
        self._clock = QTimer(self)
        self._clock.setInterval(250)
        self._clock.timeout.connect(self._tick)

    def _new_turn(self, text: str, content: list) -> None:
        self._turn += 1
        self._text, self._content = text, content
        self._buf: list[str] = []       # everything given to the app this turn
        self._said = ""                 # ...of the current message
        self._held, self._mid_line = "", False
        self._deltas = False            # the current message is being streamed
        self._join = False              # the next message continues the previous one
        self._replay: str | None = None  # the CLI is repeating a message that starts with this
        self._again = ""
        self._first = True
        self._resent = False
        self._nudges = self._retries = self._auth_retries = self._stall_i = 0
        self._probing = False
        self._tools_out: set[str] = set()
        self._t0 = self._t_wait = self._sent = time.monotonic()
        self._patience = sum(len(c["source"]["data"]) for c in content if c["type"] == "image") / UPLOAD_BPS

    # ---------------- lifecycle ----------------
    @property
    def proc(self) -> subprocess.Popen | None:
        return getattr(self._p, "popen", None)

    def start(self) -> None:
        """Start the CLI if it isn't running. Cheap to call early: until the first question it sends nothing."""
        if self.mock or (self._p and self._p.alive):
            return
        wd = _workdir()
        sp_file = os.path.join(wd, f"system_prompt_{self.name}.txt")
        with open(sp_file, "w", encoding="utf-8") as f:
            f.write(self.system_prompt)
        args = lean_args(self.claude_path, self.model, self.mcp_config or "", self.safe_mode)
        args += ["--system-prompt-file", sp_file]
        if self.tools is not None:
            args += ["--tools", self.tools]
        elif self.allow_web:
            args += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
        else:
            args += ["--tools", ""]
        args += self.extra_args
        env = clean_env()
        env["CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS"] = DEAD_AFTER_MS.get(self.name, DEAD_AFTER_DEFAULT)
        log.info("starting claude: %s", " ".join(a if a else '""' for a in args))
        self._p = _Proc(args, self.cwd or wd, env, self._post)

    def reset(self) -> None:
        """Forget the conversation and have a fresh process ready (same object, same connections)."""
        self.close()
        self.start()

    def close(self) -> None:
        p, self._p = self._p, None          # events still queued from it are ignored from here on
        if isinstance(p, _Proc):
            p.close(0 if self.busy else 1.5)    # in the middle of something: stop it now, we may be quitting
        self._clock.stop()
        self.busy = self._cutting = self._user_cut = self._ran_tool = False
        self._then = None
        self._history = []
        self._turn += 1

    def _restart(self) -> bool:
        """The process is gone or stuck: get a new one. The next message tells it what was said so far."""
        p, self._p = self._p, None
        if p:
            p.kill()
        try:
            self.start()
            return True
        except OSError as e:
            log.warning("couldn't restart claude: %s", e)
            return False

    # ---------------- turns ----------------
    def ask(self, text: str, image_b64: str | None = None, media_type: str = "image/jpeg",
            images: list[str] | None = None) -> None:
        if self.busy:
            raise RuntimeError("busy")
        imgs = list(images or []) + ([image_b64] if image_b64 else [])
        self._begin(text, [{"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b}}
                           for b in imgs] + [{"type": "text", "text": text}])

    def send_text(self, text: str) -> None:
        """Add a user message mid-task (e.g. 'continue', or the user's answer)."""
        content = [{"type": "text", "text": text}]
        if self.busy:
            self._write({"type": "user", "message": {"role": "user", "content": content}})
        else:
            self._begin(text, content)

    def _begin(self, text: str, content: list) -> None:
        self._new_turn(text, content)
        self.busy = True
        if self.mock:
            self._p = tok = object()
            threading.Thread(target=self._mock_answer, args=(tok, text), daemon=True).start()
            return
        if self._cutting:                   # the previous turn failed and is still being stopped
            self._then = self._send_turn
        else:
            try:
                self.start()
            except OSError:
                self.busy = False
                raise
            self._send_turn()
        self._clock.start()

    def _send_turn(self) -> None:
        content = list(self._content)
        if self._history and self._p and not self._p.used:
            content.insert(0, {"type": "text", "text": self._recap()})
        self._send(content)

    def _send(self, content: list) -> None:
        self._said, self._held, self._deltas = "", "", False
        self._sent = time.monotonic()
        if self._p:
            self._p.used = True
        self._write({"type": "user", "message": {"role": "user", "content": content}})

    def _recap(self) -> str:
        def short(s: str, n: int) -> str:
            s = " ".join(ln for ln in s.splitlines() if not ln.startswith("[")).strip()
            return s if len(s) <= n else s[:n] + "…"
        said = "\n".join(f"User: {short(q, 500)}\nYou: {short(a, 800)}" for q, a in self._history[-6:])
        care = " Some of it may already be done on the PC: look before you repeat anything." if self.acts else ""
        return f"[Your session was restarted. The conversation so far:\n{said}\nIt goes on below.{care}]"

    def interrupt(self) -> None:
        """Stop the current answer: no more deltas from now on, and `finished` once the CLI has stopped (or was
        restarted because it didn't)."""
        if not self.busy or self._user_cut:
            return
        if self.mock:
            self._p = None
            self._finish({"interrupted": True})
            return
        self._user_cut = True
        self._cut(lambda: self._finish({"interrupted": True}))

    def _cut(self, then) -> None:
        self._then = then
        if self._cutting:
            return
        self._cutting = True
        self._tools_out.clear()
        self._write({"type": "control_request", "request_id": str(uuid.uuid4()),
                     "request": {"subtype": "interrupt"}})
        self._cuts += 1
        n, wait = self._cuts, INTERRUPT_ACK if self._p else 0
        QTimer.singleShot(int(wait * 1000), self, lambda: self._cut_overdue(n))

    def _cut_overdue(self, n: int) -> None:
        if self._cutting and n == self._cuts:
            log.info("interrupt not acknowledged; restarting claude")
            self._cut_done(reset=True)

    def _cut_done(self, reset: bool = False) -> None:
        self._cutting = False
        then, self._then = self._then, None
        if reset and not self._restart():
            self._fail("crash", "Couldn't restart Claude.")
        elif self._user_cut and reset:
            self._finish({"interrupted": True, "reset": True})
        elif then:
            then()

    def _nudge(self) -> bool:
        """Have the same process answer again, at once: keeps the conversation (and the screenshot) without
        sending it twice. After a half answer, ask for the rest of it."""
        if self._nudges >= 4 or (self.acts and self._ran_tool):
            return False
        self._nudges += 1
        log.info("connection dropped: asking again (%d)", self._nudges)
        self._join = bool(self._said)
        text = CONTINUE.format(self._said[-4000:]) if self._said else RESEND
        self._cut(lambda: self._send([{"type": "text", "text": text}]))
        return True

    def _finish(self, info: dict) -> None:
        if not info.get("interrupted"):
            self._flush_held()
        full = "".join(self._buf)
        self._history.append((self._text, full))
        self._over()
        self.finished.emit(full, info)

    def _fail(self, kind: str, msg: str) -> None:
        if self.busy:
            self._over()
            self.failed.emit(kind, msg)

    def _over(self) -> None:
        self.busy = self._user_cut = False
        self._turn += 1
        self._clock.stop()

    def _abort(self, kind: str, msg: str) -> None:
        """Give up on this turn now; the CLI is stopped in the background."""
        cut = self._cutting
        self._fail(kind, msg)
        if cut:
            self._then = None
        else:
            self._cut(None)

    def _tick(self) -> None:
        """Is the model still there? Only counts while we wait for it, not for a tool or the user."""
        now = time.monotonic()
        if self._tools_out or not self.busy or not self._p:
            self._t_wait, self._stall_i = now, 0
            return
        quiet = now - max(self._t_wait, self._p.last_rx)
        if quiet >= GIVE_UP + self._patience:
            health.note_fail("claude")
            log.warning("no answer for %.0fs: giving up", quiet)
            self._abort("offline", CUT_OFF if self._buf else UNREACHABLE)
        elif quiet < STALLS[0]:
            self._stall_i = 0
        elif self._stall_i < len(STALLS) and quiet >= STALLS[self._stall_i]:
            self._stall_i += 1
            self.stalled.emit(quiet)
        elif not self._cutting and min(quiet, now - self._sent) >= ASK_AGAIN + 2 * self._patience and not self._said:
            self._nudge()

    def respond_permission(self, request_id: str, allow: bool, tool_input: dict | None = None,
                           message: str = "") -> None:
        if allow:
            resp = {"behavior": "allow", "updatedInput": tool_input or {}}
        else:
            resp = {"behavior": "deny", "message": message or "The user said no."}
        self._write({"type": "control_response", "response": {"subtype": "success", "request_id": request_id,
                                                               "response": resp}})

    def _write(self, obj: dict) -> None:
        if self._p and not self.mock:
            self._p.send(obj)

    # ---------------- events ----------------
    def _post(self, p, kind: str, data) -> None:
        try:
            self._event.emit(p, kind, data)
        except RuntimeError:        # this object was deleted meanwhile
            pass

    def _handle(self, p, kind: str, data) -> None:
        if p is not self._p:
            return                              # a process we already replaced
        if kind == "rate_limit_event":
            self.rate_limit.emit(dict(data.get("rate_limit_info") or {}))
        elif kind == "init":
            self.init_info = data
            self.started.emit({"model": data.get("model"), "apiKeySource": data.get("apiKeySource")})
        elif kind == "exit":
            self._on_exit(data)
        elif kind == "result":
            self._on_result(data)
        elif self._cutting or not self.busy:
            return                              # leftovers of a turn that's over
        elif kind == "text":
            self._on_text(data)
        elif kind == "message_start":
            self._deltas = False
            # new assistant message inside the same turn (e.g. after a web search)
            if self._buf and not self._buf[-1].endswith("\n") and not self._join and self._replay is None:
                self._out("\n\n")
        elif kind == "assistant":
            self._on_assistant(data)
        elif kind == "user":
            self._on_tool_results(data)
        elif kind == "control_request":
            self._on_control(data)
        elif kind == "api_retry":
            self._on_retry(p, data)
        elif kind == "cut_short":
            self._on_dropped()
        elif kind == "online" and data == self._turn and not self._said:
            self._t_wait = time.monotonic()     # it deserves the full time again
            self._nudge()

    def _on_dropped(self) -> None:
        if self._said and self._replay is None and not self._nudge():
            self._replay, self._again, self._deltas = self._said, "", False

    def _on_text(self, chunk: str) -> None:
        self._deltas = True
        if self._first:
            self._first = False
            secs = time.monotonic() - self._t0
            health.note_ok("claude", secs)
            log.info("first words after %.2fs (%s)", secs, self.name)
        if self._replay is not None:
            # The CLI starts a dropped message over: skip what the user already got
            self._again += chunk
            if self._replay.startswith(self._again):
                return
            chunk = self._again[len(self._replay):] if self._again.startswith(self._replay) else "\n" + self._again
            self._replay = None
        self._join = False          # (it goes on exactly there, even in the middle of a word)
        self._out(chunk)

    def _out(self, chunk: str) -> None:
        """Pass text on. An @command line is held back until it's complete (the app can't use it earlier), so a
        command cut off by an interrupt or a dropped connection is never acted on."""
        if self.hold_commands:
            chunk, self._held = self._held + chunk, ""
            if not self._mid_line:
                lines, start = chunk.split("\n"), 0
                for i in range(len(lines)):
                    cmd = "\n".join(lines[start:i + 1])
                    last = i == len(lines) - 1
                    if cmd.lstrip().startswith("@") and not last and not _balanced(cmd):
                        continue                # JSON over several lines
                    if last and (not cmd.strip() or cmd.lstrip().startswith("@")):
                        self._held = cmd
                    start = i + 1
                if self._held:
                    chunk = chunk[:-len(self._held)]
                self._mid_line = not self._held and bool(lines[-1])
            elif "\n" in chunk:
                a, b = chunk.split("\n", 1)
                self._mid_line = False
                self._emit(a + "\n")
                if b:
                    self._out(b)
                return
        self._emit(chunk)

    def _emit(self, chunk: str) -> None:
        if chunk:
            self._buf.append(chunk)
            self._said += chunk
            self.delta.emit(chunk)

    def _flush_held(self) -> None:
        chunk, self._held = self._held, ""
        self._emit(chunk)

    def _on_assistant(self, ev: dict) -> None:
        msg = ev.get("message") or {}
        parts = [c for c in (msg.get("content") or []) if isinstance(c, dict)]
        text = "".join(c.get("text", "") for c in parts if c.get("type") == "text")
        if ev.get("error"):
            self._fail_from_error(ev["error"], text)
            return
        if not self._deltas and text:       # partial messages unsupported -> use whole message
            self._on_text(text)
        # the message is complete: the connection can't lose it any more
        self._said, self._deltas, self._replay = "", False, None
        for c in parts:
            if c.get("type") == "tool_use":
                self._ran_tool = True
                self._tools_out.add(str(c.get("id")))
                self.tool_use.emit(str(c.get("name", "")), dict(c.get("input") or {}))

    def _on_tool_results(self, ev: dict) -> None:
        content = (ev.get("message") or {}).get("content")
        for c in content if isinstance(content, list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                self._tools_out.discard(str(c.get("tool_use_id")))
                txt = c.get("content")
                if isinstance(txt, list):
                    txt = " ".join(x.get("text", "") for x in txt if isinstance(x, dict))
                self.tool_result.emit(str(c.get("tool_use_id", "")), str(txt or "")[:400])

    def _on_control(self, ev: dict) -> None:
        req = ev.get("request") or {}
        if req.get("subtype") == "can_use_tool":
            self._ran_tool = True
            self.permission.emit(str(ev.get("request_id")), str(req.get("tool_name", "")),
                                 dict(req.get("input") or {}))
        else:
            self._write({"type": "control_response", "response": {
                "subtype": "error", "request_id": ev.get("request_id"), "error": "unsupported"}})

    def _on_retry(self, p, ev: dict) -> None:
        """The CLI couldn't get through and will try again by itself, waiting longer each time (up to 30+ s)."""
        status, wait = ev.get("error_status"), float(ev.get("retry_delay_ms") or 0)
        self._retries += 1
        self._sent = time.monotonic()
        offline = status is None
        log.info("claude: try %s failed (%s %s), next in %.1fs",
                 ev.get("attempt"), status, ev.get("error"), wait / 1000)
        if offline:
            health.note_fail("claude")
        if status in (401, 403):            # the first one just refreshes the sign-in
            self._auth_retries += 1
            if self._auth_retries >= 2:
                self._abort("auth", "Claude Code isn't signed in to your Claude account yet.")
                return
        if status == 429 and wait > 15000:
            self._abort("limit", "You've reached your Claude usage limit for now.")
            return
        self.retrying.emit(self._retries, "No connection to Claude" if offline else
                           "Claude is overloaded" if status in (429, 529) else "Claude had a hiccup")
        self._on_dropped()
        if self._cutting or not self.busy:
            return
        if offline and wait >= 3000 and not self._probing and not (self.acts and self._ran_tool):
            # Don't sit out a long wait: go on as soon as the internet is back
            self._probing = True
            turn = self._turn

            def watch():
                time.sleep(0.5)
                while turn == self._turn and p is self._p:
                    if self.probe():
                        self._post(p, "online", turn)
                        break
                    time.sleep(1)
                self._probing = False
            threading.Thread(target=watch, daemon=True, name="claude-probe").start()

    def _on_result(self, ev: dict) -> None:
        self._tools_out.clear()
        u = dict(ev.get("usage") or {})
        u["num_turns"] = ev.get("num_turns")
        u["model"] = self.model
        u["session"] = self.name
        self.usage.emit(u)
        if self._cutting:
            self._cut_done()
        elif self.busy and ev.get("is_error"):
            self._fail_from_error(ev.get("subtype", "error"), str(ev.get("result") or ""))
        elif self.busy:
            if not "".join(self._buf).strip() and not self._held and ev.get("result"):
                self._buf = [str(ev["result"])]
            self._finish({"duration_ms": ev.get("duration_ms"), "terminal_reason": ev.get("terminal_reason"),
                          "mock": self.mock})

    def _on_exit(self, rc) -> None:
        err = "\n".join(self._p.stderr[-6:])
        log.info("claude exited rc=%s", rc)
        if self._cutting:
            self._cut_done(reset=True)
            return
        self._p = None
        if not self.busy:
            return
        if not self._buf and not self._resent and not (self.acts and self._ran_tool):
            self._resent = True
            if self._restart():
                self._retries += 1
                self.retrying.emit(self._retries, "Reconnecting to Claude")
                self._send_turn()
                return
        self._fail("crash", f"Claude stopped unexpectedly (exit {rc}).\n{err}")

    def _fail_from_error(self, err: str, text: str) -> None:
        low = (str(err) + " " + text).lower()
        if "auth" in low or "login" in low or "log in" in low:
            self._fail("auth", "Claude Code isn't signed in to your Claude account yet.")
        elif re.search(r"limit|quota|\brate\b|\busage\b", low):
            self._fail("limit", text or "You've reached your Claude usage limit for now.")
        elif "overload" in low:
            self._fail("error", "Claude is overloaded right now. Try again in a minute.")
        elif re.search(r"connect|network|timed? ?out|fetch failed|econn|enotfound|socket", low):
            health.note_fail("claude")
            self._fail("offline", CUT_OFF if self._buf else UNREACHABLE)
        else:
            self._fail("error", text or str(err))

    # ---------------- mock (for testing without an account) ----------------
    def _mock_answer(self, tok, text: str) -> None:
        from .mock_scripts import reply as scripted
        from .mock_scripts import slow_connection
        if slow_connection(text):       # "slow internet" in the question: what a bad connection looks like
            for n in (1, 2, 3):
                self._post(tok, "api_retry", {"attempt": n, "retry_delay_ms": 0, "error_status": None})
                time.sleep(1.5)
        time.sleep(0.6)
        reply, self._mock_step = scripted(text, getattr(self, "_mock_step", 0))
        for i in range(0, len(reply), 24):
            if tok is not self._p:
                return
            self._post(tok, "text", reply[i:i + 24])
            time.sleep(0.015)
        self._post(tok, "result", {})
