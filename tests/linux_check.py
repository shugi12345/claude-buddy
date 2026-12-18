"""Linux smoke test (no Claude needed): screen, windows, accessibility tree, typing/clicking, the tool server.

Run inside a Linux desktop session with a text editor available (mousepad / gedit / gnome-text-editor):
    python tests/linux_check.py OUT_DIR
"""
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/cb_linux"
os.makedirs(out, exist_ok=True)
results = []


def check(name, fn):
    t0 = time.time()
    try:
        r = fn()
        results.append((name, True, str(r)[:300]))
        print(f"PASS {name} ({time.time() - t0:.1f}s): {str(r)[:300]}", flush=True)
        return r
    except Exception as e:  # noqa: BLE001
        results.append((name, False, repr(e)))
        print(f"FAIL {name}: {e!r}", flush=True)
        return None


from claudebuddy import linput, plat, screen, winutil, xwin  # noqa: E402

check("session", lambda: (plat.session_type(), plat.desktop(), linput.listen_backend(), linput.inject_backend()))
check("monitors", winutil.monitors)
check("cursor", winutil.cursor_pos)


def grab():
    img = screen.grab_rect(0, 0, 400, 300)
    img.save(os.path.join(out, "grab.png"))
    return img.size


check("screen grab", grab)

editor = next((e for e in ("mousepad", "gedit", "gnome-text-editor", "kate", "xed") if shutil.which(e)), None)
proc = None
if editor:
    proc = subprocess.Popen([editor], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(4)
check("active window", lambda: (xwin.active_window(), xwin.active_title(), xwin.window_process(xwin.active_window())))
check("window list", lambda: [(t, p) for _, t, p in xwin.top_windows(6)])

from claudebuddy import executor_linux as ex  # noqa: E402
from claudebuddy.atspi_tree import Tree  # noqa: E402

tree = Tree()
check("a11y look", lambda: tree.look())


def typing():
    w = ex.find_window(editor or "", ())
    if w:
        ex.focus_window(w)
        time.sleep(0.4)
    ex.type_text("Hello from Buddy, typed on Linux! 123")
    time.sleep(0.5)
    f = tree.focused()
    return tree.read_text(f, 500) if f else "(no focused element found)"


check("type + read back", typing)
check("unicode via clipboard", lambda: (ex.type_text(" שלום"), time.sleep(0.5),
                                        tree.read_text(tree.focused(), 500) if tree.focused() else None)[2])
check("keys", lambda: (ex.press_keys("ctrl+a"), ex.press_keys("delete"), time.sleep(0.3), "ok")[2])
check("changes", lambda: tree.changes())


def pcserver():
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "look", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "act", "arguments": {"steps": [{"type": "via the tool server"}]}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "screenshot", "arguments": {"max_edge": 300}}}]
    env = dict(os.environ, BUDDY_AUTO_CONFIRM="1")
    p = subprocess.run([sys.executable, "-m", "claudebuddy.pcserver"], input="\n".join(json.dumps(r) for r in reqs) + "\n",
                       capture_output=True, text=True, timeout=60, env=env,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    outs = []
    for line in p.stdout.splitlines():
        d = json.loads(line)
        c = d.get("result", {}).get("content", [])
        outs.append([x.get("type") + ":" + (x.get("text") or "")[:120].replace("\n", " / ") for x in c])
    if p.stderr.strip():
        outs.append("stderr: " + p.stderr[-300:])
    return outs


check("tool server", pcserver)


def set_and_click():
    tree.look()
    ed = next((n for n in tree.nodes.values() if n.editable), None)
    r1 = ex.set_text(ed, "replaced text", replace=True) if ed else "no edit field"
    time.sleep(0.3)
    txt = tree.read_text(tree.focused(), 200) if tree.focused() else None
    menu = next((n for n in tree.nodes.values() if n.role == "menu"), None)
    r2 = ex.click_element(menu) if menu else "no menu"
    time.sleep(0.5)
    ch = tree.changes()
    ex.press_keys("esc")
    return r1, txt, r2, ch[:200]


check("set text + click menu", set_and_click)


def hooks():
    from PySide6.QtCore import QCoreApplication
    from claudebuddy.hooks import Hooks
    app = QCoreApplication.instance() or QCoreApplication([])
    h = Hooks("Ctrl+Super")
    seen = []
    h.ptt.connect(seen.append)
    h.esc.connect(lambda: seen.append("esc"))
    time.sleep(1.0)
    inj = linput.injector()
    for code, down in ((29, True), (125, True)):
        inj.key_ev(code, down)
    t_end = time.time() + 0.6
    while time.time() < t_end:
        app.processEvents()
        time.sleep(0.02)
    for code in (125, 29):
        inj.key_ev(code, False)
    inj.key_ev(1, True)
    inj.key_ev(1, False)
    t_end = time.time() + 1.0
    while time.time() < t_end:
        app.processEvents()
        time.sleep(0.02)
    h.close()
    assert "press" in seen and "release" in seen and "esc" in seen, seen
    return (h.backend, seen)


check("hold-to-talk + Esc hooks", hooks)

if proc:
    proc.kill()
print("\nSUMMARY:", sum(1 for r in results if r[1]), "passed,", sum(1 for r in results if not r[1]), "failed")
json.dump(results, open(os.path.join(out, "linux_check.json"), "w"), indent=1)
