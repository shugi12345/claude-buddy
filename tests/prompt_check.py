"""Sends real questions through the membership with the v2 prompt and checks the protocol output."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from claudebuddy import capture  # noqa: E402
from claudebuddy.claude_client import ClaudeSession, find_claude  # noqa: E402
from claudebuddy.layout import layout  # noqa: E402
from claudebuddy.prompts import SYSTEM_PROMPT, turn_text  # noqa: E402
from claudebuddy.protocol import Command, parse_all  # noqa: E402

QUESTIONS = sys.argv[1:] or ["how does Kubernetes work?"]
app = QCoreApplication(sys.argv)
s = ClaudeSession(find_claude(), "sonnet", SYSTEM_PROMPT, allow_web=False)
state = {"i": 0, "t0": 0, "first": None}


def ask_next():
    if state["i"] >= len(QUESTIONS):
        app.quit()
        return
    q = QUESTIONS[state["i"]]
    state["i"] += 1
    shot = capture.grab_monitor_under_cursor()
    lang = "he" if any("\u0590" <= c <= "\u05ff" for c in q) else "en"
    text = turn_text(q, [{"n": 1, "w": shot.img_w, "h": shot.img_h, "primary": True}], {"lang": lang})
    state["t0"], state["first"] = time.time(), None
    print(f"\n===== Q: {q}")
    s.ask(text, shot.b64())


def on_delta(d):
    if state["first"] is None:
        state["first"] = time.time() - state["t0"]


def on_done(full, info):
    print(full)
    ev = parse_all(full)
    cmds = [e for e in ev if isinstance(e, Command)]
    print(f"--- first token {state['first']:.1f}s, total {time.time() - state['t0']:.1f}s, "
          f"commands: {[c.name for c in cmds]}")
    for c in cmds:
        if c.name == "scene" and isinstance(c.args, dict):
            lay = layout(c.args)
            print(f"    scene '{c.args.get('title')}' layout={c.args.get('layout')} nodes={len(lay.nodes)} "
                  f"edges={len(lay.edges)} size={lay.width:.0f}x{lay.height:.0f}")
    ask_next()


s.delta.connect(on_delta)
s.finished.connect(on_done)
s.failed.connect(lambda k, m: (print("FAILED", k, m), app.quit()))
s.start()
QTimer.singleShot(100, ask_next)
QTimer.singleShot(240000, app.quit)
app.exec()
s.close()
time.sleep(1.5)
