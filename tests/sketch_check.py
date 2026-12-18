"""Real Claude (membership): ask explain questions, save each @scene as JSON and render it in the sketch tab.
usage: sketch_check.py <out_dir> "question" ["question" ...]"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from claudebuddy.claude_client import ClaudeSession, find_claude  # noqa: E402
from claudebuddy.prompts import SYSTEM_PROMPT, turn_text  # noqa: E402
from claudebuddy.protocol import Command, parse_all  # noqa: E402

out = sys.argv[1]
QUESTIONS = sys.argv[2:]
app = QCoreApplication(sys.argv)
s = ClaudeSession(find_claude(), "sonnet", SYSTEM_PROMPT, allow_web=False)
st = {"i": 0, "t0": 0.0}


def ask_next():
    if st["i"] >= len(QUESTIONS):
        app.quit()
        return
    q = QUESTIONS[st["i"]]
    st["i"] += 1
    lang = "he" if any("\u0590" <= c <= "\u05ff" for c in q) else "en"
    st["t0"] = time.time()
    s.ask(turn_text(q, [], {"lang": lang}))


def on_done(full, info):
    q = st["i"]
    cmds = [e for e in parse_all(full) if isinstance(e, Command)]
    scenes = [c.args for c in cmds if c.name == "scene" and isinstance(c.args, dict)]
    print(f"\n===== Q{q}: {QUESTIONS[q - 1]}  ({time.time() - st['t0']:.1f}s, {len(scenes)} scene(s))")
    for k, sc in enumerate(scenes, 1):
        p = os.path.join(out, f"q{q}_scene{k}.json")
        json.dump(sc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
        print(f"  scene {k}: {sc.get('title')} | layout={sc.get('layout')} nodes={len(sc.get('nodes', []))} "
              f"edges={len(sc.get('edges', []))}")
        subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "scene_render.py"),
                        p.replace(".json", ".png"), p], timeout=40)
    ask_next()


s.finished.connect(on_done)
s.failed.connect(lambda k, m: (print("FAILED", k, m), app.quit()))
s.start()
QTimer.singleShot(100, ask_next)
QTimer.singleShot(400000, app.quit)
app.exec()
