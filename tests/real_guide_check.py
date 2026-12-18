"""Real Claude + real Windows Settings: does guide mode point at the right thing, notice the click, continue?"""
import ctypes
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_real_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402

out = sys.argv[1]
MAX_CLICKS = int(sys.argv[2]) if len(sys.argv) > 2 else 2
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:"], creationflags=0x08000000)
a = appmod.App(q, mock=False)
a.s.speak_answers = False
a.s.first_run_done = True
state = {"clicks": 0, "t0": time.time(), "asked": False, "last_token": -1}
u = ctypes.windll.user32


def note(m):
    print(f"[{time.time() - state['t0']:5.1f}s] {m}", flush=True)


def real_click(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    u.mouse_event(0x2, 0, 0, 0, 0)
    u.mouse_event(0x4, 0, 0, 0, 0)


def snapshot(name):
    scr = q.primaryScreen()
    base = scr.grabWindow(0)
    qp = QPainter(base)
    for w in a.overlay.windows.values():
        if w.isVisible():
            qp.drawPixmap(0, 0, w.grab())
    if a.stepbar.isVisible():
        qp.drawPixmap(a.stepbar.pos(), a.stepbar.grab())
    qp.end()
    base.save(os.path.join(out, name))


def poll():
    if not a.logged_in:
        return
    if not state["asked"]:
        state["asked"] = True
        note("asking: how do I change my desktop wallpaper?")
        a.ask("how do I change my desktop wallpaper?", "en", via="voice")
        return
    g, w = a.guide, a.watch
    if not g.active and state["clicks"] > 0 and not (a.session and a.session.busy):
        note(f"guide ended. stepbar='{a.stepbar.text.text()}'")
        finish()
        return
    if g.waiting and w.armed and g.token != state["last_token"] and not g.settling:
        state["last_token"] = g.token
        t = w.target
        st = g.step
        note(f"STEP {st.get('n')}: {st.get('action')} '{st.get('text')}' expect='{st.get('expect')}' "
             f"snapped={t.snapped if t else None} target={tuple(round(v) for v in (t.left, t.top, t.right, t.bottom)) if t else None}")
        note(f"   said: {a.turn_text.strip()[:200]}")
        snapshot(f"guide_step{st.get('n')}.png")
        if state["clicks"] >= MAX_CLICKS:
            note("stopping before the final step (don't actually change the wallpaper)")
            a._guide_command("stop")
            finish()
            return
        if t and st.get("action") == "click":
            cx, cy = (t.left + t.right) / 2, (t.top + t.bottom) / 2
            state["clicks"] += 1
            note(f"   clicking for real at {cx:.0f},{cy:.0f}")
            real_click(cx, cy)
            a._on_mouse("ldown", int(cx), int(cy))   # our hook ignores injected clicks, so feed it directly
            note(f"   overlay items after click: {len(a.overlay.items)}; stepbar='{a.stepbar.text.text()}'")


def finish():
    timer.stop()
    a.quit()
    subprocess.run(["taskkill", "/IM", "SystemSettings.exe", "/F"], capture_output=True)


timer = QTimer()
timer.timeout.connect(poll)
timer.start(500)
QTimer.singleShot(150000, lambda: (note("TIMEOUT"), finish()))
q.exec()
