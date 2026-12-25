"""Hold-to-talk combos, shared by the Windows and Linux input hooks. Keys are Windows virtual-key codes
(Linux key codes are translated to them)."""
from __future__ import annotations

# Each part of a combo is a set of acceptable VKs (left or right variant)
PART_VKS = {
    "ctrl": {0xA2, 0xA3, 0x11}, "control": {0xA2, 0xA3, 0x11},
    "alt": {0xA4, 0xA5, 0x12}, "shift": {0xA0, 0xA1, 0x10},
    "win": {0x5B, 0x5C}, "super": {0x5B, 0x5C}, "meta": {0x5B, 0x5C}, "cmd": {0x5B, 0x5C}, "lwin": {0x5B}, "rwin": {0x5C},
    "rightalt": {0xA5}, "ralt": {0xA5}, "rightctrl": {0xA3}, "rctrl": {0xA3},
    "capslock": {0x14}, "space": {0x20}, "`": {0xC0},
}
for _i in range(1, 25):
    PART_VKS[f"f{_i}"] = {0x70 + _i - 1}
MODIFIER_VKS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C}


def parse_combo(text: str) -> list[set[int]]:
    parts = [p.strip().lower().replace(" ", "") for p in text.split("+") if p.strip()]
    out = []
    for p in parts:
        if p in PART_VKS:
            out.append(PART_VKS[p])
        elif len(p) == 1 and p.isalnum():
            out.append({ord(p.upper())})
        else:
            raise ValueError(f"unknown key '{p}'")
    if not out:
        raise ValueError("empty combo")
    return out


class PttMachine:
    """Pure state machine for hold-to-talk. Feed key events, get actions back. (Unit-tested.)"""

    def __init__(self, combo: list[set[int]], tap_ms: int = 250):
        self.combo = combo
        self.tap_ms = tap_ms
        self.down: set[int] = set()
        self.active = False
        self.t0 = 0.0
        self.chord_broken = False
        self.combo_vks = set().union(*combo)

    def _satisfied(self) -> bool:
        return all(self.down & part for part in self.combo)

    def key(self, vk: int, is_down: bool, t: float) -> str | None:
        """Returns 'press' | 'release' | 'tap' | 'cancel' | None."""
        combo_vks = self.combo_vks
        if is_down:
            if vk in self.down:
                return None     # auto-repeat
            self.down.add(vk)
            if self.active and vk not in combo_vks:
                # another key while holding (e.g. Ctrl+Win+D): user meant a shortcut, not talking
                self.active = False
                self.chord_broken = True
                return "cancel"
            if not self.active and self._satisfied() and not (self.down - combo_vks - MODIFIER_VKS):
                extra_mods = (self.down & MODIFIER_VKS) - combo_vks
                if extra_mods:
                    return None
                self.active = True
                self.chord_broken = False
                self.t0 = t
                return "press"
            return None
        self.down.discard(vk)
        if self.active and vk in combo_vks and not self._satisfied():
            self.active = False
            return "tap" if (t - self.t0) * 1000 < self.tap_ms else "release"
        return None
