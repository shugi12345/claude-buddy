"""Talks to the Claude Code CLI (`claude -p`) so answers use the user's Claude membership.

One long-lived process per conversation (stream-json in/out), so follow-ups keep context
and replies start fast. No API key is ever used: API-key env vars are stripped.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import subprocess
import threading
import time
import uuid

from PySide6.QtCore import QObject, Signal

from . import winutil
from .config import WORK_DIR

log = logging.getLogger(__name__)

STRIP_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_")
STRIP_ENV = {"CLAUDECODE", "CLAUDE_PID", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
             "CLAUDE_PREVIEW_CLASSIFIER_FLOOR", "ANTHROPIC_MODEL"}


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
    if proc.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                       creationflags=winutil.CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


class ClaudeSession(QObject):
    """A single conversation. Signals are emitted from reader threads; Qt queues them to the GUI."""

    delta = Signal(str)                 # streamed text chunk
    finished = Signal(str, dict)        # full text, result info
    failed = Signal(str, str)           # kind, message   (kind: auth|missing|limit|crash|error)
    started = Signal(dict)              # init info

    tool_use = Signal(str, dict)        # tool name, input  (hands sessions)
    tool_result = Signal(str, str)      # tool_use id, short text
    permission = Signal(str, str, dict)  # request_id, tool name, input  -> answer with respond_permission()
    usage = Signal(dict)                # per-turn token usage
    rate_limit = Signal(dict)           # rate_limit_info from the CLI (utilization, resetsAt…)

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
        self.proc: subprocess.Popen | None = None
        self.busy = False
        self._buf: list[str] = []
        self._lock = threading.Lock()
        self._stderr_tail: list[str] = []
        self._closing = False
        self._turn_done = threading.Event()
        self.init_info: dict = {}

    # ---------------- lifecycle ----------------
    def start(self) -> None:
        if self.mock or (self.proc and self.proc.poll() is None):
            return
        wd = _workdir()
        sp_file = os.path.join(wd, f"system_prompt_{self.name}.txt")
        with open(sp_file, "w", encoding="utf-8") as f:
            f.write(self.system_prompt)
        # Only our own MCP servers: the user's claude.ai connectors would otherwise add ~70k tokens to
        # every request after the first (measured), which burns the membership limit.
        mcp = self.mcp_config or os.path.join(wd, "no_mcp.json")
        if not self.mcp_config and not os.path.isfile(mcp):
            with open(mcp, "w", encoding="utf-8") as f:
                f.write('{"mcpServers": {}}')
        args = [self.claude_path, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--no-session-persistence",
                "--model", self.model, "--system-prompt-file", sp_file,
                "--strict-mcp-config", "--mcp-config", mcp] + (["--safe-mode"] if self.safe_mode else [])
        if self.tools is not None:
            args += ["--tools", self.tools]
        elif self.allow_web:
            args += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
        else:
            args += ["--tools", ""]
        args += self.extra_args
        wd = self.cwd or wd
        log.info("starting claude: %s", " ".join(a if a else '""' for a in args))
        self._closing = False
        self._stderr_tail = []
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=wd, env=clean_env(), creationflags=winutil.CREATE_NO_WINDOW, bufsize=0)
        threading.Thread(target=self._read_stdout, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()

    def close(self) -> None:
        self._closing = True
        p, self.proc = self.proc, None
        if p:
            try:
                p.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            threading.Thread(target=lambda: (time.sleep(1.5), kill_tree(p)), daemon=True).start()
        self.busy = False

    # ---------------- turns ----------------
    def ask(self, text: str, image_b64: str | None = None, media_type: str = "image/jpeg",
            images: list[str] | None = None) -> None:
        if self.busy:
            raise RuntimeError("busy")
        imgs = list(images or []) + ([image_b64] if image_b64 else [])
        self.busy = True
        self._buf = []
        self._turn_done.clear()
        self.last_activity = time.time()
        if self.mock:
            threading.Thread(target=self._mock_answer, args=(text, bool(imgs)), daemon=True).start()
            return
        if not self.proc or self.proc.poll() is not None:
            self.start()
        content = []
        for b in imgs:
            content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b}})
        content.append({"type": "text", "text": text})
        msg = {"type": "user", "message": {"role": "user", "content": content}}
        self._write(msg)

    def interrupt(self) -> None:
        """Stop the current answer. Tries a polite interrupt, then restarts the process."""
        if not self.busy:
            return
        if self.mock:
            self.busy = False
            self.finished.emit("".join(self._buf) + "\n\n*(stopped)*", {"interrupted": True})
            return
        self._write({"type": "control_request", "request_id": str(uuid.uuid4()),
                     "request": {"subtype": "interrupt"}})

        def _watchdog():
            if not self._turn_done.wait(4):
                log.info("interrupt not acknowledged; restarting claude")
                p = self.proc
                self.proc = None
                self._closing = True
                if p:
                    kill_tree(p)
                self.busy = False
                self.finished.emit("".join(self._buf) + "\n\n*(stopped - conversation memory was reset)*",
                                   {"interrupted": True, "reset": True})
        threading.Thread(target=_watchdog, daemon=True).start()

    def respond_permission(self, request_id: str, allow: bool, tool_input: dict | None = None,
                           message: str = "") -> None:
        if allow:
            resp = {"behavior": "allow", "updatedInput": tool_input or {}}
        else:
            resp = {"behavior": "deny", "message": message or "The user said no."}
        self._write({"type": "control_response", "response": {"subtype": "success", "request_id": request_id,
                                                               "response": resp}})

    def send_text(self, text: str) -> None:
        """Add a user message mid-task (e.g. 'continue', or the user's answer)."""
        if not self.proc or self.proc.poll() is not None:
            return
        self.busy = True
        self._turn_done.clear()
        self._write({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}})

    def _write(self, obj: dict) -> None:
        try:
            self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except Exception as e:  # noqa: BLE001
            log.warning("write to claude failed: %s", e)
            self.busy = False
            self.failed.emit("crash", "Lost connection to Claude. Your next message will reconnect.\n" + self._stderr_text())
            self.proc = None

    # ---------------- reading ----------------
    def _read_stderr(self, proc: subprocess.Popen) -> None:
        for line in iter(proc.stderr.readline, b""):
            s = line.decode("utf-8", "replace").rstrip()
            if s:
                self._stderr_tail = (self._stderr_tail + [s])[-20:]
                log.debug("claude stderr: %s", s)

    def _stderr_text(self) -> str:
        return "\n".join(self._stderr_tail[-6:])

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        got_delta = False
        for line in iter(proc.stdout.readline, b""):
            try:
                ev = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if t == "control_request":
                req = ev.get("request", {})
                if req.get("subtype") == "can_use_tool":
                    self.permission.emit(str(ev.get("request_id")), str(req.get("tool_name", "")),
                                         dict(req.get("input") or {}))
                else:
                    self._write({"type": "control_response", "response": {
                        "subtype": "error", "request_id": ev.get("request_id"), "error": "unsupported"}})
                continue
            if t == "rate_limit_event":
                self.rate_limit.emit(dict(ev.get("rate_limit_info") or {}))
                continue
            if t == "user":
                for c in (ev.get("message", {}).get("content") or []):
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        content = c.get("content")
                        if isinstance(content, list):
                            content = " ".join(x.get("text", "") for x in content if isinstance(x, dict))
                        self.tool_result.emit(str(c.get("tool_use_id", "")), str(content or "")[:400])
                continue
            if t == "system" and ev.get("subtype") == "init":
                self.init_info = ev
                self.started.emit({"model": ev.get("model"), "apiKeySource": ev.get("apiKeySource")})
            elif t == "stream_event":
                e = ev.get("event", {})
                if e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                    chunk = e["delta"].get("text", "")
                    if chunk:
                        got_delta = True
                        self._buf.append(chunk)
                        self.delta.emit(chunk)
                elif e.get("type") == "message_start":
                    # new assistant message inside the same turn (e.g. after a web search)
                    if self._buf and not self._buf[-1].endswith("\n"):
                        self._buf.append("\n\n")
                        self.delta.emit("\n\n")
            elif t == "assistant":
                msg = ev.get("message", {})
                err = ev.get("error")
                text = "".join(c.get("text", "") for c in msg.get("content", []) if c.get("type") == "text")
                for c in msg.get("content", []):
                    if c.get("type") == "tool_use":
                        self.tool_use.emit(str(c.get("name", "")), dict(c.get("input") or {}))
                if err:
                    self._fail_from_error(err, text)
                    continue
                if not got_delta and text:       # partial messages unsupported -> use whole message
                    self._buf.append(text)
                    self.delta.emit(text)
                got_delta = False
            elif t == "result":
                self._turn_done.set()
                u = dict(ev.get("usage") or {})
                u["num_turns"] = ev.get("num_turns")
                u["model"] = self.model
                u["session"] = self.name
                self.usage.emit(u)
                if not self.busy:
                    continue
                self.busy = False
                if ev.get("is_error"):
                    self._fail_from_error(ev.get("subtype", "error"), str(ev.get("result", "")))
                    continue
                full = "".join(self._buf)
                if not full.strip() and ev.get("result"):
                    full = str(ev["result"])
                self.finished.emit(full, {"duration_ms": ev.get("duration_ms"),
                                          "terminal_reason": ev.get("terminal_reason")})
        # process exited
        rc = proc.wait()
        if proc is self.proc or self.busy:
            was_busy = self.busy
            self.busy = False
            self.proc = None
            if not self._closing and was_busy:
                self.failed.emit("crash", f"Claude stopped unexpectedly (exit {rc}).\n{self._stderr_text()}")
            log.info("claude exited rc=%s", rc)

    def _fail_from_error(self, err: str, text: str) -> None:
        self.busy = False
        self._turn_done.set()
        low = (str(err) + " " + text).lower()
        if "auth" in low or "login" in low or "log in" in low:
            self.failed.emit("auth", "Claude Code isn't signed in to your Claude account yet.")
        elif "limit" in low or "rate" in low or "usage" in low or "quota" in low:
            self.failed.emit("limit", text or "You've reached your Claude usage limit for now.")
        elif "overload" in low:
            self.failed.emit("error", "Claude is overloaded right now. Try again in a minute.")
        else:
            self.failed.emit("error", text or str(err))

    # ---------------- mock (for testing without an account) ----------------
    def _mock_answer(self, text: str, has_image: bool) -> None:
        from .mock_scripts import reply as scripted
        time.sleep(0.6)
        reply, self._mock_step = scripted(text, getattr(self, "_mock_step", 0))
        for i in range(0, len(reply), 24):
            if not self.busy:
                return
            chunk = reply[i:i + 24]
            self._buf.append(chunk)
            self.delta.emit(chunk)
            time.sleep(0.015)
        self.busy = False
        self.finished.emit("".join(self._buf), {"mock": True})

    def _mock_answer_v1(self, text: str, has_image: bool) -> None:
        reply = (f"**Mock mode.** You asked: _{text}_\n\nI {'can' if has_image else 'cannot'} see a screenshot. "
                 "Here is a list:\n\n1. First step\n2. Second step\n\n```python\nprint('hi')\n```\n"
                 "<draw>[{\"type\":\"point\",\"x\":200,\"y\":150,\"label\":\"Click here\",\"text\":\"File\"},"
                 "{\"type\":\"box\",\"x\":400,\"y\":300,\"w\":220,\"h\":80,\"label\":\"This panel\"},"
                 "{\"type\":\"arrow\",\"x1\":900,\"y1\":600,\"x2\":700,\"y2\":420,\"label\":\"Look\"},"
                 "{\"type\":\"circle\",\"x\":1100,\"y\":250,\"r\":50,\"label\":\"Circle\"}]</draw>")
        for i in range(0, len(reply), 12):
            if not self.busy:
                return
            chunk = reply[i:i + 12]
            self._buf.append(chunk)
            self.delta.emit(chunk)
            time.sleep(0.02)
        self.busy = False
        self.finished.emit("".join(self._buf), {"mock": True})
