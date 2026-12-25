"""Live check of buddy-pc on a small window of its own: really types, picks from a drop-down and clicks.
Uses the real mouse and keyboard for about a second, so keep your hands off meanwhile.
Run: python tests/live_window_check.py   (or: python tests/run_all.py --live)
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITLE = "Buddy Speed Test Window"


def window():
    from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    app = QApplication(sys.argv)
    w = QWidget()
    w.setWindowTitle(TITLE)
    lay = QVBoxLayout(w)
    name, theme, apply, out = QLineEdit(), QComboBox(), QPushButton("Apply"), QLabel("waiting")
    name.setAccessibleName("Name field")
    theme.setAccessibleName("Theme")
    theme.addItems(["Light", "Dark", "Blue"])
    apply.clicked.connect(lambda: out.setText(f"applied {name.text()} {theme.currentText()}"))
    for x in (name, theme, apply, out):
        lay.addWidget(x)
    w.resize(360, 200)
    w.show()
    app.exec()


def main() -> int:
    env = {**os.environ, "PYTHONPATH": ROOT, "APPDATA": tempfile.mkdtemp(prefix="cb_live_"),
           "PYTHONIOENCODING": "utf-8"}
    env.pop("BUDDY_IPC", None)
    win = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--window"])
    srv = subprocess.Popen([sys.executable, "-m", "claudebuddy.pcserver"], cwd=ROOT, env=env,
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    n = 0

    def call(method, **params):
        nonlocal n
        n += 1
        t = time.perf_counter()
        srv.stdin.write((json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}) + "\n").encode())
        srv.stdin.flush()
        return json.loads(srv.stdout.readline())["result"], (time.perf_counter() - t) * 1000

    def tool(name, **args):
        r, ms = call("tools/call", name=name, arguments=args)
        return r["content"][0]["text"], ms

    def check(name, ok, detail=""):
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
        return ok

    try:
        _, ms = call("initialize")
        good = check("server answers quickly", ms < 1500, f"{ms:.0f} ms")
        time.sleep(2)
        view, ms = tool("look", window=TITLE)
        if not check("finds the window", TITLE in view.split("\n")[0], f"{ms:.0f} ms"):
            return 1

        def eid(name):
            return re.search(r'(e\d+) \w+\S* "' + name, view).group(1)
        said, ms = tool("act", steps=[{"type": "hello", "into": eid("Name field")},
                                      {"select": eid("Theme"), "option": "Dark"}, {"click": eid("Apply")}])
        view = tool("look", window=TITLE)[0]
        ok = "applied hello Dark" in view
        good &= check("type + select + click really happened", ok, f"{ms:.0f} ms" if ok else said)
        return 0 if good else 1
    finally:
        srv.kill()
        win.kill()


if __name__ == "__main__":
    window() if "--window" in sys.argv else sys.exit(main())
