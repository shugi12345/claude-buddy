"""Renders one scene of every sketch kind to PNGs (for eyeballing) and checks basic invariants.
Run: python tests/sketch_gallery.py <out_dir>
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QRectF, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from claudebuddy.canvas import ExplainCanvas  # noqa: E402

SCENES = {
    "table": {"title": "TCP vs UDP", "layout": "grid", "nodes": [
        {"id": "t", "type": "table", "label": "Which one when?", "cols": ["", "TCP", "UDP"],
         "rows": [["Delivery", "guaranteed, in order", "best effort"], ["Speed", "slower", "faster"],
                  ["Connection", "handshake first", "none"], ["Used for", "web, email, files", "games, calls, video"]]}]},
    "list": {"title": "Deploying a web app", "layout": "flow", "nodes": [
        {"id": "s", "type": "list", "label": "Steps", "numbered": True,
         "items": ["Build the container image", "Push it to the registry", "Update the deployment",
                   "Kubernetes rolls out new pods", "Old pods are removed"]},
        {"id": "ok", "label": "Live!", "shape": "round", "style": "good"}],
        "edges": [{"from": "s", "to": "ok"}]},
    "bars": {"title": "Where the time goes", "layout": "grid", "nodes": [
        {"id": "c", "type": "bars", "label": "Page load (ms)", "unit": "ms",
         "bars": [{"label": "DNS", "value": 20}, {"label": "Connect", "value": 45}, {"label": "Server", "value": 180,
                                                                                    "style": "warn"},
                  {"label": "Download", "value": 60}, {"label": "Render", "value": 95}]}]},
    "shapes": {"title": "A web request", "layout": "flow", "nodes": [
        {"id": "u", "label": "You", "shape": "circle", "icon": "🧑"},
        {"id": "cdn", "label": "CDN", "sub": "cached copies", "shape": "cloud", "style": "info"},
        {"id": "hit", "label": "Cached?", "shape": "diamond"},
        {"id": "app", "label": "App server", "shape": "round"},
        {"id": "db", "label": "Database", "shape": "db", "style": "primary"},
        {"id": "page", "label": "HTML page", "shape": "doc", "style": "good"}],
        "edges": [{"from": "u", "to": "cdn", "label": "GET /"}, {"from": "cdn", "to": "hit"},
                  {"from": "hit", "to": "app", "label": "no"}, {"from": "app", "to": "db", "label": "query"},
                  {"from": "app", "to": "page"}]},
    "code": {"title": "A tiny API", "layout": "flow", "nodes": [
        {"id": "code", "type": "code", "label": "server.py",
         "code": "from flask import Flask\napp = Flask(__name__)\n\n@app.get('/hello')\ndef hello():\n    # runs on every request\n    return {'msg': 'hi'}"},
        {"id": "client", "label": "Browser", "icon": "🌐"}],
        "edges": [{"from": "client", "to": "code", "label": "GET /hello"}]},
    "cycle": {"title": "The water cycle", "layout": "cycle", "nodes": [
        {"id": "ev", "label": "Evaporation"}, {"id": "co", "label": "Condensation", "shape": "cloud"},
        {"id": "pr", "label": "Precipitation"}, {"id": "col", "label": "Collection", "style": "info"}],
        "edges": [{"from": "ev", "to": "co"}, {"from": "co", "to": "pr"}, {"from": "pr", "to": "col"},
                  {"from": "col", "to": "ev"}]},
    "stack": {"title": "The web stack", "layout": "stack", "nodes": [
        {"id": "a", "label": "Your app", "style": "primary"}, {"id": "f", "label": "Framework", "sub": "React, Django"},
        {"id": "r", "label": "Runtime", "sub": "Node, Python"}, {"id": "o", "label": "Operating system"},
        {"id": "h", "label": "Hardware", "style": "muted"}]},
    "big": {"title": "Kubernetes in detail", "layout": "flow", "nodes": [
        {"id": f"n{i}", "label": lab, "sub": "does a thing here"} for i, lab in enumerate(
            ["You", "kubectl", "API server", "etcd", "Scheduler", "Controller", "Kubelet", "Container runtime",
             "Pod", "Service", "Ingress", "Users"])],
        "edges": [{"from": f"n{i}", "to": f"n{i + 1}", "label": "then"} for i in range(11)]},
    "real_sql": {"title": "SQL vs NoSQL", "layout": "compare", "nodes": [
        {"id": "t", "type": "table", "label": "SQL vs NoSQL", "cols": ["", "SQL", "NoSQL"],
         "rows": [["Data shape", "Fixed tables", "Flexible documents"], ["Relationships", "Joins, strong", "Manual, weaker"],
                  ["Consistency", "Strong by default", "Often eventual"], ["Scaling", "Mostly vertical", "Easy horizontal"],
                  ["Examples", "Postgres, MySQL", "MongoDB, DynamoDB"]]},
        {"id": "pick", "type": "list", "label": "Rule of thumb",
         "items": ["Related data, money, reports: SQL", "Huge scale, changing shapes: NoSQL",
                   "Not sure: start with Postgres"]}]},
    "hebrew_table": {"title": "השוואה", "layout": "grid", "nodes": [
        {"id": "t", "type": "table", "cols": ["", "RAM", "דיסק"],
         "rows": [["מהירות", "מהיר מאוד", "איטי יותר"], ["נשמר אחרי כיבוי", "לא", "כן"]]}]},
}

out = sys.argv[1] if len(sys.argv) > 1 else "."
app = QApplication(sys.argv)
c = ExplainCanvas()
fails = []
names = list(SCENES)


def run(i=0):
    if i >= len(names):
        print("SUMMARY:", "all rendered" if not fails else "FAILED " + "; ".join(fails), flush=True)
        app.quit()
        return
    name = names[i]
    c.open_on(app.primaryScreen())
    c.set_scene(SCENES[name])
    c.show_all()
    if name == "list":
        c.focus("s.3")
    if name == "table":
        c.focus("t.2")
        c.note("t", "pick by what you can't lose")
    if name == "big":
        c.focus("n6")
    if name == "real_sql":
        c.focus("pick.3")

    def snap():
        c._tick()
        c.repaint()
        c.grab().save(os.path.join(out, f"sk_{name}.png"))
        # invariants: text readable (zoomed in when the drawing is big), nothing outside the layout
        s = c.scale
        if s < c.READ_MIN - 0.01:
            fails.append(f"{name}: scale {s:.2f} too small to read")
        for nid, r in c.lay.nodes.items():
            for oid, o in c.lay.nodes.items():
                if nid < oid and QRectF(r.x, r.y, r.w, r.h).intersects(QRectF(o.x, o.y, o.w, o.h)):
                    fails.append(f"{name}: {nid} overlaps {oid}")
        if c.manual:
            fails.append(f"{name}: stopped following along without being touched")
        if c.focus_id:
            fr = c._rect_of(c.focus_id)
            tl, br = c._map(fr.topLeft()), c._map(fr.bottomRight())
            if not c._body().adjusted(-2, -2, 2, 2).contains(QRectF(tl, br)):
                fails.append(f"{name}: the focused '{c.focus_id}' is off screen")
        print(f"{name}: scale {s:.2f}, layout {c.lay.width:.0f}x{c.lay.height:.0f}, map {'yes' if c._mini else 'no'}",
              flush=True)
        c.close_canvas(animate=False)
        QTimer.singleShot(100, lambda: run(i + 1))

    def tick_until(t_end):
        c._tick()
        app.processEvents()
        if time.monotonic() < t_end:
            QTimer.singleShot(16, lambda: tick_until(t_end))
        else:
            snap()
    tick_until(time.monotonic() + 5.0)


QTimer.singleShot(300, run)
app.exec()
