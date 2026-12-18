import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from test_v2 import K8S  # noqa: E402

app = QApplication(sys.argv)
from claudebuddy.canvas import ExplainCanvas  # noqa: E402

out = sys.argv[1]
scene = dict(K8S)
if len(sys.argv) > 2 and sys.argv[2] == "he":
    scene = {"title": "איך עובד DNS", "layout": "flow",
             "nodes": [{"id": "you", "label": "הדפדפן שלך", "icon": "🌐"},
                       {"id": "res", "label": "שרת DNS", "sub": "ספר הטלפונים של האינטרנט"},
                       {"id": "root", "label": "שרת שורש"}, {"id": "site", "label": "google.com", "sub": "142.250.1.1"}],
             "edges": [{"from": "you", "to": "res", "label": "מה הכתובת?"}, {"from": "res", "to": "root"},
                       {"from": "res", "to": "site", "label": "IP"}]}
c = ExplainCanvas()
c.open_on(app.primaryScreen())
c.set_scene(scene)
c.hint = "Click anywhere or Esc to close  ·  hold Ctrl+Win to ask a follow-up"
c.show_all()
c.focus("api" if "nodes" in scene and any(n["id"] == "api" for n in scene["nodes"]) else "res")
c.note("etcd" if scene is not K8S else "etcd", "Stores the desired state")
c.set_caption("The API server writes your wish down in etcd, the cluster's memory.")
QTimer.singleShot(2200, lambda: (c.grab().save(out), app.quit()))
app.exec()
