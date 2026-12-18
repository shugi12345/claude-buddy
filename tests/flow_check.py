"""End-to-end dry run in mock mode: explainer + 2-step guide completed by simulated clicks."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_flow_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

out = sys.argv[1]
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=True)
a.s.speak_answers = False
a.s.first_run_done = True
log = []


def note(msg):
    log.append(f"{time.strftime('%H:%M:%S')} {msg}")
    print(log[-1], flush=True)


def step_explain():
    note("ASK explain")
    a.ask("how does Kubernetes work?", "en", via="voice")


def check_explain():
    note(f"canvas visible={a.canvas.isVisible()} nodes={len(a.canvas.lay.nodes) if a.canvas.lay else 0} "
         f"shown={len(a.canvas.visible)} focus={a.canvas.focus_id!r} buddy={a.buddy.state}")
    a.canvas.grab().save(os.path.join(out, "flow_explain.png"))
    a.canvas.close_canvas()


def step_guide():
    note("ASK guide")
    a.ask("how do I do the mock guide?", "en", via="voice")


def click_target():
    w = a.watch
    note(f"guide active={a.guide.active} waiting={a.guide.waiting} armed={w.armed} step={a.guide.step.get('n')} "
         f"overlay_items={len(a.overlay.items)} stepbar='{a.stepbar.text.text()}'")
    if w.armed and w.target:
        t = w.target
        cx, cy = (t.left + t.right) / 2, (t.top + t.bottom) / 2
        note(f"simulate OFF-target click at 5,5 then HIT at {cx:.0f},{cy:.0f}")
        a._on_mouse("ldown", 5, 5)            # off target, screen won't change -> ignored after settle
        QTimer.singleShot(900, lambda: (a._on_mouse("ldown", int(cx), int(cy)),
                                        note(f"after hit: overlay_items={len(a.overlay.items)} "
                                             f"settling={a.guide.settling!r} stepbar='{a.stepbar.text.text()}'")))


def final():
    note(f"END guide active={a.guide.active} stepbar='{a.stepbar.text.text()}' steps={a.guide.count}")
    a.quit()


QTimer.singleShot(1500, step_explain)
QTimer.singleShot(12000, check_explain)
QTimer.singleShot(13000, step_guide)
QTimer.singleShot(19000, click_target)        # step 1
QTimer.singleShot(29000, click_target)        # step 2
QTimer.singleShot(40000, final)
q.exec()
