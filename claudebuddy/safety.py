"""Which actions need the user's spoken "yes", and which are never done. Pure functions (unit-tested)."""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

from .config import APP_DIR

# Clicking a control whose name contains one of these words = an action with consequences.
RISKY_WORDS_EN = ["send", "post", "publish", "submit", "delete", "remove", "erase", "discard", "buy", "purchase",
                  "pay", "checkout", "check out", "place order", "order now", "confirm order", "subscribe",
                  "install", "uninstall", "format", "reset", "factory", "empty recycle", "empty trash",
                  "sign out", "log out", "logout", "transfer", "donate", "book now", "reserve", "share",
                  "tweet", "reply all", "forward", "accept", "agree", "unfriend", "block", "permanently",
                  "wipe", "overwrite", "replace all", "merge", "deploy", "withdraw", "end task", "shut down",
                  "restart", "turn off"]
RISKY_WORDS_HE = ["שלח", "שליחה", "פרסם", "מחק", "מחיקה", "הסר", "קנה", "קנייה", "רכישה", "לתשלום", "שלם",
                  "תשלום", "הזמן", "אישור הזמנה", "התקן", "הסר התקנה", "אפס", "התנתק", "העבר", "שתף", "אשר",
                  "מסכים", "הסכם", "רוקן"]
# Never: Buddy refuses and asks the user to do it.
NEVER_WORDS = ["captcha", "i'm not a robot", "i am not a robot", "אני לא רובוט"]
NEVER_FIELD = re.compile(r"password|passcode|סיסמ|card number|cvv|cvc|security code|iban|routing|"
                         r"account number|ssn|social security|passport|ת\.?ז|תעודת זהות|מספר כרטיס", re.I)

READONLY_CMDS = re.compile(
    r"^\s*(echo|ls|dir|pwd|cd|cat|type|head|tail|wc|find|grep|rg|which|where|whoami|hostname|date|"
    r"git\s+(status|log|diff|show|branch|remote\s+-v)|python(\d(\.\d+)?)?\s+(-V|--version)|node\s+-v|"
    r"Get-(ChildItem|Content|Item|Location|Process|Date|Command|StartApps|ComputerInfo|Volume|PSDrive|"
    r"NetAdapter|Service)|Test-Path|Select-String|Measure-Object|Resolve-Path)\b", re.I)
DESTRUCTIVE_CMDS = re.compile(
    r"\b(rm|rmdir|del|erase|rd|Remove-Item|Clear-Content|Clear-RecycleBin|format|diskpart|mkfs|"
    r"reg(\.exe)?\s+(add|delete|import)|Set-ItemProperty\s+.*HK|New-ItemProperty|Remove-ItemProperty|"
    r"sc(\.exe)?\s+(delete|config|stop)|Stop-Service|Set-Service|net\s+(user|localgroup)|netsh|"
    r"Set-ExecutionPolicy|Set-MpPreference|Disable-|bcdedit|shutdown|Restart-Computer|Stop-Computer|"
    r"takeown|icacls|cipher\s+/w|git\s+(push|reset\s+--hard|clean|checkout\s+--|branch\s+-D)|"
    r"Start-Process\s+.*-Verb\s+RunAs|runas|winget\s+(install|uninstall)|choco|scoop\s+(install|uninstall)|"
    r"pip\s+uninstall|npm\s+(uninstall|publish)|apt(-get)?\s+(install|remove|purge|autoremove)|dpkg\s+-[ir]|"
    r"snap\s+(install|remove)|flatpak\s+(install|uninstall)|systemctl\s+(stop|disable|mask|restart)|"
    r"chmod\s+-R|chown|crontab\s+-r|truncate|shred|curl\s.*\|\s*(sh|bash|iex)|iwr\s.*\|\s*iex|Invoke-Expression|"
    r"Move-Item|mv\s|Rename-Item|Stop-Process|taskkill|kill\s)\b", re.I)
NEVER_CMDS = re.compile(r"Set-MpPreference\s+.*-Disable|Disable-WindowsDefender|"
                        r"vssadmin\s+delete|wevtutil\s+cl|Clear-EventLog|"
                        r"(^|[;&|]\s*)(sudo|su|pkexec|doas)\b|\bdd\s+.*of=/dev/|\bmkfs|rm\s+-[a-z]*r[a-z]*f?\s+/(\s|$)|"
                        r"ufw\s+disable|setenforce\s+0|iptables\s+-F|journalctl\s+--vacuum|:\(\)\s*\{", re.I)


def word_hit(name: str, words: list[str]) -> str | None:
    low = name.lower()
    for w in words:
        if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low) if w.isascii() else w in low:
            return w
    return None


def ui_risk(role: str, name: str, model_says_risky: bool = False) -> tuple[str, str]:
    """('ok'|'ask'|'never', reason) for clicking/typing on an element."""
    nm = (name or "").strip()
    if word_hit(nm, NEVER_WORDS):
        return "never", "that's a CAPTCHA / bot check - please do it yourself"
    hit = word_hit(nm, RISKY_WORDS_EN) or word_hit(nm, RISKY_WORDS_HE)
    if role in ("btn", "link", "item", "menu", "tab", "chk", "radio", "el", "custom") and hit:
        return "ask", f'click "{nm[:50]}"'
    if model_says_risky:
        return "ask", f'"{nm[:50]}"' if nm else "this step"
    return "ok", ""


def field_risk(name: str, is_password: bool) -> tuple[str, str]:
    if is_password or NEVER_FIELD.search(name or ""):
        return "never", "that's a password / payment / ID field - please type it yourself"
    return "ok", ""


def _paths_in(cmd: str) -> list[str]:
    if sys.platform == "win32":
        return re.findall(r"([A-Za-z]:[\\/][^\s'\"|;&]*|~[\\/][^\s'\"|;&]*|/[a-z]/[^\s'\"|;&]*)", cmd)
    return re.findall(r"(?:(?<=\s)|(?<=^)|(?<=[\"'=]))((?:~|/)[^\s'\"|;&]*)", cmd)


def _win_path(path: str) -> str:
    """A path as this OS spells it (Git Bash /c/Users/... -> C:\\Users\\... on Windows)."""
    if sys.platform != "win32":
        return os.path.expanduser(path)
    m = re.match(r"^/([a-zA-Z])(/.*)?$", path)
    if m:
        path = m.group(1).upper() + ":" + (m.group(2) or "/")
    return os.path.expanduser(path).replace("/", "\\")


def _inside(path: str, roots: list[str]) -> bool:
    p = os.path.normcase(os.path.abspath(_win_path(path)))
    for r in roots:
        rr = os.path.normcase(os.path.abspath(r))
        if p == rr or p.startswith(rr.rstrip(os.sep) + os.sep):
            return True
    return False


PROGRAM_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN_MSG = ("that's Claude Buddy's own program or settings - Buddy doesn't change itself. "
           "To change Buddy, ask Claude Code to do it")


def is_own(path: str, workspace: str) -> bool:
    """Claude Buddy's own program files or settings (its scratch workspace doesn't count)."""
    try:
        return _inside(path, [PROGRAM_DIR, APP_DIR]) and not _inside(path, [workspace])
    except Exception:  # noqa: BLE001
        return False


def shell_risk(cmd: str, workspace: str, allowed: list[str]) -> tuple[str, str]:
    """Risk of a Bash/PowerShell command line."""
    c = cmd.strip()
    if NEVER_CMDS.search(c):
        return "never", "turning off security protections or wiping logs isn't something Buddy does"
    parts = [p for p in re.split(r"\s*(?:&&|\|\||;|\|)\s*", c) if p.strip()]
    if parts and all(READONLY_CMDS.match(p) for p in parts) and not re.search(r"[^2]>\s*\S", c):
        return "ok", ""
    if any(is_own(p, workspace) for p in _paths_in(c)):
        return "never", OWN_MSG
    m = DESTRUCTIVE_CMDS.search(c)
    if m:
        paths = _paths_in(c)
        verb = m.group(1)
        if paths and all(_inside(p, [workspace]) for p in paths) and not re.search(
                r"git\s+push|RunAs|install|reg|Service|Execution|shutdown|Restart|Stop-Computer", c, re.I):
            return "ok", ""             # deleting/moving inside Buddy's own workspace is fine
        return "ask", f"run a command that can't be undone easily ({verb})"
    paths = _paths_in(c)
    if paths and not all(_inside(p, [workspace] + allowed) for p in paths) and re.search(r">|Set-Content|Out-File|"
                                                                                          r"Add-Content|New-Item|cp |copy|mkdir", c, re.I):
        return "ask", "write files outside the folders you allowed"
    return "ok", ""


def file_risk(tool: str, path: str, workspace: str, allowed: list[str]) -> tuple[str, str]:
    if tool in ("Read", "Glob", "Grep"):
        return "ok", ""
    if path and is_own(path, workspace):
        return "never", OWN_MSG
    if path and not _inside(path, [workspace] + allowed):
        return "ask", f"change the file {os.path.basename(path)} (outside the folders you allowed)"
    return "ok", ""


# ------------------------------------------------------------------ log
LOG = os.path.join(APP_DIR, "actions.log")


def log_action(kind: str, detail: dict):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": datetime.datetime.now().isoformat(timespec="seconds"), "kind": kind,
                                **detail}, ensure_ascii=False)[:2000] + "\n")
    except Exception:  # noqa: BLE001
        pass
