"""Buddy starts talking, then the mouse is shaken (SetCursorPos, which the hook sees as real movement).
Speech must stop quickly."""
import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CLAUDEBUDDY_TEST_INJECTED"] = "1"
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_shake_appdata")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=True)
u = ctypes.windll.user32
t = {}
a.hooks.shake.connect(lambda: t.setdefault("shake", time.monotonic()))


def talk():
    a.speech.say("This is a long sentence that Buddy is saying out loud so that we can test whether shaking "
                 "the mouse makes it stop talking right away. It keeps going and going for quite a while.")


def shake():
    x0, y0 = 900, 600
    t["start"] = time.monotonic()
    for i in range(14):
        u.mouse_event(0x1, 160 if i % 2 else -160, 0, 0, 0)
        time.sleep(0.045)


def check():
    st = t.get("shake")
    print("shake detected:", st is not None,
          f"({(st - t['start']) * 1000:.0f} ms after shaking began)" if st else "")
    print("still speaking after shake:", a.speech.busy())
    a.quit()


QTimer.singleShot(2500, talk)
QTimer.singleShot(6000, lambda: (print("speaking before shake:", a.speech.busy()),
                                 threading.Thread(target=shake, daemon=True).start()))
QTimer.singleShot(8000, check)
q.exec()
