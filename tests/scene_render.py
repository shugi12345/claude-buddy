"""Render a scene JSON (file path or the built-in real-Claude K8s scene) fully shown, to a PNG."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

REAL_K8S = {"title": "How Kubernetes works", "layout": "layers",
            "groups": [{"id": "cp", "label": "Control plane"}, {"id": "wn", "label": "Worker nodes"}],
            "nodes": [{"id": "you", "label": "You", "icon": "🧑‍💻"},
                      {"id": "api", "label": "API server", "sub": "front door", "in": "cp"},
                      {"id": "etcd", "label": "etcd", "sub": "stores desired state", "in": "cp"},
                      {"id": "sched", "label": "Scheduler", "sub": "picks a machine", "in": "cp"},
                      {"id": "ctrl", "label": "Controllers", "sub": "fix any drift", "in": "cp"},
                      {"id": "kubelet", "label": "Kubelet", "sub": "agent on each node", "in": "wn"},
                      {"id": "pods", "label": "Pods", "sub": "your running containers", "icon": "📦", "in": "wn",
                       "style": "good"}],
            "edges": [{"id": "e1", "from": "you", "to": "api", "label": "kubectl apply"},
                      {"id": "e2", "from": "api", "to": "etcd"},
                      {"id": "e3", "from": "sched", "to": "api", "style": "dashed"},
                      {"id": "e4", "from": "ctrl", "to": "api", "style": "dashed"},
                      {"id": "e5", "from": "api", "to": "kubelet"},
                      {"id": "e6", "from": "kubelet", "to": "pods", "label": "starts"}]}

app = QApplication(sys.argv)
from claudebuddy.canvas import ExplainCanvas  # noqa: E402

out = sys.argv[1]
scene = json.load(open(sys.argv[2], encoding="utf-8")) if len(sys.argv) > 2 else REAL_K8S
c = ExplainCanvas()
c.open_on(app.primaryScreen())
c.set_scene(scene)
c.show_all()
QTimer.singleShot(int(os.environ.get('GRAB_MS', '5000')), lambda: (c.grab().save(out), app.quit()))
app.exec()
