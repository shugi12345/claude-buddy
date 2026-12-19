"""Mock-mode UI check: chat window, sketch notes, task pill, shake clears everything.
Run: python tests/ui_check.py <out_dir>   (saves ui_chat.png, ui_sketch.png, ui_pill.png)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_ui_appdata")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy import app as appmod  # noqa: E402
from claudebuddy.overlay import Item  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else "."
q = QApplication(sys.argv)
q.setQuitOnLastWindowClosed(False)
appmod.setup_logging()
a = appmod.App(q, mock=True)
a.s.speak_answers = False
a.s.first_run_done = True
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail else ""), flush=True)


def chat():
    p = a.panel
    p.messages = []
    p.add_user("how does Kubernetes work?", True)
    p.end_answer("Kubernetes runs your app on a group of machines and keeps it the way you asked. You tell it "
                 "what you want, for example three copies of your app. The control plane writes that down in "
                 "etcd. The scheduler picks a machine for each copy. Then the kubelet on that machine starts the "
                 "containers and keeps checking on them.", kind="explain")
    p.add_user("how do I rotate this page?", True)
    p.end_answer("Open the Layout tab, then Orientation, and pick Landscape.", kind="guide")
    p.add_step(1, "Click Layout")
    p.add_step(2, "Click Orientation")
    p.add_step(3, "Click Landscape")
    p.add_note("✓ Done - Page is now landscape")
    p.add_user("איך עובד DNS?", False)
    p.end_answer("DNS הוא ספר הטלפונים של האינטרנט. כשאתה מקליד כתובת, המחשב שואל שרת DNS מה המספר שלה.",
                 kind="answer")
    p.add_error("You've hit your Claude usage limit. It resets at 18:00.")
    p.resize(460, 760)
    p.show()
    QTimer.singleShot(400, lambda: p.grab().save(os.path.join(out, "ui_chat.png")))


def sketch():
    import json
    from claudebuddy import mock_scripts as M
    src = open(M.__file__, encoding="utf-8").read()
    scene = json.loads([ln for ln in src.splitlines() if ln.startswith("@scene")][0][7:])
    c = a.canvas
    c.open_on(q.primaryScreen())
    c.set_scene(scene)
    c.show_all()
    for nid, text in (("etcd", "the cluster's memory"), ("api", "everything goes through here"),
                      ("kubelet", "one on every machine"), ("pods", "your app runs here")):
        c.note(nid, text)


def sketch_check():
    c = a.canvas
    c.grab().save(os.path.join(out, "ui_sketch.png"))
    from PySide6.QtCore import QRectF
    boxes = c._note_rects()
    nodes = [QRectF(r.x, r.y, r.w, r.h) for r in c.lay.nodes.values()]
    hits = sum(1 for b in boxes for r in nodes if b.intersects(r))
    hits += sum(1 for i, b in enumerate(boxes) for o in boxes[i + 1:] if b.intersects(o))
    check("sketch notes don't cover boxes", hits == 0, f"{hits} overlap(s)")


def pill():
    d = a.drivebar
    d.set_mode("run", "Writing in Claude Code…")
    xs = set()

    def sample(n=[0]):
        xs.add(d.text.geometry().x())
        n[0] += 1
        if n[0] < 20:
            QTimer.singleShot(60, sample)
        else:
            d.grab().save(os.path.join(out, "ui_pill.png"))
            check("pill text stays still while the dot pulses", len(xs) == 1, f"x positions {sorted(xs)}")
            d.hide()
            d.blink.stop()
    QTimer.singleShot(200, sample)


def shake():
    a.overlay.show_items([Item("point", 600, 400, label="Save"), Item("point", 640, 420, label="Save as")],
                         30, False, (0, 0))
    a.overlay.anchor = 0                     # the test's drawings don't belong to any program
    a.overlay.bound_vis = a.overlay._bound_target = 1.0
    a.buddy.caption("Here is the Save button", 10)
    a.guide.active = True
    a.stepbar.show_step(1, "Click Save", q.primaryScreen())
    QTimer.singleShot(300, do_shake)


def do_shake():
    a._on_shake()
    QTimer.singleShot(110, mid_shake)
    QTimer.singleShot(450, after_shake)


def mid_shake():
    """Half-way through: things are fading, not gone in one frame."""
    ov = [w for w in a.overlay.windows.values() if w.isVisible()]
    fading = {"sketch tab": a.canvas.isVisible() and 0.0 < a.canvas.windowOpacity() < 1.0,
              "drawings": bool(ov) and 0.0 < a.overlay.opacity() < 1.0,
              "caption": a.buddy.cap.isVisible() and 0.0 < a.buddy.cap.opacity < 1.0}
    check("shake fades things out smoothly", all(fading.values()),
          str({k: v for k, v in fading.items() if not v}))


def after_shake():
    left = {"sketch tab": a.canvas.is_open or a.canvas.isVisible(), "drawings": a.overlay.active, "caption": a.buddy.cap.isVisible(), "drawing windows": any(w.isVisible() for w in a.overlay.windows.values()),
            "guide": a.guide.active, "step bar": a.stepbar.isVisible()}
    check("shake clears everything", not any(left.values()), str({k: v for k, v in left.items() if v}))
    print(f"SUMMARY: {sum(results)} passed, {len(results) - sum(results)} failed", flush=True)
    a.quit()


for t, f in ((800, chat), (1500, sketch), (4500, sketch_check), (5000, pill), (7000, shake)):
    QTimer.singleShot(t, f)
q.exec()
