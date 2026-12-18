"""Drive buddy-pc over stdio without Claude: open Notepad, type, read back, close without saving."""
import json
import os
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
env = dict(os.environ, BUDDY_AUTO_CONFIRM="yes")
p = subprocess.Popen([PY, "-m", "claudebuddy.pcserver"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     env=env)
rid = 0


def call(method, params=None):
    global rid
    rid += 1
    p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
                  .encode())
    p.stdin.flush()
    return json.loads(p.stdout.readline())


def tool(name, **args):
    t0 = time.perf_counter()
    r = call("tools/call", {"name": name, "arguments": args})["result"]
    dt = (time.perf_counter() - t0) * 1000
    txt = " ".join(c.get("text", "[image]") for c in r["content"])
    print(f"\n### {name} {json.dumps(args, ensure_ascii=False)[:120]}  ({dt:.0f} ms, ~{len(txt) // 4} tokens)"
          f"{'  ERROR' if r.get('isError') else ''}\n{txt[:1500]}")
    return txt


print(call("initialize", {"protocolVersion": "2025-06-18"})["result"]["serverInfo"])
tools = call("tools/list")["result"]["tools"]
print("tools:", [t["name"] for t in tools], "schema chars:", len(json.dumps(tools)))
tool("open", target="notepad")
tool("act", steps=[{"key": "ctrl+n"}, {"wait": "settle"}])   # own new tab, never the user's documents
look = tool("look")
edit = next((ln.split()[0] for ln in look.replace(" | ", "\n").splitlines()
             if " doc" in ln or " edit" in ln and "Text editor" in ln), None)
print("text area id:", edit)
tool("act", steps=[{"type": "Shopping list:\n- milk\n- eggs\n- לחם (bread)"}])
tool("act", steps=[{"key": "ctrl+a"}, {"key": "ctrl+c"}])
if edit:
    tool("read_text", id=edit)
# close without saving
tool("act", steps=[{"key": "ctrl+w"}, {"wait": "settle"}])
look2 = tool("look")
dont = next((ln.split()[0] for ln in look2.replace(" | ", "\n").splitlines() if "Don't save" in ln), None)
if dont:
    tool("act", steps=[{"click": dont}])
p.stdin.close()
p.wait(5)
