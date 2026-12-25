"""buddy-pc: a tiny MCP (stdio JSON-RPC) server that lets the hands agent see and act on the PC.

Started by the Claude Code CLI (see hands.py). Talks back to the Buddy app over a local pipe for:
gate (paused/stopped?), target (fly the cursor there / status text), confirm (risky action -> ask the
user), ask (question to the user). If the app isn't reachable (tests), it runs headless.

Everything returned is compact text; screenshots only when asked.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import logging
import os
import sys
import threading
import time
import traceback

IS_WIN = sys.platform == "win32"
if IS_WIN:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from claudebuddy import safety  # noqa: E402
from claudebuddy.config import APP_DIR  # noqa: E402

if IS_WIN:
    from claudebuddy import executor as ex  # noqa: E402
    from claudebuddy.uia_tree import Tree, is_timeout, window_rect  # noqa: E402
else:
    from claudebuddy import executor_linux as ex  # noqa: E402
    from claudebuddy.atspi_tree import Tree, window_rect  # noqa: E402

    def is_timeout(e):
        return False

os.makedirs(APP_DIR, exist_ok=True)
logging.basicConfig(filename=os.path.join(APP_DIR, "pcserver.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
log = logging.getLogger("pcserver")
OWN_PIDS = tuple(int(p) for p in os.environ.get("BUDDY_PIDS", "").split(",") if p.strip().isdigit())

# ------------------------------------------------------------------ link to the app
_conn = None


def app_call(msg: dict, timeout: float = 5.0) -> dict:
    """Request/response with the Buddy app. Headless fallback for tests."""
    global _conn
    addr = os.environ.get("BUDDY_IPC")
    if not addr:
        return _headless(msg)
    try:
        if _conn is None:
            from multiprocessing.connection import Client
            _conn = Client(addr, authkey=bytes.fromhex(os.environ.get("BUDDY_IPC_KEY", "")))
        _conn.send(msg)
        if _conn.poll(timeout):
            return _conn.recv()
        return {"timeout": True}
    except Exception as e:  # noqa: BLE001
        log.warning("app link failed: %s", e)
        _conn = None
        return _headless(msg)


def _headless(msg: dict) -> dict:
    op = msg.get("op")
    if op == "confirm":
        return {"answer": os.environ.get("BUDDY_AUTO_CONFIRM", "no")}
    if op == "ask":
        return {"answer": os.environ.get("BUDDY_AUTO_ANSWER", "")}
    return {"state": "run"}


# ------------------------------------------------------------------ state
tree = Tree()
last_shot = {"left": 0, "top": 0, "scale": 1.0, "w": 0, "h": 0}


class Stop(Exception):
    pass


def gate():
    r = app_call({"op": "gate"}, 2.0)
    st = r.get("state", "run")
    if st == "paused":
        raise Stop("PAUSED: the user took over the mouse/keyboard. Stop here and reply with one short "
                   "sentence; you'll get a message when they say continue.")
    if st == "stop":
        raise Stop("STOPPED: the user cancelled the task. Do not do anything else; reply with a few words.")


def show_target(x, y, label, action):
    app_call({"op": "target", "x": x, "y": y, "label": label, "action": action}, 0.5)


def confirm(what: str) -> bool:
    r = app_call({"op": "confirm", "text": what}, float(os.environ.get("BUDDY_CONFIRM_TIMEOUT", "35")))
    ans = str(r.get("answer", "no")).lower()
    safety.log_action("confirm", {"what": what, "answer": ans})
    return ans in ("yes", "y", "true", "ok")


# ------------------------------------------------------------------ tools
def t_look(args):
    win = args.get("window")
    hwnd = None
    if win:
        hwnd = ex.find_window(win, OWN_PIDS)
        if not hwnd:
            return f'no open window matches "{win}"'
        if not IS_WIN:
            ex.focus_window(hwnd)
            time.sleep(0.15)
        elif ex.foreground() != hwnd:
            minimized = ctypes.windll.user32.IsIconic(hwnd)
            ex.focus_window(hwnd)
            time.sleep(0.05)
            if minimized:                       # it has to draw itself again first
                ex.wait_settle(max_s=0.6)
    return tree.look(hwnd, OWN_PIDS)


def t_find(args):
    return tree.find(str(args.get("text", "")))


def t_read(args):
    n = tree.get(str(args.get("id", "")))
    limit = int(args.get("max_chars", 3000))
    if not n:
        return "unknown id - look first"
    txt = tree.read_text(n, limit) or n.name
    if n.password:
        return "(password field - not readable)"
    return txt[:limit] + (" …(cut)" if len(txt) > limit else "")


def t_screenshot(args):
    from PIL import Image

    from claudebuddy import screen
    region = args.get("region", "window")
    max_edge = min(1280, int(args.get("max_edge", 1024)))
    fg = ex.foreground()
    if region == "screen" or not fg or not (IS_WIN or ex.coords_reliable()):
        img, (bl, bt) = screen.grab_all()
        box = {"left": bl, "top": bt}
    else:
        l, t, r, b = window_rect(fg)
        box = {"left": l, "top": t}
        img = screen.grab_rect(l, t, max(10, r - l), max(10, b - t))
    sc = min(1.0, max_edge / max(img.size))
    if sc < 1:
        img = img.resize((int(img.width * sc), int(img.height * sc)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    last_shot.update(left=box["left"], top=box["top"], scale=sc, w=img.width, h=img.height)
    return [{"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"},
            {"type": "text", "text": f"{img.width}x{img.height} px. To click something with no id, use "
                                     f"act [{{\"click_xy\":[x,y]}}] in these pixels."}]


def t_open(args):
    gate()
    return ex.open_target(str(args.get("target", "")), OWN_PIDS) + "\n" + _after(1.5)


def t_ask(args):
    q = str(args.get("question", ""))
    r = app_call({"op": "ask", "question": q}, 60)
    a = r.get("answer", "")
    return f'user said: "{a}"' if a else "no answer from the user"


def _node(ref, step_i):
    n = tree.get(str(ref))
    if not n:
        raise ex.ActError(f"step {step_i}: no element {ref} (look again; ids come from the latest look)")
    return n


def _after(max_wait=3.0, settled=False) -> str:
    if not settled:
        ex.wait_settle(max_s=max_wait)
    try:
        return tree.changes(OWN_PIDS)
    except Exception as e:  # noqa: BLE001 - what was done must still be reported
        if is_timeout(e):
            return str(e)
        raise


def t_act(args):
    steps = args.get("steps") or []
    if isinstance(steps, dict):
        steps = [steps]
    done = []
    settled = False
    t0 = time.perf_counter()
    prev = None
    for i, st in enumerate(steps, 1):
        try:
            gate()
            if prev is not None and "type" in st and any(k in prev for k in ("click", "key", "open", "double",
                                                                               "select", "focus")):
                ex.wait_settle(min_s=0.12, max_s=1.2)   # let a new tab/field/dialog appear before typing
            done.append(_do_step(i, st))
            prev = st
            settled = st.get("wait") == "settle" and len(st) == 1
        except Stop as s:
            return "\n".join(done + [str(s)])
        except ex.ActError as e:
            settled = False
            done.append(f"{i}. FAILED: {e}")
            safety.log_action("fail", {"step": st, "error": str(e)})
            break
        except Exception as e:  # noqa: BLE001
            settled = False
            log.error("step failed: %s", traceback.format_exc())
            done.append(f"{i}. FAILED: {e.__class__.__name__}: {e}")
            break
    took = time.perf_counter() - t0
    changes = _after(settled=settled)           # (a final "settle" step already waited)
    log.info("act %d steps in %.2fs", len(steps), took)
    return "\n".join(done) + "\n--- now:\n" + changes


def _do_step(i, st: dict) -> str:
    risky = bool(st.get("risky"))
    if "click" in st or "double" in st or "right_click" in st or "hover" in st:
        ref = st.get("click") or st.get("double") or st.get("right_click") or st.get("hover")
        n = _node(ref, i)
        lvl, why = safety.ui_risk(n.role, n.name, risky)
        if lvl == "never":
            raise ex.ActError(why)
        x, y = n.center
        show_target(x, y, n.name[:40], "click")
        if lvl == "ask" and not confirm(why):
            raise ex.ActError(f"the user said no to: {why}. Don't try another way; tell them it's not done.")
        if "hover" in st:
            ex.mouse_move(x, y)
            return f"{i}. hovered {ref}"
        how = ex.click_element(n, "right" if "right_click" in st else "left", "double" in st)
        safety.log_action("click", {"id": ref, "name": n.name[:80], "how": how})
        return f"{i}. {how} {ref}"
    if "click_xy" in st:
        x, y = st["click_xy"]
        s = last_shot
        if not s["w"]:
            raise ex.ActError("click_xy needs a screenshot first")
        px, py = s["left"] + x / s["scale"], s["top"] + y / s["scale"]
        show_target(px, py, st.get("label", ""), "click")
        if risky and not confirm(st.get("label") or "click there"):
            raise ex.ActError("the user said no")
        ex.mouse_click(px, py, "right" if st.get("button") == "right" else "left", bool(st.get("double_click")))
        safety.log_action("click_xy", {"x": px, "y": py, "label": st.get("label", "")})
        return f"{i}. clicked at {x},{y}"
    if "type" in st:
        text = str(st["type"])
        ref = st.get("into")
        if ref:
            n = _node(ref, i)
            lvl, why = safety.field_risk(n.name, n.password)
            if lvl == "never":
                raise ex.ActError(why)
            show_target(*n.center, n.name[:40], "type")
            how = ex.set_text(n, text, replace=bool(st.get("replace", False)))
        else:
            ok_field, fname, pw = _wait_text_focus(1.5)
            if pw or safety.field_risk(fname, False)[0] == "never":
                raise ex.ActError("the focused field is a password / payment / ID field - ask the user to type it")
            before = _focused_text() if ok_field else ""
            ex.type_text(text)
            how = "typed" if ok_field else "typed (no text field had focus - check it landed)"
            if ok_field:
                tail = text.replace("\r", "").strip().split("\n")[-1][-20:]
                end = time.monotonic() + 0.15
                while True:                             # until the text shows up in the field
                    time.sleep(0.02)
                    after = _focused_text()
                    if after is None or not tail or tail in after.replace("\r", "\n") or time.monotonic() > end:
                        break
                if after is not None and tail and tail not in after.replace("\r", "\n") and after != before:
                    how = f"typed, but the field now ends with: {after[-80:]!r} - fix it if wrong"
        safety.log_action("type", {"into": ref or "focus", "chars": len(text)})
        return f"{i}. {how} {len(text)} chars" + (f" into {ref}" if ref else "")
    if "key" in st:
        combo = str(st["key"]).lower()
        if risky or (combo in ("enter", "ctrl+enter") and _focus_is_message()):
            if not confirm(f"press {combo} (this may send it)"):
                raise ex.ActError("the user said no")
        ex.press_keys(combo)
        safety.log_action("key", {"key": combo})
        return f"{i}. pressed {combo}"
    if "scroll" in st:
        n = _node(st["on"], i) if st.get("on") else None
        return f"{i}. " + ex.scroll_element(n, str(st["scroll"]), int(st.get("amount", 5)))
    if "drag" in st:
        a, b = st["drag"]
        na, nb = _node(a, i), _node(b, i)
        show_target(*na.center, na.name[:30], "drag")
        if risky and not confirm(f"drag {na.name[:30]} to {nb.name[:30]}"):
            raise ex.ActError("the user said no")
        ex.mouse_drag(*na.center, *nb.center)
        return f"{i}. dragged {a} to {b}"
    if "focus" in st:
        h = ex.find_window(str(st["focus"]), OWN_PIDS)
        if not h:
            raise ex.ActError(f'no window matches "{st["focus"]}"')
        if ex.is_elevated_window(h):
            raise ex.ActError("that window runs as administrator; Buddy can't press things in it. "
                              "Ask the user to do this step.")
        if not ex.focus_window(h):
            raise ex.ActError("Windows wouldn't bring that window to the front")
        return f"{i}. focused \"{st['focus']}\""
    if "open" in st:
        return f"{i}. " + ex.open_target(str(st["open"]), OWN_PIDS)
    if "select" in st:
        n = _node(st["select"], i)
        opt = str(st.get("option", ""))
        ex.click_element(n)
        _wait_expanded(n)
        nid, end = "", time.monotonic() + 1.2
        while not nid:                          # the list can take a moment to fill
            hit = tree.find(opt, limit=1)
            nid = hit.split(" ", 1)[0] if hit.startswith("e") else ""
            if not nid and time.monotonic() > end:
                break
            if not nid:
                time.sleep(0.1)
        if not nid:
            raise ex.ActError(f'option "{opt}" not found after opening {st["select"]}')
        ex.click_element(tree.get(nid), prefer="pattern")
        if IS_WIN and _is_expanded(n) and not ex.wait_until(lambda: not _is_expanded(n), 0.25):
            ex.click_element(tree.get(nid))     # some apps only highlight it and keep the list open: click it
            ex.wait_until(lambda: not _is_expanded(n), 0.4)
        return f"{i}. chose \"{opt}\""
    if "wait" in st:
        w = st["wait"]
        if isinstance(w, (int, float)):
            time.sleep(min(10.0, float(w)))
            return f"{i}. waited {w}s"
        if isinstance(w, dict) and w.get("text"):
            end = time.monotonic() + float(w.get("timeout", 8))
            while time.monotonic() < end:
                if not tree.find(str(w["text"]), limit=1).startswith("nothing"):
                    return f'{i}. "{w["text"]}" appeared'
                time.sleep(0.12)
            raise ex.ActError(f'"{w["text"]}" did not appear')
        took = ex.wait_settle(max_s=5)
        return f"{i}. settled after {took:.1f}s"
    raise ex.ActError(f"step {i}: unknown step {json.dumps(st)[:80]}")


def _is_expanded(n) -> bool:
    from claudebuddy.uia_tree import _uia
    try:
        return n.elem.GetCurrentPropertyValue(_uia()[1].UIA_ExpandCollapseExpandCollapseStatePropertyId) == 1
    except Exception:  # noqa: BLE001
        return False


def _wait_expanded(n):
    """After clicking a drop-down: go on once it says it's open, else after 0.25 s."""
    if not IS_WIN:
        time.sleep(0.25)
        return
    time.sleep(0.1)
    ex.wait_until(lambda: _is_expanded(n), 0.15)


def _focused():
    if not IS_WIN:
        return tree.focused(), None
    from claudebuddy.uia_tree import _uia
    ia, m = _uia()
    try:
        return ia.GetFocusedElement(), m
    except Exception as e:  # noqa: BLE001
        if is_timeout(e):
            raise
        return None, m


BUSY_EXTRA_S = 6.0          # an app that is still busy after a click gets this much longer


def _wait_text_focus(max_s: float):
    """Wait until keyboard focus is in something that takes text. -> (ok, name, is_password)
    If the app doesn't answer we can't rule out a password field, so nothing may be typed."""
    end = time.monotonic() + max_s
    term_since = 0.0                    # focus is in a terminal: it takes text but isn't a "field"
    while True:
        busy = term = False
        try:
            el, m = _focused()
        except Exception:  # noqa: BLE001 - only a timeout gets here
            el, m, busy = None, None, True
        if el is not None and not IS_WIN:
            if el.editable or el.password:
                return True, el.name, el.password
        elif el is not None:
            try:
                ct = el.CurrentControlType
                pw = bool(el.CurrentIsPassword)
                name = el.CurrentName or ""
                if ct in (50004, 50030) or (ct == 50033 and el.GetCurrentPattern(m.UIA_ValuePatternId)):
                    return True, name, pw
                term = ct == 50020 and not pw and bool(el.GetCurrentPattern(m.UIA_TextPatternId))
            except Exception as e:  # noqa: BLE001
                busy = is_timeout(e)
        now = time.monotonic()
        if busy and now > end + BUSY_EXTRA_S:
            raise ex.ActError("the app isn't responding, so I can't tell where the text would go - try again "
                              "in a moment")
        term_since = (term_since or now) if term else 0.0
        if now > end and not busy or term and now - term_since > 0.5:
            return False, "", False
        time.sleep(0.03)


def _focused_text():
    try:
        el, m = _focused()
    except Exception:  # noqa: BLE001 - the app doesn't answer
        return None
    if el is None:
        return None
    if not IS_WIN:
        return tree.read_text(el, 20000) if el.editable else None
    try:
        pat = el.GetCurrentPattern(m.UIA_TextPatternId)
        if pat:
            return pat.QueryInterface(m.IUIAutomationTextPattern).DocumentRange.GetText(20000)
        pat = el.GetCurrentPattern(m.UIA_ValuePatternId)
        if pat:
            return pat.QueryInterface(m.IUIAutomationValuePattern).CurrentValue
    except Exception:  # noqa: BLE001
        return None
    return None


def _focus_is_message() -> bool:
    fid = tree.focus_id
    n = tree.get(fid) if fid else None
    name = (n.name if n else "") + " " + (ex.window_title(ex.foreground()) or "")
    return any(w in name.lower() for w in ("message", "reply", "chat", "comment", "tweet", "post", "whatsapp",
                                           "telegram", "discord", "slack", "teams", "mail", "הודעה"))


TOOLS = {
    "look": (t_look, "See the active window as a compact list of elements with ids (e12). Optional "
                     "window: title or app name to switch to first. Cheap; prefer it over screenshot.",
             {"window": {"type": "string"}}),
    "find": (t_find, "Search the active window (incl. scrolled-out items) for elements whose name contains "
                     "text.", {"text": {"type": "string"}}),
    "read_text": (t_read, "Full text of a document/field/element by id.",
                  {"id": {"type": "string"}, "max_chars": {"type": "integer"}}),
    "screenshot": (t_screenshot, "Image of the active window (region='screen' for all). Only when the "
                                 "element list is not enough (images, canvas apps, games).",
                   {"region": {"type": "string", "enum": ["window", "screen"]}, "max_edge": {"type": "integer"}}),
    "act": (t_act,
            "Do several steps quickly, then get what changed. Steps (one key each): "
            '{"click":"e5"} {"double":"e5"} {"right_click":"e5"} {"hover":"e5"} {"click_xy":[x,y]} '
            '{"type":"text","into":"e2"} (adds at the cursor; "replace":true clears first; no into = focused field) {"key":"ctrl+s"} '
            '{"scroll":"down","on":"e3","amount":5} {"drag":["e1","e9"]} {"focus":"Notepad"} '
            '{"open":"notepad|path|url"} {"select":"e7","option":"Dark"} {"wait":"settle"|{"text":"Saved"}|1.5} '
            '(settle and text go on as soon as it happens; seconds always take the full time). '
            'Add "risky":true to any step that sends, posts, deletes, buys or can\'t be undone.',
            {"steps": {"type": "array", "items": {"type": "object"}}}),
    "open": (t_open, "Open an app by name, a file/folder path, a URL or ms-settings: page, then see the result.",
             {"target": {"type": "string"}}),
    "ask_user": (t_ask, "Ask the user a short question out loud and get their spoken answer.",
                 {"question": {"type": "string"}}),
}


def handle(req: dict):
    m = req.get("method")
    if m == "initialize":
        return {"protocolVersion": req.get("params", {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "buddy-pc", "version": "3.0"}}
    if m == "tools/list":
        return {"tools": [{"name": k, "description": d, "inputSchema": {"type": "object", "properties": p}}
                          for k, (_, d, p) in TOOLS.items()]}
    if m == "tools/call":
        p = req.get("params", {})
        name, args = p.get("name"), p.get("arguments") or {}
        fn = TOOLS.get(name, (None,))[0]
        if not fn:
            return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
        t0 = time.perf_counter()
        try:
            out = fn(args)
            err = False
        except Stop as s:
            out, err = str(s), False
        except ex.ActError as e:
            out, err = str(e), True
        except Exception as e:  # noqa: BLE001
            log.error("%s failed: %s", name, traceback.format_exc())
            out, err = f"{e.__class__.__name__}: {e}", True
        log.info("%s %s -> %.0f ms, %d chars", name, json.dumps(args, ensure_ascii=False)[:200],
                 (time.perf_counter() - t0) * 1000, len(str(out)))
        content = out if isinstance(out, list) else [{"type": "text", "text": str(out)}]
        return {"content": content, "isError": err}
    if m == "ping":
        return {}
    return None


def main():
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
    out = sys.stdout.buffer
    log.info("buddy-pc started (pid %s)", os.getpid())
    warm = False
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" not in req:          # notification
            continue
        try:
            res = handle(req)
            if res is None:
                resp = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "method not found"}}
            else:
                resp = {"jsonrpc": "2.0", "id": req["id"], "result": res}
        except Exception as e:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32603, "message": str(e)}}
        out.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        out.flush()
        if not warm:                    # answered "initialize": now get the slow parts ready for the first tool
            warm = True
            threading.Thread(target=_warm_up, daemon=True).start()


def _warm_up():
    try:
        if IS_WIN:
            from claudebuddy.uia_tree import _uia
            ex.load_apps()
            _uia()
        import mss  # noqa: F401
        import numpy  # noqa: F401
        import PIL.Image  # noqa: F401
    except Exception:  # noqa: BLE001
        log.warning("warm-up failed", exc_info=True)


if __name__ == "__main__":
    main()
