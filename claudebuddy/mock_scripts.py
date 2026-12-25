"""Scripted replies for --mock mode (test the whole app without using the Claude plan)."""
from __future__ import annotations

import re

K8S = """@mode explain
Kubernetes is like a manager for your containers, it keeps your apps running the way you said you wanted them.
@scene {"title":"How Kubernetes works","layout":"layers","groups":[{"id":"cp","label":"Control plane"},{"id":"wn","label":"Worker nodes"}],"nodes":[{"id":"you","label":"You","icon":"🧑‍💻"},{"id":"api","label":"API server","sub":"front door","in":"cp"},{"id":"etcd","label":"etcd","sub":"stores desired state","in":"cp"},{"id":"sched","label":"Scheduler","sub":"picks a machine","in":"cp"},{"id":"kubelet","label":"Kubelet","sub":"agent on each node","in":"wn"},{"id":"pods","label":"Pods","sub":"your running containers","icon":"📦","in":"wn","style":"good"}],"edges":[{"id":"e1","from":"you","to":"api","label":"kubectl apply"},{"id":"e2","from":"api","to":"etcd"},{"id":"e3","from":"sched","to":"api","style":"dashed"},{"id":"e5","from":"api","to":"kubelet"},{"id":"e6","from":"kubelet","to":"pods"}]}
@show you
You start by telling Kubernetes what you want, for example, run three copies of my app.
@show api @focus api
That request goes to the API server, the front door for everything in the cluster.
@show etcd @focus etcd
It saves your wish in a small database called etcd.
@show sched @focus sched
The scheduler decides which machine has room for each copy.
@show kubelet,pods @focus pods
On each machine, the kubelet starts your containers, grouped into pods.
So you describe the goal, and Kubernetes keeps working to make it true.
"""

ANSWER = """@mode answer
@point {"x":%d,"y":%d,"text":"","label":"right here"}
This is a mock answer. In real use, Claude would explain what's on your screen and point at it.
"""

GUIDE = [
    """@mode guide
@plan {"goal":"Mock guide","steps_est":2}
@step {"n":1,"action":"click","x":%d,"y":%d,"text":"","label":"the middle","expect":"nothing much"}
Mock guide, step one. Click the glowing spot in the middle of your screen.
""",
    """@step {"n":2,"action":"click","x":%d,"y":%d,"text":"","label":"upper left","expect":"nothing"}
Nice, I saw that. Now click the spot in the upper left.
""",
    """Great, that's everything.
@done {"summary":"Mock guide finished"}
""",
]


def slow_connection(text: str) -> bool:
    return bool(re.search(r"\b(slow|bad) internet\b", text, re.I))


def reply(text: str, guide_step: int) -> tuple[str, int]:
    m = re.search(r"Screenshot screen 1: (\d+)x(\d+)", text)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (1430, 804)
    low = text.lower()
    if "the user did step" in low or "says they did" in low or "skip" in low or "clicked" in low:
        nxt = min(guide_step + 1, len(GUIDE) - 1)
        body = GUIDE[nxt]
        return (body % (w // 5, h // 5) if "%d" in body else body), nxt
    if "kubernetes" in low or "explain" in low:
        return K8S, guide_step
    if "guide" in low or "how do i" in low:
        return GUIDE[0] % (w // 2, h // 2), 0
    return ANSWER % (w // 2, h // 3), guide_step
