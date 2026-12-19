"""Records the README's GIFs and screenshots from the real app (practice mode, no Claude calls).

Only Buddy's own windows are captured (each window renders itself), never the rest of your screen.
Run:  python tools/make_media.py [only-this-name]      ->  docs/media/*.gif, *.png
"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["APPDATA"] = os.path.join(os.environ.get("TEMP", "."), "cb_media_appdata")

from PIL import Image  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

OUT = os.path.join(ROOT, "docs", "media")
os.makedirs(OUT, exist_ok=True)
ONLY = sys.argv[1] if len(sys.argv) > 1 else ""
BG = (236, 232, 226)
FPS = 15

app = QApplication(sys.argv)
app.setQuitOnLastWindowClosed(False)
from claudebuddy import app as appmod  # noqa: E402
from claudebuddy.overlay import Item  # noqa: E402

appmod.setup_logging()
A = appmod.App(app, mock=True)
A.s.speak_answers = False
A.s.first_run_done = True
SCR = app.primaryScreen()
DPR = SCR.devicePixelRatio()


# ------------------------------------------------------------------ capture helpers
def to_pil(img: QImage) -> Image.Image:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    return Image.frombuffer("RGBA", (img.width(), img.height()), bytes(img.constBits()), "raw", "RGBA", 0, 1).copy()


def compose(region: QRect, layers) -> Image.Image:
    """Paint our own windows (each renders itself) onto a plain background, cropped to `region`."""
    img = QImage(int(region.width() * DPR), int(region.height() * DPR), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(DPR)
    img.fill(QColor(*BG))
    qp = QPainter(img)
    for w in layers:
        if w is None or not w.isVisible() or w.windowOpacity() <= 0.01:
            continue
        g = w.frameGeometry()
        part = g.intersected(region)
        if part.isEmpty():
            continue
        pm = w.grab(QRect(part.topLeft() - g.topLeft(), part.size()))
        qp.setOpacity(w.windowOpacity())
        qp.drawPixmap(part.topLeft() - region.topLeft(), pm)
    qp.end()
    return to_pil(img).convert("RGB")


class Recorder:
    def __init__(self, name, region_fn, layers_fn, width=900):
        self.name, self.region_fn, self.layers_fn, self.width = name, region_fn, layers_fn, width
        self.frames = []
        self.t = QTimer()
        self.t.setTimerType(Qt.PreciseTimer)
        self.t.setInterval(1000 // FPS)
        self.t.timeout.connect(self.grab)

    def start(self):
        self.t.start()

    def grab(self):
        im = compose(self.region_fn(), self.layers_fn())
        if im.width != self.width:
            im = im.resize((self.width, round(im.height * self.width / im.width)), Image.LANCZOS)
        self.frames.append(im)

    def save(self, hold=2.0):
        self.t.stop()
        fr = self.frames
        sample = Image.new("RGB", (fr[0].width, fr[0].height * 6))
        for i, k in enumerate(range(0, len(fr), max(1, len(fr) // 6))[:6]):
            sample.paste(fr[k], (0, fr[0].height * i))
        pal = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
        q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in fr]
        dur = [1000 // FPS] * len(q)
        dur[-1] = int(hold * 1000)
        path = os.path.join(OUT, self.name + ".gif")
        q[0].save(path, save_all=True, append_images=q[1:], duration=dur, loop=0, optimize=False, disposal=1)
        fr[-1].save(os.path.join(OUT, self.name + ".png"))
        print(f"{self.name}.gif  {len(q)} frames  {os.path.getsize(path) / 1e6:.1f} MB", flush=True)


def run_script(steps, end, then):
    for t, fn in steps:
        QTimer.singleShot(int(t * 1000), fn)
    QTimer.singleShot(int(end * 1000), then)


# ------------------------------------------------------------------ the sketch tab
C = A.canvas
CW, CH = 1100, 640


def canvas_region():
    g = C.frameGeometry()
    return g.adjusted(4, 4, -4, 4)


def open_canvas(size=(CW, CH)):
    g = SCR.availableGeometry()
    w, h = size
    C.user_geom = QRect(g.x() + (g.width() - w) // 2, g.y() + (g.height() - h) // 2, w, h)
    C.open_on(SCR)


def canvas_gif(name, scene, steps, end, then, width=900, size=(CW, CH)):
    open_canvas(size)
    C.set_scene(scene)
    C.set_caption("")
    rec = Recorder(name, canvas_region, lambda: [C], width)
    rec.start()

    def done():
        rec.save()
        C.close_canvas(animate=False)
        QTimer.singleShot(300, then)
    run_script(steps, end, done)


def cap(text):
    return lambda: C.set_caption(text)


K8S = {"title": "How Kubernetes works", "layout": "layers",
       "groups": [{"id": "cp", "label": "Control plane"}, {"id": "wn", "label": "Worker nodes"}],
       "nodes": [{"id": "you", "label": "You", "icon": "🧑‍💻"},
                 {"id": "api", "label": "API server", "sub": "front door", "in": "cp"},
                 {"id": "etcd", "label": "etcd", "sub": "stores desired state", "in": "cp", "shape": "db"},
                 {"id": "sched", "label": "Scheduler", "sub": "picks a machine", "in": "cp"},
                 {"id": "kubelet", "label": "Kubelet", "sub": "agent on each node", "in": "wn"},
                 {"id": "pods", "label": "Pods", "sub": "your running containers", "icon": "📦", "in": "wn",
                  "style": "good"}],
       "edges": [{"id": "e1", "from": "you", "to": "api", "label": "kubectl apply"}, {"id": "e2", "from": "api", "to": "etcd"},
                 {"id": "e3", "from": "sched", "to": "api", "style": "dashed"}, {"id": "e5", "from": "api", "to": "kubelet"},
                 {"id": "e6", "from": "kubelet", "to": "pods"}]}


def gif_kubernetes(then):
    canvas_gif("sketch-kubernetes", K8S, [
        (0.3, cap("Kubernetes keeps your app running the way you asked.")),
        (0.8, lambda: C.show_ids(["you"])),
        (2.0, lambda: (C.show_ids(["api"]), C.focus("api"))),
        (2.0, cap("You tell the API server what you want, like three copies of your app.")),
        (3.8, lambda: (C.show_ids(["etcd"]), C.focus("etcd"))),
        (3.8, cap("It writes that down in etcd, the cluster's memory.")),
        (5.4, lambda: (C.show_ids(["sched"]), C.focus("sched"))),
        (5.4, cap("The scheduler picks a machine for each copy...")),
        (7.0, lambda: (C.show_ids(["kubelet", "pods"]), C.focus("pods"))),
        (7.0, cap("...and the kubelet on that machine starts your pods and keeps them healthy.")),
        (8.6, lambda: C.note("pods", "your app runs here")),
        (9.8, lambda: C.unfocus()),
    ], 11.0, then, size=(1640, 700))


SQL = {"title": "SQL vs NoSQL", "layout": "compare", "nodes": [
    {"id": "t", "type": "table", "label": "SQL vs NoSQL", "cols": ["", "SQL", "NoSQL"],
     "rows": [["Data shape", "Fixed tables", "Flexible documents"], ["Relationships", "Joins, strong", "Manual, weaker"],
              ["Consistency", "Strong by default", "Often eventual"], ["Scaling", "Mostly vertical", "Easy horizontal"]]},
    {"id": "pick", "type": "list", "label": "Rule of thumb",
     "items": ["Related data, money: SQL", "Huge scale, changing shapes: NoSQL", "Not sure? Start with Postgres"]}]}


def gif_table(then):
    canvas_gif("sketch-table", SQL, [
        (0.3, cap("It depends on how structured your data is. Here's the side by side.")),
        (0.6, lambda: C.show_ids(["t"])),
        (2.6, lambda: C.focus("t.1")),
        (2.6, cap("SQL keeps data in tables with a fixed shape; NoSQL stores flexible documents.")),
        (4.0, lambda: C.focus("t.2")),
        (4.0, cap("SQL is great when your data is connected, like users, orders and payments.")),
        (5.4, lambda: C.focus("t.4")),
        (5.4, cap("NoSQL spreads across many machines more easily.")),
        (6.8, lambda: C.show_ids(["pick"])),
        (8.0, lambda: C.focus("pick.3")),
        (8.0, cap("For most new apps, I'd start with Postgres.")),
        (9.4, lambda: C.unfocus()),
    ], 10.6, then)


WEB = {"title": "What happens when you open a website", "layout": "flow", "nodes": [
    {"id": "you", "label": "You", "sub": "type the address", "shape": "circle", "icon": "🧑"},
    {"id": "dns", "label": "DNS", "sub": "finds the address", "shape": "cloud", "style": "info"},
    {"id": "tls", "label": "Secure link", "sub": "TLS handshake", "icon": "🔒"},
    {"id": "lb", "label": "Load balancer", "sub": "picks a server", "shape": "round"},
    {"id": "cache", "label": "Cached?", "shape": "diamond"},
    {"id": "app", "label": "App server", "sub": "builds the page"},
    {"id": "db", "label": "Database", "sub": "your data", "shape": "db", "style": "primary"},
    {"id": "page", "label": "The page", "sub": "drawn in your browser", "shape": "doc", "style": "good"}],
    "edges": [{"from": "you", "to": "dns", "label": "where is it?"}, {"from": "dns", "to": "tls", "label": "IP"},
              {"from": "tls", "to": "lb"}, {"from": "lb", "to": "cache"}, {"from": "cache", "to": "app", "label": "no"},
              {"from": "app", "to": "db", "label": "query"}, {"from": "db", "to": "page", "label": "HTML"}]}


def gif_zoom(then):
    ids = ["you", "dns", "tls", "lb", "cache", "app", "db", "page"]
    caps = ["You type an address and press Enter.", "DNS turns the name into a number, like a phone book.",
            "Your browser and the site agree on a secure line.", "A load balancer picks a server that isn't busy.",
            "If the page is cached, you get it right away.", "Otherwise the app server builds it...",
            "...asking the database for your data.", "And the finished page appears in your browser."]
    steps = []
    for k, (i, c) in enumerate(zip(ids, caps)):
        t = 0.5 + k * 1.25
        steps.append((t, lambda i=i: (C.show_ids([i]), C.focus(i))))
        steps.append((t, cap(c)))
    steps.append((0.5 + 8 * 1.25 + 0.4, lambda: (C.unfocus(), C.show_whole())))
    steps.append((0.5 + 8 * 1.25 + 0.4, cap("Scroll to zoom, drag to look around, or see the whole picture.")))
    canvas_gif("sketch-zoom", WEB, steps, 0.5 + 8 * 1.25 + 3.2, then)


# ------------------------------------------------------------------ pointing on a (pretend) app
class FakeDoc(QWidget):
    """A pretend document editor, so the pointing demo doesn't show anyone's real screen."""
    TABS = ["Home", "Insert", "Layout", "Review", "View"]

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.menu = 0          # 0 none, 1 Layout menu, 2 Orientation submenu
        self.landscape = False
        self.resize(940, 560)

    def tab_rect(self, name):
        x = 24
        f = QFont("Segoe UI")
        f.setPixelSize(16)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(f)
        for t in self.TABS:
            w = fm.horizontalAdvance(t) + 32
            if t == name:
                return QRect(x, 46, w, 34)
            x += w + 6
        return QRect()

    def item_rect(self, name):
        lay = self.tab_rect("Layout")
        if name in ("Margins", "Orientation", "Size"):
            k = ["Margins", "Orientation", "Size"].index(name)
            return QRect(lay.left(), lay.bottom() + 6 + k * 38, 210, 36)
        if name in ("Portrait", "Landscape"):
            o = self.item_rect("Orientation")
            k = ["Portrait", "Landscape"].index(name)
            return QRect(o.right() + 6, o.top() + k * 38, 180, 36)
        return QRect()

    def global_center(self, r: QRect) -> QPointF:
        return QPointF(self.mapToGlobal(r.center()))

    def paintEvent(self, _):  # noqa: N802
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        f = QFont("Segoe UI")
        f.setPixelSize(16)
        qp.setFont(f)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(250, 250, 250))
        qp.drawRoundedRect(QRectF(self.rect()), 10, 10)
        qp.setBrush(QColor(43, 87, 154))                       # title bar
        qp.drawRoundedRect(QRectF(0, 0, self.width(), 40), 10, 10)
        qp.drawRect(QRectF(0, 20, self.width(), 20))
        qp.setPen(QColor(255, 255, 255))
        qp.drawText(QRect(16, 0, 400, 40), Qt.AlignVCenter, "Trip plan.docx - Writer")
        for i, c in enumerate(["—", "▢", "✕"]):
            qp.drawText(QRect(self.width() - 44 * (3 - i), 0, 44, 40), Qt.AlignCenter, c)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(243, 242, 241))                     # ribbon
        qp.drawRect(QRect(0, 40, self.width(), 90))
        for t in self.TABS:
            r = self.tab_rect(t)
            if t == "Layout" and self.menu:
                qp.setBrush(QColor(225, 223, 221))
                qp.drawRoundedRect(QRectF(r), 6, 6)
            qp.setPen(QColor(50, 49, 48))
            qp.drawText(r, Qt.AlignCenter, t)
            qp.setPen(Qt.NoPen)
        for k in range(9):                                     # ribbon buttons
            qp.setBrush(QColor(225, 223, 221))
            qp.drawRoundedRect(QRectF(24 + k * 58, 88, 46, 30), 5, 5)
        qp.setBrush(QColor(230, 230, 230))                     # page area
        qp.drawRect(QRect(0, 130, self.width(), self.height() - 130))
        pw, ph = (560, 380) if self.landscape else (380, 500)
        page = QRectF((self.width() - pw) / 2, 150, pw, min(ph, self.height() - 165))
        qp.setBrush(QColor(255, 255, 255))
        qp.setPen(QPen(QColor(210, 210, 210), 1))
        qp.drawRect(page)
        qp.setPen(Qt.NoPen)
        qp.setBrush(QColor(60, 60, 60))
        qp.drawRect(QRectF(page.left() + 40, page.top() + 40, page.width() * 0.45, 12))
        qp.setBrush(QColor(200, 200, 200))
        y = page.top() + 72
        while y < page.bottom() - 40:
            qp.drawRect(QRectF(page.left() + 40, y, (page.width() - 80) * (0.6 + 0.4 * ((y * 7) % 10) / 10), 7))
            y += 20
        if self.menu:
            box = QRect(self.item_rect("Margins").topLeft() - QPoint(6, 6), QPoint(self.item_rect("Size").right() + 6,
                                                                                  self.item_rect("Size").bottom() + 6))
            qp.setPen(QPen(QColor(200, 198, 196), 1))
            qp.setBrush(QColor(255, 255, 255))
            qp.drawRoundedRect(QRectF(box), 6, 6)
            qp.setPen(QColor(50, 49, 48))
            for n in ("Margins", "Orientation", "Size"):
                qp.drawText(self.item_rect(n).adjusted(14, 0, 0, 0), Qt.AlignVCenter, n + ("   ›" if n == "Orientation" else ""))
        if self.menu == 2:
            r1, r2 = self.item_rect("Portrait"), self.item_rect("Landscape")
            box = QRect(r1.topLeft() - QPoint(6, 6), r2.bottomRight() + QPoint(6, 6))
            qp.setPen(QPen(QColor(200, 198, 196), 1))
            qp.setBrush(QColor(255, 255, 255))
            qp.drawRoundedRect(QRectF(box), 6, 6)
            qp.setPen(QColor(50, 49, 48))
            for n in ("Portrait", "Landscape"):
                qp.drawText(self.item_rect(n).adjusted(14, 0, 0, 0), Qt.AlignVCenter, ("▯  " if n == "Portrait" else "▭  ") + n)


def phys(p: QPointF) -> tuple[float, float]:
    g = SCR.geometry()
    return ((p.x() - g.x()) * DPR + g.x(), (p.y() - g.y()) * DPR + g.y())


def gif_guide(then):
    doc = FakeDoc()
    g = SCR.availableGeometry()
    doc.move(g.x() + (g.width() - doc.width()) // 2, g.y() + (g.height() - doc.height()) // 2)
    doc.show()
    B = A.buddy
    region = lambda: doc.frameGeometry().adjusted(-30, -30, 260, 40)  # noqa: E731

    def layers():
        return [doc] + list(A.overlay.windows.values()) + [B.win, B.cap]

    start = QPointF(doc.mapToGlobal(QPoint(600, 330)))

    def listen():
        B.pos = QPointF(start)
        B.fly(QPointF(start), pin=True, fast=True)     # stays on the pretend app, not on your real mouse
        B.set_state("listening")

    def pulse():
        B.level = 0.5 + 0.5 * math.sin(pulse.k)
        pulse.k += 0.7
        if B.state == "listening":
            QTimer.singleShot(60, pulse)
    pulse.k = 0.0

    def point(target_rect, label, kind="point", step=1):
        c = doc.global_center(target_rect)
        if kind == "box":
            tl = phys(QPointF(doc.mapToGlobal(target_rect.topLeft())))
            br = phys(QPointF(doc.mapToGlobal(target_rect.bottomRight())))
            it = Item("box", tl[0], tl[1], br[0] - tl[0], br[1] - tl[1], label=label, step=step)
        else:
            x, y = phys(c)
            it = Item("point", x, y, label=label, step=step)
        A.overlay.show_items([it], 60, False, phys(B.pos))
        A.overlay.anchor = 0
        B.fly(QPointF(c.x() + 18, c.y() + 14), pin=True)

    def click(menu=None, landscape=None):
        def f():
            A.overlay.clear()
            if menu is not None:
                doc.menu = menu
            if landscape is not None:
                doc.landscape = landscape
            doc.update()
        return f

    rec = Recorder("guide", region, layers, 900)
    steps = [
        (0.1, lambda: setattr(A.guide, "active", True)),       # keeps the cursor shown between steps
        (0.2, listen), (0.2, pulse),
        (0.4, lambda: B.caption("🎤  \"How do I make this page landscape?\"", 2.2)),
        (2.4, lambda: B.set_state("thinking")),
        (3.2, lambda: (B.set_state("speaking"), point(doc.tab_rect("Layout"), "Layout", "box", 1))),
        (3.4, lambda: B.caption("First, click Layout at the top.", 3)),
        (5.6, click(menu=1)),
        (6.2, lambda: point(doc.item_rect("Orientation"), "Orientation", "box", 2)),
        (6.3, lambda: B.caption("Now Orientation...", 2.5)),
        (8.2, click(menu=2)),
        (8.8, lambda: point(doc.item_rect("Landscape"), "Landscape", "box", 3)),
        (8.9, lambda: B.caption("...and Landscape.", 2.5)),
        (10.8, click(menu=0, landscape=True)),
        (10.9, lambda: B.fly(QPointF(doc.mapToGlobal(QPoint(520, 300))), pin=True)),
        (11.1, lambda: B.caption("✓ Done - your page is landscape now.", 2.5)),
        (11.2, lambda: B.set_state("speaking")),
    ]
    rec.start()

    def done():
        rec.save(hold=2.5)
        A.guide.active = False
        doc.close()
        A.overlay.clear(fade=False)
        B.hide_caption()
        QTimer.singleShot(300, then)
    run_script(steps, 13.4, done)


# ------------------------------------------------------------------ stills
def stills(then):
    p = A.panel
    p.messages = []
    p.add_user("how does Kubernetes work?", True)
    p.end_answer("Kubernetes runs your app on a group of machines and keeps it the way you asked. You tell it what "
                  "you want, for example three copies of your app. The control plane writes that down, the scheduler "
                  "picks a machine for each copy, and the kubelet starts the containers.", kind="explain")
    p.add_user("how do I make this page landscape?", True)
    p.end_answer("I'll walk you through it on your screen.", kind="guide")
    p.add_step(1, "Click Layout")
    p.add_step(2, "Click Orientation")
    p.add_step(3, "Click Landscape")
    p.add_note("✓ Done - Page is now landscape")
    p.add_user("turn on dark mode", True)
    p.end_answer("Done - dark mode is on.", kind="do")
    p.resize(440, 820)
    p.show()

    def snap():
        compose(p.frameGeometry(), [p]).save(os.path.join(OUT, "chat.png"))
        p.hide()
        print("chat.png", flush=True)
        shape_stills(then)
    QTimer.singleShot(600, snap)


def shape_stills(then):
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    src = open(os.path.join(ROOT, "tests", "sketch_gallery.py"), encoding="utf-8").read()
    ns = {"__file__": os.path.join(ROOT, "tests", "sketch_gallery.py")}
    exec(src.split("out = sys.argv")[0], ns)
    todo = [("shapes", ns["SCENES"]["shapes"]), ("bars", ns["SCENES"]["bars"]), ("cycle", ns["SCENES"]["cycle"]),
            ("code", ns["SCENES"]["code"]), ("stack", ns["SCENES"]["stack"])]

    def one(i=0):
        if i >= len(todo):
            then()
            return
        name, sc = todo[i]
        C.user_geom = None
        C.open_on(SCR)
        C.set_scene(sc)
        C.show_all()

        def snap():
            compose(canvas_region(), [C]).save(os.path.join(OUT, f"sketch-{name}.png"))
            print(f"sketch-{name}.png", flush=True)
            C.close_canvas(animate=False)
            QTimer.singleShot(200, lambda: one(i + 1))
        QTimer.singleShot(3500, snap)
    one()


JOBS = [("kubernetes", gif_kubernetes), ("table", gif_table), ("zoom", gif_zoom), ("guide", gif_guide),
        ("stills", stills)]


def run(i=0):
    while i < len(JOBS) and ONLY and JOBS[i][0] != ONLY:
        i += 1
    if i >= len(JOBS):
        A.quit()
        return
    JOBS[i][1](lambda: run(i + 1))


QTimer.singleShot(800, run)
app.exec()
