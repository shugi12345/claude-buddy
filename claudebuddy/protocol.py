"""Streaming parser for Claude's reply: spoken text interleaved with `@command {json}` lines.

Feed it text chunks as they stream in; it yields events in order:
  Speech(text)            - spoken text, emitted as soon as it arrives (not only at line ends)
  Command(name, args)     - args is a dict (JSON) or a str (e.g. "@show a,b")
Robust to half-received lines, multi-line JSON, broken JSON, markdown noise.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

KNOWN = {"mode", "do", "point", "scene", "show", "focus", "note", "plan", "step", "done", "ask", "clear", "unfocus"}
_CMD_START = re.compile(r"(?:^|\s)@([a-z_]+)\b", re.I)


@dataclass
class Speech:
    text: str


@dataclass
class Command:
    name: str
    args: dict | str = field(default_factory=dict)

    def arg(self, key, default=None):
        return self.args.get(key, default) if isinstance(self.args, dict) else default

    def ids(self) -> list[str]:
        """For @show/@focus: ids from 'a,b c' strings or {"ids":[..]} / {"id":..}."""
        a = self.args
        if isinstance(a, dict):
            v = a.get("ids", a.get("id", []))
            a = v if isinstance(v, str) else ",".join(map(str, v))
        return [s for s in re.split(r"[,\s]+", a or "") if s]


def loads_lenient(s: str):
    s = s.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    for cand in (s, re.sub(r",\s*([\]}])", r"\1", s)):
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            continue
    return None


def _balanced(s: str) -> bool:
    depth, in_str, esc = 0, False, False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
    return depth <= 0 and not in_str


MD_LINE = re.compile(r"^\s*(?:#{1,6}\s+|[-*•]\s+|>\s*|\d+[.)]\s+)")


def clean_speech(text: str) -> str:
    """Remove markdown that would be read aloud literally."""
    t = text.replace("*", "").replace("__", "").replace("`", "")
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    return t


class StreamParser:
    def __init__(self):
        self.line = ""          # current (incomplete) line
        self.mode: str | None = None   # None = undecided, "speech", "cmd"
        self.pending_cmd = ""   # command text accumulated across lines (multi-line JSON)
        self.errors: list[str] = []

    def feed(self, chunk: str) -> list:
        out: list = []
        for ch in chunk:
            if ch == "\n":
                self._end_line(out)
                continue
            self.line += ch
            if self.mode is None and not self.pending_cmd:
                stripped = self.line.lstrip()
                if not stripped:
                    continue
                if stripped[0] == "@":
                    self.mode = "cmd"
                elif MD_LINE.match(self.line) and not re.match(r"^\s*\d+[.)]\s*$", self.line):
                    # markdown prefix (bullet/heading): drop it, speak the rest
                    self.line = MD_LINE.sub("", self.line)
                    self.mode = "speech" if self.line.strip() else None
                elif re.match(r"^\s*(?:#|[-*•>]|\d+[.)]?)$", self.line):
                    continue   # wait: might become a markdown prefix
                else:
                    self.mode = "speech"
            if self.mode == "speech" and self.line:
                out.append(Speech(self.line))
                self.line = ""
        return [Speech(clean_speech(e.text)) if isinstance(e, Speech) else e for e in merge_speech(out)]

    def flush(self) -> list:
        out: list = []
        if self.line or self.pending_cmd:
            self._end_line(out, final=True)
        return out

    def _end_line(self, out: list, final: bool = False):
        line, mode = self.line, self.mode
        self.line, self.mode = "", None
        if self.pending_cmd:
            self.pending_cmd += "\n" + line
            if _balanced(self.pending_cmd) or final or len(self.pending_cmd) > 40000:
                self._emit_cmds(self.pending_cmd, out)
                self.pending_cmd = ""
            return
        if mode == "cmd":
            text = line.strip()
            m = re.match(r"@[a-z_]+\s*(\{.*)$", text, re.I | re.S)
            if m and not _balanced(m.group(1)) and not final:
                self.pending_cmd = text
                return
            self._emit_cmds(text, out)
        elif mode == "speech":
            out.append(Speech("\n"))
        elif line.strip():
            # undecided leftovers (e.g. a lone "1.") - speak them
            out.append(Speech(clean_speech(line) + "\n"))
        else:
            out.append(Speech("\n"))

    def _emit_cmds(self, text: str, out: list):
        """A line may hold several commands: '@show a,b @focus a'."""
        text = text.strip()
        i = 0
        while i < len(text):
            m = re.compile(r"@([a-z_]+)\s*", re.I).match(text, i)
            if not m:
                break
            name = m.group(1).lower()
            j = m.end()
            if j < len(text) and text[j] in "{[":
                # JSON arg: find its balanced end
                end = self._json_end(text, j)
                raw = text[j:end]
                args = loads_lenient(raw)
                if args is None:
                    self.errors.append(f"bad json for @{name}: {raw[:120]}")
                    i = end
                    continue
                if isinstance(args, list):
                    args = {"items": args}
                i = end
            else:
                nxt = _CMD_START.search(text, j)
                end = nxt.start() if nxt else len(text)
                args = text[j:end].strip()
                i = end
            if name in KNOWN:
                out.append(Command(name, args))
            else:
                self.errors.append(f"unknown command @{name}")
            while i < len(text) and text[i].isspace():
                i += 1

    @staticmethod
    def _json_end(text: str, start: int) -> int:
        depth, in_str, esc = 0, False, False
        for k in range(start, len(text)):
            ch = text[k]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return k + 1
        return len(text)


def parse_all(text: str) -> list:
    p = StreamParser()
    ev = p.feed(text) + p.flush()
    return merge_speech(ev)


def merge_speech(events: list) -> list:
    out: list = []
    for e in events:
        if isinstance(e, Speech) and out and isinstance(out[-1], Speech):
            out[-1] = Speech(out[-1].text + e.text)
        else:
            out.append(e)
    return out


# ---------------------------------------------------------------- sentence chunking for TTS
_SENT_END = re.compile(r"([.!?…;:]+[\"')\]]*)(\s+)|(\n+)")
# The online voice computes a whole chunk before it sends any sound, so a long first sentence is spoken from its
# first clause: at punctuation, or (no punctuation around) before a word that starts a new clause.
_CLAUSE = re.compile(r"[,،]\s+|\s[-–—]\s+|—")
_CONJ = re.compile(r"\s+(?=(?:and|but|because|so|which|where|when|while|then|if|unless|"
                   r"אבל|כי|כדי|ואז|כאשר|כש\w+|אם|וגם|אלא)\s)", re.I)
CLAUSE_MIN, CLAUSE_MAX = 18, 70     # where a first clause may end
CLAUSE_REST = 20                    # don't leave just a word or two of the sentence for the next chunk
CONJ_AFTER = 95                     # sentences longer than this may also break before a conjunction


class SentenceChunker:
    """Turns streamed text into speakable chunks. First chunk ASAP, the second soon after it (there is only a
    short first chunk to hide its synthesis behind), later ones >= min_len chars."""

    def __init__(self, min_len: int = 60, max_len: int = 220):
        self.buf = ""
        self.min_len = min_len
        self.max_len = max_len
        self.first = True
        self.count = 0
        self.soft = False       # first chunk was cut before a conjunction: read it as "to be continued"

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            piece, self.buf = self.buf[:cut], self.buf[cut:]
            if piece.strip():
                out.append(piece.strip())
                self.first = False
                self.count += 1
        return out

    def flush(self) -> list[str]:
        piece, self.buf = self.buf.strip(), ""
        if piece:
            self.first = False
            self.count += 1
            return [piece]
        return []

    def _find_cut(self):
        need = 1 if self.first else min(self.min_len, 30) if self.count == 1 else self.min_len
        best = None
        for m in _SENT_END.finditer(self.buf):
            end = m.end()
            # don't split decimals like 3.5 or versions (the regex needs whitespace after, so mostly safe)
            if end >= need or m.group(3):
                if m.group(3) and not self.buf[:end].strip():
                    continue
                if end < need and m.group(3) and len(self.buf[:end].strip()) < 12 and not self.first:
                    continue   # tiny line: merge with following text
                best = end
                break
        if self.first:
            clause = self._first_clause(best)
            if clause is not None:
                return clause
        if best is None and len(self.buf) > self.max_len:
            # very long run-on: cut at a comma or space
            k = max(self.buf.rfind(", ", 0, self.max_len), self.buf.rfind(" ", 0, self.max_len))
            best = k + 1 if k > 20 else self.max_len
        return best

    def _first_clause(self, sent_end: int | None):
        """Where to cut a long first sentence, or None. Only looks at text up to the cut + CLAUSE_REST, so the
        answer doesn't depend on how the text was split while streaming."""
        buf, limit = self.buf, len(self.buf) if sent_end is None else sent_end
        for m in _CLAUSE.finditer(buf, 0, limit):
            if m.end() > CLAUSE_MAX:
                break
            if m.end() >= CLAUSE_MIN and limit - m.end() > CLAUSE_REST:
                return m.end()
        if limit > CONJ_AFTER:
            for m in _CONJ.finditer(buf, 0, limit):
                if m.start() > CLAUSE_MAX:
                    break
                if m.start() >= CLAUSE_MIN + 6:
                    self.soft = True
                    return m.end()
        return None
