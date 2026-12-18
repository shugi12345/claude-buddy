"""Simulate holding Ctrl+Win: the app should listen, then transcribe (silence -> 'didn't catch that'),
and the Start menu must not open."""
import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_ptt_appdata")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=True)
a.s.speak_answers = False
u = ctypes.windll.user32
seen = []
a.hooks.ptt.connect(lambda act: seen.append(act))
orig = a.buddy.set_state
a.buddy.set_state = lambda s: (seen.append("state:" + s), orig(s))


def press():
    k = u.keybd_event
    k(0x11, 0, 0, 0)          # Ctrl down
    k(0x5B, 0, 0, 0)          # LWin down
    time.sleep(1.5)
    k(0x5B, 0, 2, 0)          # LWin up
    k(0x11, 0, 2, 0)          # Ctrl up


def check():
    fg = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(u.GetForegroundWindow(), fg, 256)
    print("events:", [s for s in seen if s != "state:speaking"])
    print("foreground window class after release:", fg.value)
    a.quit()


QTimer.singleShot(3000, lambda: threading.Thread(target=press, daemon=True).start())
QTimer.singleShot(9000, check)
q.exec()
