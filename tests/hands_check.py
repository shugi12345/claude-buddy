"""Real Claude (membership) hands task without the full app. Prints narration, tool steps, timing and tokens.
usage: hands_check.py "task" [simple] [yes|no]   (yes/no = answer to any confirmation)"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ctypes  # noqa: E402

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from claudebuddy.claude_client import find_claude  # noqa: E402
from claudebuddy.config import Settings  # noqa: E402
from claudebuddy.hands import Hands  # noqa: E402

task = sys.argv[1]
simple = len(sys.argv) > 2 and sys.argv[2] == "simple"
answer = sys.argv[3] if len(sys.argv) > 3 else "yes"
app = QCoreApplication(sys.argv)
s = Settings()
h = Hands(s, find_claude())
t0 = time.time()
tot = {"in": 0, "out": 0, "turns": 0, "cache_read": 0}


def note(m):
    print(f"[{time.time() - t0:5.1f}s] {m}", flush=True)


h.say.connect(lambda c: print(c, end="", flush=True))
h.status.connect(lambda t: note(f"STATUS {t}"))
h.target.connect(lambda x, y, lab, a: note(f"TARGET {a} {lab!r} at {x:.0f},{y:.0f}"))


def on_confirm(text):
    note(f"CONFIRM? {text} -> answering {answer}")
    QTimer.singleShot(300, lambda: h.answer_confirm(answer == "yes"))


h.confirm_needed.connect(on_confirm)
h.question.connect(lambda q: (note(f"QUESTION {q}"), QTimer.singleShot(300, lambda: h.answer_question("yes"))))


def on_usage(u):
    tot["in"] += u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
    tot["cache_read"] += u.get("cache_read_input_tokens", 0)
    tot["out"] += u.get("output_tokens", 0)
    tot["turns"] = u.get("num_turns")


h.usage.connect(on_usage)
h.rate_limit.connect(lambda r: note(f"RATE {r.get('rateLimitType')} used={r.get('utilization')}"))
h.finished.connect(lambda summ: (note(f"FINISHED tools={h.tool_count} turns={tot['turns']} input={tot['in']} "
                                      f"(cached {tot['cache_read']}) output={tot['out']}"),
                                 QTimer.singleShot(500, app.quit)))
h.failed.connect(lambda k, m: (note(f"FAILED {k}: {m[:300]}"), QTimer.singleShot(500, app.quit)))
QTimer.singleShot(200, lambda: (note("START"), h.start_task(task, simple)))
QTimer.singleShot(240000, lambda: (note("TIMEOUT"), h.stop("timeout"), QTimer.singleShot(3000, app.quit)))
app.exec()
h.close()
