"""Checks the exact claude command line the app uses (flags, image message, error reporting)."""
import base64
import io
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image  # noqa: E402
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from claudebuddy.claude_client import ClaudeSession, auth_status, find_claude  # noqa: E402
from claudebuddy.prompts import SYSTEM_PROMPT  # noqa: E402

app = QCoreApplication(sys.argv)
path = find_claude()
print("claude:", path)
print("auth:", auth_status(path))
buf = io.BytesIO()
Image.new("RGB", (200, 100), "white").save(buf, "JPEG")
s = ClaudeSession(path, "sonnet", SYSTEM_PROMPT, allow_web=False)
s.started.connect(lambda i: print("started:", i))
s.delta.connect(lambda d: print("delta:", repr(d)))
s.finished.connect(lambda f, i: (print("finished:", repr(f[:200]), i), app.quit()))
s.failed.connect(lambda k, m: (print("failed:", k, m[:300]), app.quit()))
t0 = time.time()
s.start()
s.ask("[Screenshot attached: 200x100 px] What color is this image? One word.", base64.b64encode(buf.getvalue()).decode())
QTimer.singleShot(90000, app.quit)
app.exec()
print("elapsed %.1fs" % (time.time() - t0))
s.close()
time.sleep(2)
