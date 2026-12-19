"""Mock-mode check of the guide's timing and ending.

A: two quick clicks on a step -> Buddy looks only once, after the LAST click plus a quiet moment.
B: the follow-up has neither a next step nor @done -> the guide still closes and shows ✓ Done.
C: a normal @done -> ✓ Done and the guide is off.
Run: python tests/guide_timing_check.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_guide_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402
from claudebuddy import mock_scripts  # noqa: E402

q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
# A plain window behind everything, so screenshots aren't blank on an empty test desktop.
from PySide6.QtWidgets import QWidget  # noqa: E402
bg = QWidget()
bg.setStyleSheet("background:#dfe6ee")
bg.setGeometry(q.primaryScreen().availableGeometry())
bg.show()
a = appmod.App(q, mock=True)
a.s.speak_answers = False
a.s.first_run_done = True
results = []
looks = []
orig_continue = a._guide_continue


def spy(event, extra=""):
    looks.append((time.monotonic(), event))
    orig_continue(event, extra)


a._guide_continue = spy


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail else ""), flush=True)


def target():
    t = a.watch.target
    return int((t.left + t.right) / 2), int((t.top + t.bottom) / 2)


def start(scenario):
    a._guide_end(quiet=True)
    looks.clear()
    if scenario == "B":
        mock_scripts.GUIDE[1] = "Okay, that should do it.\n"      # no @step, no @done
    else:
        mock_scripts.GUIDE[1] = ORIG1
    a.ask("how do I do the mock guide?", "en", via="voice")


ORIG1 = mock_scripts.GUIDE[1]
T = {}


def a_clicks():
    if not (a.guide.waiting and a.watch.armed):
        check("A step armed", False, f"waiting={a.guide.waiting}")
        return
    x, y = target()
    a._on_mouse("ldown", x, y)                         # first click: the step's target
    T["first"] = time.monotonic()
    QTimer.singleShot(500, lambda: (a._on_mouse("ldown", x + 40, y + 40), T.__setitem__("last", time.monotonic())))


def a_check():
    n = len(looks)
    gap = looks[0][0] - T["last"] if looks else -1
    check("A looks once after quick clicks", n == 1, f"{n} look(s)")
    check("A waits for the last click", gap >= appmod.GUIDE_QUIET_S - 0.05, f"looked {gap:.2f}s after the last click")


def b_click():
    if a.watch.armed:
        a._on_mouse("ldown", *target())


def b_check():
    bar = a.stepbar.text.text() if a.stepbar.isVisible() else "(hidden)"
    check("B guide closes without @done", not a.guide.active and "Done" in bar,
          f"active={a.guide.active} bar={bar!r}")


def c_click():
    if a.watch.armed:
        a._on_mouse("ldown", *target())


def c_step2():
    if a.watch.armed:
        a._on_mouse("ldown", *target())


def c_check():
    bar = a.stepbar.text.text() if a.stepbar.isVisible() else "(hidden)"
    check("C @done closes the guide", not a.guide.active and "Done" in bar, f"active={a.guide.active} bar={bar!r}")
    check("C cursor hidden after the guide", not a.buddy.win.isVisible(), f"visible={a.buddy.win.isVisible()}")
    print(f"SUMMARY: {sum(results)} passed, {len(results) - sum(results)} failed", flush=True)
    a.quit()


plan = [(1500, lambda: start("A")), (7000, a_clicks), (12000, a_check),
        (13000, lambda: start("B")), (19000, b_click), (23000, b_check),
        (27000, lambda: start("C")), (33000, c_click), (40000, c_step2), (44000, c_check)]
for t, f in plan:
    QTimer.singleShot(t, f)
q.exec()
