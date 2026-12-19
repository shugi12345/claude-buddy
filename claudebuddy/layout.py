"""Diagram layout: Claude describes WHAT (nodes, groups, edges); this decides WHERE.

Pure Python, deterministic, no overlaps by construction (things are placed in rows/columns).
Layouts: layers (top->down), flow (left->right), timeline (one row in order), compare (groups as
columns), grid, hub (one center with spokes), cycle (a loop around a circle), stack (equal-width layers
on top of each other). Groups become boxes with their members inside.

Besides plain boxes a node can be a table, a list, a bar chart or a code snippet ("type"), and boxes can
have other shapes (round, circle, diamond, database, cloud, document). Their insides are measured by the
canvas; to the layout they're just rectangles.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

MAX_NODES = 12
SHAPES = ("box", "round", "circle", "diamond", "db", "cloud", "doc")
TYPES = ("box", "table", "list", "bars", "code")
LAYOUTS = ("layers", "flow", "timeline", "compare", "grid", "hub", "cycle", "stack")
ALIASES = {"tree": "layers", "hierarchy": "layers", "steps": "flow", "pipeline": "flow", "sequence": "timeline",
           "circle": "cycle", "loop": "cycle", "layered": "stack", "table": "grid"}


def _txt(v, n: int) -> str:
    return str(v if v is not None else "").replace("\n", " ").strip()[:n]


def clean_rich(n: dict) -> dict:
    """Validate a node's type-specific content so the drawing code never has to guess."""
    t = str(n.get("type", "box") or "box").lower()
    t = {"chart": "bars", "bar": "bars", "bullets": "list", "steps": "list", "snippet": "code"}.get(t, t)
    if t not in TYPES:
        t = "box"
    n["type"] = t
    sh = str(n.get("shape", "box") or "box").lower()
    sh = {"rounded": "round", "pill": "round", "ellipse": "circle", "oval": "circle", "decision": "diamond",
          "database": "db", "cylinder": "db", "storage": "db", "document": "doc", "file": "doc"}.get(sh, sh)
    n["shape"] = sh if sh in SHAPES and t == "box" else "box"
    if t == "table":
        cols = [_txt(c, 40) for c in (n.get("cols") or n.get("columns") or [])][:6]
        rows = []
        for r in (n.get("rows") or [])[:10]:
            r = list(r.values()) if isinstance(r, dict) else (r if isinstance(r, list) else [r])
            rows.append([_txt(c, 80) for c in r])
        width = max([len(cols)] + [len(r) for r in rows] + [1])
        width = min(width, 6)
        if cols:
            cols += [""] * (width - len(cols))
        n["cols"] = cols
        n["rows"] = [(r + [""] * width)[:width] for r in rows]
        if not n["rows"] and not cols:
            n["type"] = "box"
    elif t == "list":
        n["items"] = [_txt(i, 120) for i in (n.get("items") or []) if _txt(i, 120)][:9]
        n["numbered"] = bool(n.get("numbered", False))
        if not n["items"]:
            n["type"] = "box"
    elif t == "bars":
        bars = []
        for b in (n.get("bars") or n.get("data") or [])[:9]:
            if isinstance(b, dict):
                lab, val = b.get("label", ""), b.get("value", 0)
            elif isinstance(b, (list, tuple)) and len(b) >= 2:
                lab, val = b[0], b[1]
            else:
                continue
            try:
                val = float(val)
            except (TypeError, ValueError):
                continue
            bars.append({"label": _txt(lab, 24), "value": max(0.0, val), "style": str(b.get("style", "")) if
                         isinstance(b, dict) else ""})
        n["bars"] = bars
        n["unit"] = _txt(n.get("unit", ""), 8)
        if not bars:
            n["type"] = "box"
    elif t == "code":
        lines = str(n.get("code", "") or "").replace("\t", "    ").replace("\r", "").split("\n")
        n["code_lines"] = [ln.rstrip()[:72] for ln in lines][:16]
        while n["code_lines"] and not n["code_lines"][-1].strip():
            n["code_lines"].pop()
        if not n["code_lines"]:
            n["type"] = "box"
    return n


def parts(n: dict) -> int:
    """How many revealable pieces a rich node has (table rows, list items, bars)."""
    t = n.get("type")
    if t == "table":
        return len(n.get("rows", []))
    if t == "list":
        return len(n.get("items", []))
    if t == "bars":
        return len(n.get("bars", []))
    return 0
GAP_MAIN = 96      # between ranks (room for edge labels)
GAP_CROSS = 56     # between siblings in a rank
GROUP_PAD = 22
GROUP_LABEL_H = 34


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self):
        return self.x + self.w / 2

    @property
    def cy(self):
        return self.y + self.h / 2

    def moved(self, dx, dy):
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def intersects(self, o: "Rect", pad=0.0) -> bool:
        return not (self.x + self.w + pad <= o.x or o.x + o.w + pad <= self.x or
                    self.y + self.h + pad <= o.y or o.y + o.h + pad <= self.y)


@dataclass
class EdgeGeom:
    id: str
    src: str
    dst: str
    label: str
    p1: tuple
    p2: tuple
    vertical: bool       # main direction of the curve
    style: str = "solid"
    both: bool = False
    via: tuple | None = None   # detour point when the direct route would cross another box
    loop: bool = False         # route as a C-shaped loop around the side (via = how far out it goes)
    arc: bool = False          # one smooth arc through `via` (cycle diagrams)


@dataclass
class Layout:
    nodes: dict = field(default_factory=dict)    # id -> Rect
    groups: dict = field(default_factory=dict)   # id -> Rect
    edges: list = field(default_factory=list)    # EdgeGeom
    width: float = 0
    height: float = 0
    info: dict = field(default_factory=dict)     # id -> node/group dict (labels etc.)


def default_measure(node: dict) -> tuple[float, float]:
    """Rough text size estimate (the canvas passes a real font measurer)."""
    label = str(node.get("label", node.get("id", "")))
    sub = str(node.get("sub", "") or "")
    lw = min(len(label), 22) * 12.5 + (34 if node.get("icon") else 0)
    lines = max(1, math.ceil(len(label) / 22))
    sw = min(len(sub), 30) * 8.6
    slines = math.ceil(len(sub) / 30) if sub else 0
    return max(120, max(lw, sw) + 36), 26 + lines * 28 + slines * 21


# gaps between ranks; widened per diagram so edge labels fit between the boxes (set in layout())
_GAP = {"main_h": GAP_MAIN, "main_v": GAP_MAIN, "cross": GAP_CROSS}


# ------------------------------------------------------------------ input cleanup
def normalize(scene: dict) -> dict:
    nodes, seen = [], set()
    for n in scene.get("nodes", []) or []:
        if not isinstance(n, dict):
            continue
        nid = str(n.get("id") or n.get("label") or "").strip()
        if not nid or nid in seen:
            continue
        seen.add(nid)
        n = dict(n)
        n["id"] = nid
        n["_titled"] = bool(str(n.get("label", "") or "").strip())
        n.setdefault("label", nid)
        clean_rich(n)
        nodes.append(n)
        if len(nodes) >= MAX_NODES:
            break
    groups, gseen = [], set()
    for g in scene.get("groups", []) or []:
        if isinstance(g, dict) and g.get("id") and str(g["id"]) not in seen and str(g["id"]) not in gseen:
            g = dict(g)
            g["id"] = str(g["id"])
            g.setdefault("label", g["id"])
            gseen.add(g["id"])
            groups.append(g)
    for n in nodes:
        if n.get("in") is not None and str(n["in"]) not in gseen:
            n.pop("in")
        elif n.get("in") is not None:
            n["in"] = str(n["in"])
    groups = [g for g in groups if any(n.get("in") == g["id"] for n in nodes)]
    edges, eseen = [], set()
    for i, e in enumerate(scene.get("edges", []) or []):
        if not isinstance(e, dict):
            continue
        a, b = str(e.get("from", "")), str(e.get("to", ""))
        if a not in seen or b not in seen or a == b:
            continue
        e = dict(e)
        e["id"] = str(e.get("id") or f"e{i + 1}")
        if e["id"] in eseen or e["id"] in seen:
            e["id"] = f"{e['id']}_{i}"
        eseen.add(e["id"])
        e["from"], e["to"] = a, b
        edges.append(e)
    kind = str(scene.get("layout", "layers")).lower()
    kind = ALIASES.get(kind, kind)
    if kind not in LAYOUTS:
        kind = "layers"
    return {"title": str(scene.get("title", "") or ""), "layout": kind, "nodes": nodes, "groups": groups,
            "edges": edges}


# ------------------------------------------------------------------ layered placement
def _ranks(units: list[str], links: list[tuple[str, str]]) -> dict:
    """Longest-path ranking after breaking cycles (DFS in declaration order)."""
    adj = {u: [] for u in units}
    for a, b in links:
        if b not in adj[a]:
            adj[a].append(b)
    state, keep = {}, []

    def dfs(u):
        state[u] = 1
        for v in adj[u]:
            if state.get(v) == 1:
                continue          # back edge -> ignored for ranking (cycle)
            keep.append((u, v))
            if v not in state:
                dfs(v)
        state[u] = 2

    for u in units:
        if u not in state:
            dfs(u)
    rank = {u: 0 for u in units}
    preds = {u: [] for u in units}
    for a, b in keep:
        preds[b].append(a)
    # longest path via repeated relaxation (graphs are tiny)
    for _ in range(len(units)):
        changed = False
        for b in units:
            for a in preds[b]:
                if rank[a] + 1 > rank[b]:
                    rank[b] = rank[a] + 1
                    changed = True
        if not changed:
            break
    return rank


def _order(units, rank, links):
    layers: dict[int, list[str]] = {}
    for u in units:
        layers.setdefault(rank[u], []).append(u)
    nbrs = {u: set() for u in units}
    for a, b in links:
        nbrs[a].add(b)
        nbrs[b].add(a)
    keys = sorted(layers)
    for sweep in range(4):
        seq = keys if sweep % 2 == 0 else list(reversed(keys))
        for k in seq[1:]:
            pos = {}
            for kk in keys:
                for i, u in enumerate(layers[kk]):
                    pos[u] = i
            ref = k - 1 if sweep % 2 == 0 else k + 1

            def bary(u):
                ns = [pos[v] for v in nbrs[u] if rank[v] == ref]
                return sum(ns) / len(ns) if ns else pos[u]
            layers[k].sort(key=lambda u: (bary(u), pos[u]))
    return [layers[k] for k in keys]


def _place_layers(layers, sizes, vertical: bool) -> dict:
    """layers: list of lists of unit ids. Returns id -> (x, y) top-left."""
    pos = {}
    main = 0.0
    lines = []
    for layer in layers:
        gap_c = _GAP["cross"] if vertical else GAP_CROSS
        cross_len = sum(sizes[u][0 if vertical else 1] for u in layer) + gap_c * (len(layer) - 1)
        thick = max(sizes[u][1 if vertical else 0] for u in layer)
        lines.append((layer, cross_len, thick))
    widest = max((c for _, c, _ in lines), default=0)
    for layer, cross_len, thick in lines:
        c = (widest - cross_len) / 2
        for u in layer:
            w, h = sizes[u]
            if vertical:
                pos[u] = (c, main + (thick - h) / 2)
                c += w + gap_c
            else:
                pos[u] = (main + (thick - w) / 2, c)
                c += h + GAP_CROSS
        main += thick + (_GAP["main_h"] if not vertical else _GAP["main_v"])
    return pos


def _grid(ids, sizes, cols) -> dict:
    pos = {}
    rows = [ids[i:i + cols] for i in range(0, len(ids), cols)]
    colw = [0.0] * cols
    for r in rows:
        for i, u in enumerate(r):
            colw[i] = max(colw[i], sizes[u][0])
    y = 0.0
    for r in rows:
        h = max(sizes[u][1] for u in r)
        x = 0.0
        total = sum(colw[:len(r)]) + GAP_CROSS * (len(r) - 1)
        full = sum(colw) + GAP_CROSS * (cols - 1)
        x = (full - total) / 2
        for i, u in enumerate(r):
            pos[u] = (x + (colw[i] - sizes[u][0]) / 2, y + (h - sizes[u][1]) / 2)
            x += colw[i] + GAP_CROSS
        y += h + GAP_CROSS
    return pos


def _arrange(ids, links, sizes, kind, soft=()) -> dict:
    """soft = dashed links: drawn, but they don't decide rows; a node tied only by soft links sits in
    the same row as its partner (e.g. 'scheduler watches the API server' -> beside it, not above)."""
    if not ids:
        return {}
    soft = [l for l in soft if l not in links]
    if kind in ("layers", "flow") and soft:
        solid_nodes = {u for l in links for u in l}
        if not links:
            links, soft = list(soft), []
        else:
            rank = _ranks(ids, links)
            partner_of = {}
            for u in ids:
                if u in solid_nodes:
                    continue
                partner = next((b if a == u else a for a, b in soft if u in (a, b) and
                                (b if a == u else a) in solid_nodes), None)
                if partner is not None:
                    rank[u] = rank[partner]
                    partner_of[u] = partner
            layers = _order(ids, rank, list(links) + soft)
            # helpers sit right next to their partner, alternating right / left, so dashed links stay short
            for li, layer in enumerate(layers):
                base = [u for u in layer if u not in partner_of]
                if len(base) == len(layer):
                    continue
                out = list(base)
                side = {}
                for u in layer:
                    p = partner_of.get(u)
                    if p is None or p not in out:
                        if u not in out:
                            out.append(u)
                        continue
                    s = side.get(p, 0)
                    side[p] = s + 1
                    i = out.index(p)
                    out.insert(i + 1 if s % 2 == 0 else i, u)
                layers[li] = out
            return _place_layers(layers, sizes, vertical=(kind != "flow"))
    if kind == "timeline":
        return _place_layers([[u] for u in ids], sizes, vertical=False)
    if kind == "compare":
        return _place_layers([ids], sizes, vertical=True)   # one row, top aligned-ish
    if kind == "grid" or (kind in ("layers", "flow") and not links):
        cols = min(len(ids), 3 if kind != "grid" else max(2, math.ceil(math.sqrt(len(ids)))))
        if kind == "flow" and not links:
            return _place_layers([[u] for u in ids], sizes, vertical=False)
        return _grid(ids, sizes, cols)
    if kind == "stack":
        return _place_layers([[u] for u in ids], sizes, vertical=True)
    if kind == "cycle":
        n = len(ids)
        if n <= 2:
            return _place_layers([ids], sizes, vertical=True)
        span = sum(max(sizes[u]) for u in ids) + GAP_CROSS * n
        R = max(170.0, span / (2 * math.pi))
        pos = {}
        for i, u in enumerate(ids):
            a = -math.pi / 2 + 2 * math.pi * i / n
            w, h = sizes[u]
            pos[u] = (R * 1.3 * math.cos(a) - w / 2, R * 0.9 * math.sin(a) - h / 2)
        _push_apart(pos, sizes)
        return pos
    if kind == "hub":
        deg = {u: 0 for u in ids}
        for a, b in links:
            deg[a] += 1
            deg[b] += 1
        center = max(ids, key=lambda u: (deg[u], -ids.index(u)))
        others = [u for u in ids if u != center]
        cw, ch = sizes[center]
        maxw = max((sizes[u][0] for u in others), default=0)
        maxh = max((sizes[u][1] for u in others), default=0)
        rx = cw / 2 + maxw / 2 + GAP_MAIN + 20 * max(0, len(others) - 6)
        ry = ch / 2 + maxh / 2 + GAP_MAIN * 0.8
        pos = {center: (-cw / 2, -ch / 2)}
        for i, u in enumerate(others):
            a = -math.pi / 2 + 2 * math.pi * i / max(1, len(others))
            w, h = sizes[u]
            pos[u] = (rx * math.cos(a) - w / 2, ry * math.sin(a) - h / 2)
        _push_apart(pos, sizes)
        return pos
    rank = _ranks(ids, links)
    layers = _order(ids, rank, links)
    return _place_layers(layers, sizes, vertical=(kind != "flow"))


def _push_apart(pos, sizes, iters=60):
    ids = list(pos)
    for _ in range(iters):
        moved = False
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                ra = Rect(*pos[a], *sizes[a])
                rb = Rect(*pos[b], *sizes[b])
                if ra.intersects(rb, pad=24):
                    dx, dy = rb.cx - ra.cx, rb.cy - ra.cy
                    d = math.hypot(dx, dy) or 1.0
                    step = 14
                    pos[b] = (pos[b][0] + dx / d * step, pos[b][1] + dy / d * step)
                    pos[a] = (pos[a][0] - dx / d * step, pos[a][1] - dy / d * step)
                    moved = True
        if not moved:
            break


def _clip(r: Rect, tx: float, ty: float, margin: float = 6) -> tuple:
    """Point where the segment from r's center toward (tx, ty) leaves r (plus margin)."""
    dx, dy = tx - r.cx, ty - r.cy
    if dx == 0 and dy == 0:
        return r.cx, r.cy
    sx = (r.w / 2 + margin) / abs(dx) if dx else float("inf")
    sy = (r.h / 2 + margin) / abs(dy) if dy else float("inf")
    s = min(sx, sy, 1.0)
    return r.cx + dx * s, r.cy + dy * s


def _seg_hits(p1, p2, r: Rect, pad=10) -> bool:
    for i in range(1, 20):
        x = p1[0] + (p2[0] - p1[0]) * i / 20
        y = p1[1] + (p2[1] - p1[1]) * i / 20
        if r.x - pad <= x <= r.x + r.w + pad and r.y - pad <= y <= r.y + r.h + pad:
            return True
    return False


def _detour(p1, p2, obstacles, vertical, bounds_w, bounds_h):
    """Pick a point beside the blocking boxes (side with the shorter detour), or None."""
    hits = [r for r in obstacles if _seg_hits(p1, p2, r)]
    if not hits:
        return None
    if vertical:
        left = min(r.x for r in hits) - 34
        right = max(r.x + r.w for r in hits) + 34
        my = sum(r.cy for r in hits) / len(hits)
        mx = (p1[0] + p2[0]) / 2
        x = left if abs(mx - left) <= abs(right - mx) else right
        return (x, my)
    top = min(r.y for r in hits) - 44
    bottom = max(r.y + r.h for r in hits) + 44
    mx = sum(r.cx for r in hits) / len(hits)
    my = (p1[1] + p2[1]) / 2
    y = top if abs(my - top) <= abs(bottom - my) else bottom
    return (mx, y)


# ------------------------------------------------------------------ main
def layout(scene: dict, measure=default_measure) -> Layout:
    sc = normalize(scene)
    kind = sc["layout"]
    nodes = {n["id"]: n for n in sc["nodes"]}
    out = Layout()
    out.info.update(nodes)
    out.info.update({g["id"]: g for g in sc["groups"]})
    if not nodes:
        return out
    node_size = {nid: measure(n) for nid, n in nodes.items()}
    if kind == "stack":                       # equal-width layers, like a tech stack or the OSI model
        top = [nid for nid in nodes if not nodes[nid].get("in")]
        wmax = max((node_size[n][0] for n in top), default=0)
        for nid in top:
            node_size[nid] = (max(wmax, 420.0), node_size[nid][1])
    longest = max((len(str(e.get("label", "") or "")) for e in sc["edges"]), default=0)
    _GAP["main_h"] = max(GAP_MAIN, longest * 8.5 + 56)        # label sits on a horizontal edge
    _GAP["main_v"] = GAP_MAIN + (10 if longest else 0)
    if kind == "stack" and not sc["edges"]:
        _GAP["main_v"] = 22
    _GAP["cross"] = max(GAP_CROSS, min(longest, 16) * 7.5 + 30) if longest else GAP_CROSS
    unit_of = {nid: (n.get("in") or nid) for nid, n in nodes.items()}

    # 1) inner layout of each group
    unit_size, inner = {}, {}
    for g in sc["groups"]:
        members = [nid for nid in nodes if nodes[nid].get("in") == g["id"]]
        mlinks = [(e["from"], e["to"]) for e in sc["edges"]
                  if e["from"] in members and e["to"] in members and e.get("style") != "dashed"]
        msoft = [(e["from"], e["to"]) for e in sc["edges"]
                 if e["from"] in members and e["to"] in members and e.get("style") == "dashed"]
        if kind == "compare":
            ikind = "timeline_v"
        elif kind == "flow":
            ikind = "flow" if (mlinks or msoft) else "column"
        else:
            ikind = "layers" if (mlinks or msoft) else "row"
        if ikind == "timeline_v" or ikind == "column":
            p = _place_layers([[m] for m in members], node_size, vertical=True)
        elif ikind == "row":
            p = _grid(members, node_size, min(3, len(members)))
        else:
            p = _arrange(members, mlinks, node_size, ikind, msoft)
        minx = min(x for x, _ in p.values())
        miny = min(y for _, y in p.values())
        p = {m: (x - minx, y - miny) for m, (x, y) in p.items()}
        w = max(x + node_size[m][0] for m, (x, y) in p.items())
        h = max(y + node_size[m][1] for m, (x, y) in p.items())
        lbl_w = len(str(g.get("label", ""))) * 10 + 2 * GROUP_PAD
        gw = max(w + 2 * GROUP_PAD, lbl_w)
        offx = (gw - w) / 2
        inner[g["id"]] = {m: (x + offx, y + GROUP_PAD + GROUP_LABEL_H) for m, (x, y) in p.items()}
        unit_size[g["id"]] = (gw, h + 2 * GROUP_PAD + GROUP_LABEL_H)
    units = []
    for nid in nodes:
        u = unit_of[nid]
        if u not in units:
            units.append(u)
    for u in units:
        if u in nodes:
            unit_size[u] = node_size[u]
    ulinks, usoft = [], []
    for e in sc["edges"]:
        a, b = unit_of[e["from"]], unit_of[e["to"]]
        lst = usoft if e.get("style") == "dashed" else ulinks
        if a != b and (a, b) not in lst:
            lst.append((a, b))

    # 2) outer layout of units
    pos = _arrange(units, ulinks, unit_size, kind, usoft)
    minx = min(x for x, _ in pos.values())
    miny = min(y for _, y in pos.values())
    for u, (x, y) in pos.items():
        x, y = x - minx, y - miny
        w, h = unit_size[u]
        if u in inner:
            out.groups[u] = Rect(x, y, w, h)
            for m, (mx, my) in inner[u].items():
                out.nodes[m] = Rect(x + mx, y + my, *node_size[m])
        else:
            out.nodes[u] = Rect(x, y, w, h)
    out.width = max(r.x + r.w for r in list(out.nodes.values()) + list(out.groups.values()))
    out.height = max(r.y + r.h for r in list(out.nodes.values()) + list(out.groups.values()))

    # 3) edges
    vertical_main = kind not in ("flow", "timeline")
    for e in sc["edges"]:
        ra, rb = out.nodes[e["from"]], out.nodes[e["to"]]
        p1 = _clip(ra, rb.cx, rb.cy)
        p2 = _clip(rb, ra.cx, ra.cy)
        dy_, dx_ = abs(rb.cy - ra.cy), abs(rb.cx - ra.cx)
        radial = kind in ("hub", "cycle")
        vert = dy_ > dx_ if radial else (vertical_main if (dy_ > ra.h / 2 if vertical_main else dx_ > ra.w / 2) else not vertical_main)
        others = [r for nid, r in out.nodes.items() if nid not in (e["from"], e["to"])]
        via = _detour(p1, p2, others, vert, out.width, out.height) if not radial else None
        loop = False
        if kind == "cycle":                   # bow each arrow outward, so the loop reads as a circle
            cx, cy = out.width / 2, out.height / 2
            mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
            d = math.hypot(mx - cx, my - cy) or 1.0
            bow = 0.22 * math.hypot(rb.cx - ra.cx, rb.cy - ra.cy)
            via = (mx + (mx - cx) / d * bow, my + (my - cy) / d * bow)
        backward = (rb.cy < ra.cy - 1) if vert else (rb.cx < ra.cx - 1)
        if kind == "cycle":
            p1 = _clip(ra, via[0], via[1])
            p2 = _clip(rb, via[0], via[1])
        elif via and not backward:
            p1 = _clip(ra, via[0], via[1]) if not vert else _clip(ra, ra.cx, rb.cy)
            p2 = _clip(rb, via[0], via[1]) if not vert else _clip(rb, rb.cx, ra.cy)
        elif via:
            hits = [r for r in others if _seg_hits(p1, p2, r)] or others
            if vert:
                # C-shaped loop around the left/right side: leave and enter boxes from that side
                left = via[0] < (ra.cx + rb.cx) / 2
                edge_x = (min(r.x for r in hits + [ra, rb]) if left else max(r.x + r.w for r in hits + [ra, rb]))
                out_x = edge_x + (-1 if left else 1) * 60
                p1 = (ra.x - 6, ra.cy) if left else (ra.x + ra.w + 6, ra.cy)
                p2 = (rb.x - 6, rb.cy) if left else (rb.x + rb.w + 6, rb.cy)
                via = (out_x, (ra.cy + rb.cy) / 2)
            else:
                top = via[1] < (ra.cy + rb.cy) / 2
                edge_y = (min(r.y for r in hits + [ra, rb]) if top else max(r.y + r.h for r in hits + [ra, rb]))
                out_y = edge_y + (-1 if top else 1) * 56
                p1 = (ra.cx, ra.y - 6) if top else (ra.cx, ra.y + ra.h + 6)
                p2 = (rb.cx, rb.y - 6) if top else (rb.cx, rb.y + rb.h + 6)
                via = ((ra.cx + rb.cx) / 2, out_y)
            loop = True
        out.edges.append(EdgeGeom(e["id"], e["from"], e["to"], str(e.get("label", "") or ""), p1, p2, vert,
                                  str(e.get("style", "solid")), str(e.get("dir", "")) == "both", via, loop,
                                  kind == "cycle"))
    _fit_loops(out)
    out.info.update({e["id"]: e for e in sc["edges"]})
    out.info["__title__"] = sc["title"]
    return out


def _fit_loops(out: Layout):
    """Loops can swing outside the boxes: shift everything so they stay inside the drawing area."""
    xs = [e.via[0] for e in out.edges if e.loop] + [0.0]
    ys = [e.via[1] for e in out.edges if e.loop] + [0.0]
    dx, dy = max(0.0, -min(xs) + 16), max(0.0, -min(ys) + 16)
    if dx or dy:
        for d in (out.nodes, out.groups):
            for k, r in d.items():
                d[k] = r.moved(dx, dy)
        for e in out.edges:
            e.p1 = (e.p1[0] + dx, e.p1[1] + dy)
            e.p2 = (e.p2[0] + dx, e.p2[1] + dy)
            if e.via:
                e.via = (e.via[0] + dx, e.via[1] + dy)
    out.width = max([out.width + dx] + [e.via[0] + 16 for e in out.edges if e.loop])
    out.height = max([out.height + dy] + [e.via[1] + 16 for e in out.edges if e.loop])
