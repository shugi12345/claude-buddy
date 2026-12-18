"""Drives the real app in mock mode and saves images of the panel and the overlay drawn on the screen."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_visual_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else "."
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
a = appmod.App(q, mock=True)
a.s.animate_pointer = False


def step1():
    a.hotkey_ask()
    a.panel.input.setPlainText("Where is the File menu? (עברית test)")
    a.panel._submit()


def step2():
    a.panel.grab().save(os.path.join(out, "panel.png"))
    scr = QGuiApplication.primaryScreen()
    base = scr.grabWindow(0)
    qp = QPainter(base)
    for w in a.overlay.windows.values():
        if w.scr is scr:
            qp.drawPixmap(0, 0, w.grab().scaled(base.size()))
    qp.end()
    base.save(os.path.join(out, "overlay.png"))
    print("items:", [(i.type, round(i.x), round(i.y), i.label, i.snapped) for i in a.overlay.items])
    print("windows:", list(a.overlay.windows))
    a.quit()


QTimer.singleShot(800, step1)
QTimer.singleShot(5500, step2)
q.exec()
