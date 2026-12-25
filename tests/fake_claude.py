"""A stand-in for `claude -p` (stream-json in/out) for tests. No network, no account.

What it does is written in the question as [[name arg]]: several may be combined.
  slow S          wait S seconds before the first word        words N      answer with N words, 20 ms apart
  hang            never answer                                deaf         never answer and ignore interrupts
  crash           exit before any text, every time            crash-once   ...only the first time
  crash-mid       exit after some text                        odd          events with unexpected shapes
  retry N         N api_retry events, then answer             offline      api_retry with a long wait until interrupted
  drop            lose the connection mid-answer              redo    ...then start the answer over (as the CLI does)
  cmd-cut         stop in the middle of an @command, hang     tool S       use a tool that takes S seconds
  not-reading     sleep 0.8 s before reading more input       auth         sign-in errors
Everything received is appended to $FAKE_CLAUDE_LOG as JSON lines {pid, args|msg}."""
import json
import os
import queue
import re
import sys
import threading
import time

LOG = os.environ["FAKE_CLAUDE_LOG"]
inbox: queue.Queue = queue.Queue()
stop = threading.Event()        # an interrupt arrived
deaf = False


def note(**kw):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), **kw}) + "\n")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def se(event):
    out({"type": "stream_event", "event": event, "session_id": "x"})


def delta(text):
    se({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}})


def result(text="", **kw):
    out({"type": "result", "subtype": "success", "is_error": False, "result": text, "num_turns": 1, "duration_ms": 1,
         "usage": {"input_tokens": 1, "output_tokens": 1}, **kw})


def read_input():
    for line in sys.stdin.buffer:
        m = json.loads(line)
        if m.get("type") == "control_request":
            note(msg="interrupt")
            if not deaf:
                stop.set()
        elif m.get("type") == "user":
            content = m["message"]["content"]
            text = "\n".join(c.get("text", "") for c in content if c["type"] == "text")
            note(msg=text, bytes=len(line), images=sum(c["type"] == "image" for c in content))
            if "[[not-reading]]" in text:
                time.sleep(0.8)
            inbox.put(text)
        else:
            note(msg=m)
    inbox.put(None)
    time.sleep(3)
    os._exit(0)         # never outlive a test run


class Interrupted(Exception):
    pass


def wait(secs):
    if stop.wait(secs):
        raise Interrupted


def say(words):
    se({"type": "message_start", "message": {"role": "assistant", "content": []}})
    said = ""
    for w in words:
        delta(w)
        said += w
        wait(0.02)
    end_message(said)


def end_message(text, *extra):
    out({"type": "assistant", "message": {"role": "assistant",
                                          "content": [{"type": "text", "text": text}, *extra]}})
    se({"type": "content_block_stop", "index": 0})
    se({"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
    se({"type": "message_stop"})


def cut_connection():
    se({"type": "content_block_stop", "index": 0})
    se({"type": "message_stop"})        # (what the real CLI sends: no stop_reason, no assistant event)


def answer(text):
    global deaf
    do = {m[1]: m[2] for m in re.finditer(r"\[\[([\w-]+) ?([\d.]*)\]\]", text)}
    deaf = "deaf" in do
    out({"type": "system", "subtype": "init", "model": "fake", "apiKeySource": "none"})
    out({"type": "system", "subtype": "status", "status": "requesting"})
    if "crash" in do:
        os._exit(3)
    if "crash-once" in do:
        with open(LOG, encoding="utf-8") as f:
            if f.read().count("[[crash-once]]") == 1:
                os._exit(3)
    if "auth" in do:
        for i in range(1, 11):
            out({"type": "system", "subtype": "api_retry", "attempt": i, "retry_delay_ms": 10, "error_status": 401,
                 "error": "authentication_failed"})
            wait(0.05)
    for i in range(int(do.get("retry", 0) or 0)):
        out({"type": "system", "subtype": "api_retry", "attempt": i + 1, "max_retries": 10, "retry_delay_ms": 50,
             "error_status": 529 if i else None, "error": "overloaded" if i else "unknown"})
        wait(0.05)
    if "offline" in do:
        out({"type": "system", "subtype": "api_retry", "attempt": 5, "max_retries": 10, "retry_delay_ms": 9000,
             "error_status": None, "error": "unknown"})
        wait(9)
    if "odd" in do:
        for e in ("ui.render", None, 5, ["x"], {"type": "content_block_delta", "delta": None}):
            out({"type": "stream_event", "event": e})
        out({"type": "system", "subtype": "ui_invalidate", "event": "ui.render"})
        out([1, 2])
        out({"type": "assistant", "message": None})
        out({"type": "user", "message": {"content": "plain"}})
        sys.stdout.write("not json\n")
    wait(float(do.get("slow", 0) or 0))
    if "hang" in do or "deaf" in do:
        se({"type": "message_start", "message": {}})
        wait(60)
    if "cmd-cut" in do:
        se({"type": "message_start", "message": {}})
        delta("@mode do\nOn it.\n@do {\"task\":\"delete ")
        wait(60)
    if "crash-mid" in do or "drop" in do or "redo" in do:
        se({"type": "message_start", "message": {}})
        for w in ("One ", "two "):
            delta(w)
        time.sleep(0.05)
        if "crash-mid" in do:
            os._exit(3)
        cut_connection()
        if "drop" in do:
            wait(60)
        out({"type": "system", "subtype": "api_retry", "attempt": 1, "retry_delay_ms": 50, "error_status": None})
        wait(0.05)
        say(["One ", "two ", "three."])
        result("One two three.")
        return
    if "tool" in do:
        out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                                           "input": {"command": "x"}}]}})
        wait(float(do["tool"]))
        out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}})
    if "already got this part" in text:
        words = ["three ", "four."]
    else:
        words = [f"w{i} " for i in range(int(do.get("words", 0) or 3))]
    say(words)
    result("".join(words))


note(args=sys.argv[1:])
threading.Thread(target=read_input, daemon=True).start()
while (question := inbox.get()) is not None:
    stop.clear()
    try:
        answer(question)
    except Interrupted:
        out({"type": "control_response", "response": {"subtype": "success", "request_id": "i"}})
        out({"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "[Request interrupted by user]"}]}})
        result(None, subtype="error_during_execution", is_error=True)
