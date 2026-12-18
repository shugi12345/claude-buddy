import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from claudebuddy import layout as L  # noqa: E402
from claudebuddy.protocol import Command, SentenceChunker, Speech, StreamParser, merge_speech, parse_all  # noqa: E402

K8S = {"title": "How Kubernetes works", "layout": "layers",
       "groups": [{"id": "cp", "label": "Control plane"}, {"id": "w", "label": "Worker nodes"}],
       "nodes": [{"id": "you", "label": "You", "icon": "🧑‍💻"},
                 {"id": "api", "label": "API server", "in": "cp"}, {"id": "sched", "label": "Scheduler", "in": "cp"},
                 {"id": "etcd", "label": "etcd", "sub": "the cluster's memory", "in": "cp"},
                 {"id": "n1", "label": "Node 1", "in": "w"}, {"id": "n2", "label": "Node 2", "in": "w"},
                 {"id": "pod", "label": "Pod", "sub": "your container", "in": "w"}],
       "edges": [{"id": "e1", "from": "you", "to": "api", "label": "kubectl apply"},
                 {"from": "api", "to": "etcd"}, {"from": "sched", "to": "n1", "label": "places pods"},
                 {"from": "n1", "to": "pod"}, {"from": "pod", "to": "api"}, {"from": "ghost", "to": "api"}]}


def no_overlaps(lay: L.Layout):
    rs = list(lay.nodes.items())
    for i, (a, ra) in enumerate(rs):
        for b, rb in rs[i + 1:]:
            if ra.intersects(rb):
                return f"{a} overlaps {b}"
    gs = list(lay.groups.items())
    for i, (a, ra) in enumerate(gs):
        for b, rb in gs[i + 1:]:
            if ra.intersects(rb):
                return f"group {a} overlaps {b}"
    for nid, r in lay.nodes.items():
        g = lay.info[nid].get("in")
        for gid, gr in lay.groups.items():
            inside = gr.x <= r.x and gr.y <= r.y and r.x + r.w <= gr.x + gr.w and r.y + r.h <= gr.y + gr.h
            if gid == g and not inside:
                return f"{nid} not inside its group {gid}"
            if gid != g and r.intersects(gr):
                return f"{nid} intrudes into group {gid}"
    return None


class Layouts(unittest.TestCase):
    def test_all_kinds_no_overlap(self):
        for kind in ("layers", "flow", "timeline", "compare", "grid", "hub"):
            sc = dict(K8S, layout=kind)
            lay = L.layout(sc)
            self.assertEqual(len(lay.nodes), 7, kind)
            self.assertIsNone(no_overlaps(lay), kind)
            self.assertTrue(lay.width > 0 and lay.height > 0)

    def test_cycle_and_bad_edges(self):
        lay = L.layout(K8S)
        self.assertEqual(len(lay.edges), 5)       # ghost edge dropped, cycle kept but laid out
        self.assertEqual(lay.edges[0].id, "e1")

    def test_deterministic(self):
        a, b = L.layout(K8S), L.layout(K8S)
        self.assertEqual({k: (r.x, r.y) for k, r in a.nodes.items()}, {k: (r.x, r.y) for k, r in b.nodes.items()})

    def test_ranks_flow_downward(self):
        sc = {"layout": "layers", "nodes": [{"id": c} for c in "abcd"],
              "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "c"}, {"from": "a", "to": "d"}]}
        lay = L.layout(sc)
        self.assertLess(lay.nodes["a"].y, lay.nodes["b"].y)
        self.assertLess(lay.nodes["b"].y, lay.nodes["c"].y)
        self.assertIsNone(no_overlaps(lay))

    def test_garbage(self):
        self.assertEqual(L.layout({}).nodes, {})
        lay = L.layout({"nodes": ["x", {"id": "a"}, {"id": "a"}, {"label": "B"}], "groups": [{"id": "g"}],
                        "edges": [{"from": "a", "to": "a"}], "layout": "weird"})
        self.assertEqual(set(lay.nodes), {"a", "B"})
        self.assertEqual(lay.groups, {})

    def test_many_nodes_capped(self):
        lay = L.layout({"nodes": [{"id": f"n{i}"} for i in range(40)], "layout": "grid"})
        self.assertEqual(len(lay.nodes), L.MAX_NODES)
        self.assertIsNone(no_overlaps(lay))


class Protocol(unittest.TestCase):
    STREAM = ('@mode explain\nKubernetes keeps apps running.\n@scene {"title":"K8s","nodes":[{"id":"a"},\n'
              '{"id":"b"}],"edges":[{"from":"a","to":"b"}]}\nFirst you talk to the **API**.\n@show a,b @focus a\n'
              '- a bullet line\n@bogus {"x":1}\n@point {"x":10,"y":20,"text":"Save"}\nDone.')

    def check(self, events):
        cmds = [e for e in events if isinstance(e, Command)]
        self.assertEqual([c.name for c in cmds], ["mode", "scene", "show", "focus", "point"])
        self.assertEqual(cmds[0].args, "explain")
        self.assertEqual(len(cmds[1].args["nodes"]), 2)
        self.assertEqual(cmds[2].ids(), ["a", "b"])
        self.assertEqual(cmds[4].arg("text"), "Save")
        speech = "".join(e.text for e in events if isinstance(e, Speech))
        self.assertIn("Kubernetes keeps apps running.", speech)
        self.assertIn("First you talk to the API.", speech)
        self.assertIn("a bullet line", speech)
        self.assertNotIn("@", speech)
        self.assertNotIn("-", speech.replace("\n", ""))

    def test_whole(self):
        self.check(parse_all(self.STREAM))

    def test_char_by_char(self):
        p = StreamParser()
        ev = []
        for ch in self.STREAM:
            ev += p.feed(ch)
        ev += p.flush()
        self.check(merge_speech(ev))

    def test_order_preserved(self):
        ev = parse_all("one\n@show a\ntwo")
        self.assertEqual([type(e).__name__ for e in ev], ["Speech", "Command", "Speech"])

    def test_broken_json_dropped(self):
        p = StreamParser()
        ev = p.feed('@step {"n":1, "x": \nhello\n') + p.flush()
        self.assertTrue(all(not isinstance(e, Command) or e.name != "step" or isinstance(e.args, dict) for e in ev))

    def test_speech_streams_before_newline(self):
        p = StreamParser()
        ev = p.feed("Hello there, this is")
        self.assertEqual(ev[0].text, "Hello there, this is")

    def test_hebrew(self):
        ev = parse_all("קוברנטיס מנהל אפליקציות.\n@show a")
        self.assertIn("קוברנטיס", ev[0].text)


class Chunker(unittest.TestCase):
    def test_first_fast_then_merge(self):
        c = SentenceChunker(min_len=60)
        out = c.feed("Hi. ")
        self.assertEqual(out, ["Hi."])
        out = c.feed("This is short. And another. ")
        self.assertEqual(out, [])
        out = c.feed("And now this makes it long enough to speak for sure. More")
        self.assertEqual(len(out), 1)
        self.assertEqual(c.flush(), ["More"])

    def test_decimal_not_split(self):
        c = SentenceChunker(min_len=1)
        self.assertEqual(c.feed("Version 3.5 is out. "), ["Version 3.5 is out."])

    def test_long_runon(self):
        c = SentenceChunker(min_len=60, max_len=100)
        c.first = False
        out = c.feed("word " * 40)
        self.assertTrue(out and all(len(x) <= 101 for x in out))

    def test_hebrew_sentences(self):
        c = SentenceChunker(min_len=1)
        self.assertEqual(c.feed("שלום! מה שלומך? "), ["שלום!", "מה שלומך?"])


if __name__ == "__main__":
    unittest.main()
