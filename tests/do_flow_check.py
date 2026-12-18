"""Real end-to-end 'do it' flow through the full app (uses a little of the Claude membership):
ask -> brain answers @do -> hands agent works in Notepad -> pill/glow/voice -> done.
Then a second task that hits a risky step (answered 'no' by voice), and a takeover pause/continue.
usage: do_flow_check.py <out_dir>"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else "."
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=False)
a.s.first_run_done = True
t0 = time.time()
seen = {"states": [], "confirm": [], "status": []}


def note(msg):
    print(f"[{time.time() - t0:5.1f}s] {msg}", flush=True)


a.hands.state_changed.connect(lambda s: (seen["states"].append(s), note(f"STATE {s}")))
a.hands.status.connect(lambda s: seen["status"].append(s))
a.hands.say.connect(lambda c: print(c, end="", flush=True))


def on_confirm(text):
    seen["confirm"].append(text)
    note(f"CONFIRM asked: {text!r}; pill={a.drivebar.text.text()!r}")
    a.drivebar.grab().save(os.path.join(out, "drive_confirm.png"))
    QTimer.singleShot(1500, lambda: a._on_transcribed("no", "en"))


a.hands.confirm_needed.connect(on_confirm)
phase = {"n": 0}


def on_state(st):
    if st == "run" and phase["n"] == 0 and len(seen["status"]) > 0:
        pass
    if st == "idle":
        phase["n"] += 1
        note(f"--- task {phase['n']} over; tokens={a.hands.task_tokens} tools={a.hands.tool_count}")
        if phase["n"] == 1:
            QTimer.singleShot(2500, task2)
        elif phase["n"] == 2:
            QTimer.singleShot(2500, task3)
        else:
            QTimer.singleShot(3000, finish)


a.hands.state_changed.connect(on_state)


def shot_pill():
    if a.drivebar.isVisible():
        a.drivebar.grab().save(os.path.join(out, "drive_run.png"))
        note(f"pill={a.drivebar.text.text()!r} glow={bool(a.glows.ws and a.glows.ws[0].isVisible())}")


def task1():
    note("ASK 1 (typed): open notepad new tab and type")
    a.ask("Please open Notepad in a new tab and write a short shopping list: milk, eggs, bread. Don't save.",
          "en", via="text")
    QTimer.singleShot(9000, shot_pill)


import subprocess  # noqa: E402

MARK = os.path.join(out, "delete_clicked.txt")
if os.path.exists(MARK):
    os.remove(MARK)
test_proc = None


def task2():
    note("ASK 2: risky-named button in a harmless test window (we will say no)")
    global test_proc
    test_proc = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "fake_delete_window.py"),
                                  MARK])
    time.sleep(1.5)
    a.ask("In the window called Buddy Test Window, click the Delete button.", "en", via="text")


def task3():
    note("ASK 3: takeover test - open calculator and compute 12*7")
    a.ask("Open Calculator and calculate 12 times 7 by clicking its buttons.", "en", via="text")

    def takeover():
        if a.hands.state == "run":
            note("simulate user moving the mouse -> takeover")
            a._on_takeover("mouse")
            QTimer.singleShot(2500, lambda: (note(f"paused? {a.hands.state}; pill={a.drivebar.text.text()!r}"),
                                             a._on_transcribed("continue", "en")))
    QTimer.singleShot(6000, takeover)


def finish():
    note(f"states={seen['states']}")
    note(f"confirms={seen['confirm']} test Delete clicked={os.path.exists(MARK)} (should be False)")
    if test_proc:
        test_proc.terminate()
    a.quit()


def start():
    if not a.logged_in:
        QTimer.singleShot(500, start)
        return
    task1()


QTimer.singleShot(1500, start)
QTimer.singleShot(400000, lambda: (note("TIMEOUT"), a.quit()))
q.exec()
