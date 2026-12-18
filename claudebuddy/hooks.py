"""Global input hooks: hold-to-talk, Esc, shake, take-over and click watching (Windows or Linux backend)."""
import sys

from .hooks_common import MODIFIER_VKS, PART_VKS, PttMachine, parse_combo  # noqa: F401

if sys.platform == "win32":
    from .hooks_win import Hooks  # noqa: F401
else:
    from .hooks_linux import Hooks  # noqa: F401

__all__ = ["Hooks", "MODIFIER_VKS", "PART_VKS", "PttMachine", "parse_combo"]
