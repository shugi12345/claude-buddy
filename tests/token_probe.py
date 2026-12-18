"""Measure the fixed context cost of a claude -p session under different flag sets (one tiny turn each)."""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy.claude_client import _workdir, clean_env, find_claude  # noqa: E402

claude = find_claude()
SP = "You are a terse test agent. Use tools when asked, then reply with one word."
PROMPT = os.environ.get("PROBE_PROMPT", "hi")
MCP = os.path.join(_workdir(), "probe_mcp.json")
with open(MCP, "w") as f:
    json.dump({"mcpServers": {}}, f)

CONFIGS = {
    "T tool plain": ["--tools", "Bash"],
    "T tool strict-mcp": ["--tools", "Bash", "--strict-mcp-config", "--mcp-config", MCP],
    "T tool strict+safe": ["--tools", "Bash", "--strict-mcp-config", "--mcp-config", MCP, "--safe-mode"],
    "X bash+ps+read plain": ["--tools", "Bash,PowerShell,Read"],
    "X bash+ps+read host": ["--tools", "Bash,PowerShell,Read", "--permission-prompts", "host"],
    "X bash+ps+read host safe": ["--tools", "Bash,PowerShell,Read", "--permission-prompts", "host", "--safe-mode"],
    "X ps only plain": ["--tools", "PowerShell"],
    "brain-v2 (tools none)": ["--tools", ""],
    "brain + safe-mode": ["--tools", "", "--safe-mode"],
    "brain + no setting sources": ["--tools", "", "--setting-sources", "", "--strict-mcp-config",
                                   "--mcp-config", MCP, "--disable-slash-commands"],
    "hands tools + safe-mode": ["--tools", "PowerShell,Read,Write,Edit,Glob,Grep", "--safe-mode"],
    "hands tools + no sources": ["--tools", "PowerShell,Read,Write,Edit,Glob,Grep", "--setting-sources", "",
                                 "--strict-mcp-config", "--mcp-config", MCP, "--disable-slash-commands"],
}
only = sys.argv[1:]
for name, extra in CONFIGS.items():
    if only and not any(o in name for o in only):
        continue
    args = [claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--no-session-persistence", "--model", "haiku", "--system-prompt", SP] + extra
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=clean_env(), cwd=_workdir())
    p.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": PROMPT}}) + "\n").encode())
    p.stdin.flush()
    t0 = time.time()
    res = None
    for line in iter(p.stdout.readline, b""):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            res = ev
            break
        if time.time() - t0 > 90:
            break
    p.stdin.close()
    p.kill()
    if not res:
        print(f"{name:32s} FAILED: {p.stderr.read().decode()[-300:]}")
        continue
    u = res.get("usage", {})
    total = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
    print(f"{name:32s} input total {total:6d}  (new {u.get('input_tokens')}, cache write "
          f"{u.get('cache_creation_input_tokens')}, cache read {u.get('cache_read_input_tokens')})  "
          f"{time.time() - t0:.1f}s  err={res.get('is_error')}")
