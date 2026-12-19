"""Look of the sketch tab: paper, ink, marker colours and the hand-writing fonts (shared by canvas.py and
rich.py)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QTextOption

# ------------------------------------------------------------------ look
PAPER = QColor(252, 249, 243)
PAPER2 = QColor(246, 241, 232)
INK = QColor(40, 38, 35)
INK_SOFT = QColor(98, 91, 84)
ACCENT = QColor(232, 89, 12)            # marker used for the "this one" circle
FILLS = {"primary": QColor(255, 216, 186), "info": QColor(203, 226, 255), "good": QColor(205, 240, 210),
         "warn": QColor(255, 208, 204), "muted": QColor(234, 230, 223), "": QColor(255, 233, 189)}
NOTE = QColor(255, 241, 150)
CHROME = QColor(36, 33, 30)

HAND = ["Ink Free", "Segoe Print", "Comic Neue", "Comic Sans MS", "Comic Relief"]


def _font(size: float, bold=False, hand=True) -> QFont:
    f = QFont()
    f.setFamilies(HAND if hand else ["Segoe UI"])
    f.setPixelSize(int(size))
    if bold:
        f.setWeight(QFont.Bold)
    return f


F_LABEL = _font(25, bold=True)
F_SUB = _font(18)
F_ICON = QFont()
F_ICON.setFamilies(["Segoe UI Emoji", "Noto Color Emoji", "Apple Color Emoji"])
F_ICON.setPixelSize(24)
F_GROUP = _font(20, bold=True)
F_EDGE = _font(17)
F_NOTE = _font(18)
F_TITLE = _font(25, bold=True)
F_CAPTION = _font(17, hand=False)
F_BTN = _font(17, hand=False)
F_CELL = _font(19)
F_HEAD = _font(19, bold=True)
F_ITEM = _font(20)
F_BAR = _font(16)
F_CODE = QFont()
F_CODE.setFamilies(["Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Menlo", "Courier New"])
F_CODE.setPixelSize(16)
HILITE = QColor(255, 214, 64, 105)       # highlighter swipe over the row/item/bar being talked about
CODE_BG = QColor(240, 236, 228)
BAR_FILLS = [QColor(255, 196, 150), QColor(173, 208, 255), QColor(178, 228, 186), QColor(255, 226, 140),
             QColor(222, 196, 244), QColor(255, 186, 186)]


def _rtl(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and sum("\u0590" <= c <= "\u05ff" for c in letters) / len(letters) > 0.3


def _opt(text: str, center=True) -> QTextOption:
    o = QTextOption()
    o.setWrapMode(QTextOption.WordWrap)
    rtl = _rtl(text)
    o.setTextDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
    o.setAlignment(Qt.AlignHCenter if center else (Qt.AlignRight if rtl else Qt.AlignLeft))
    return o
