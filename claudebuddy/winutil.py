"""Small desktop helpers: Win32 on Windows, X11/Wayland equivalents on Linux (same function names)."""
import importlib
import sys

_impl = importlib.import_module("claudebuddy._winutil_win" if sys.platform == "win32" else "claudebuddy._winutil_linux")
globals().update({k: v for k, v in vars(_impl).items() if not k.startswith("__")})
