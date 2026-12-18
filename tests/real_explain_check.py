"""Real Claude + real voice: explainer timing (first audio, scene build-up) and a final canvas screenshot."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_real_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

out = sys.argv[1]
question = sys.argv[2] if len(sys.argv) > 2 else "how does Kubernetes work?"
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=False)
a.s.first_run_done = True
t = {"t0": 0.0, "asked": False, "first_audio": None, "shot": False}


def note(m):
    print(f"[{time.time() - t['t0']:5.1f}s] {m}", flush=True)


a.speech.speaking.connect(lambda s: (t.__setitem__("first_audio", t["first_audio"] or time.time() - t["t0"]),
                                     note(f"SAY: {s[:90]}")))
a.speech.command.connect(lambda c: note(f"CMD @{c.name} {str(c.args)[:60]}"))


def poll():
    if not a.logged_in:
        return
    if not t["asked"]:
        t["asked"], t["t0"] = True, time.time()
        note(f"asking: {question}")
        a.ask(question, appmod.detect_lang(question), via="voice")
        QTimer.singleShot(15000, lambda: a.canvas.grab().save(os.path.join(out, "real_explain_mid.png")))
        return
    if t["first_audio"] and not (a.session.busy or a.speech.busy()) and not t["shot"]:
        t["shot"] = True
        QTimer.singleShot(1500, finish)


def finish():
    a.canvas.grab().save(os.path.join(out, "real_explain.png"))
    note(f"done. first audio after {t['first_audio']:.1f}s; nodes={len(a.canvas.lay.nodes) if a.canvas.lay else 0}")
    a.quit()


timer = QTimer()
timer.timeout.connect(poll)
timer.start(300)
QTimer.singleShot(180000, lambda: (note("TIMEOUT"), finish()))
q.exec()
