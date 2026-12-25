"""How good is the internet right now? Shared by everything that talks to an online service.

Nobody polls: the services report how their real requests went (note_ok / note_fail) and ask state()
before choosing a strategy (smaller screenshots, the built-in voice, a "slow connection" caption...).
Thread-safe and cheap enough to call anywhere, including the GUI thread.
"""
from __future__ import annotations

import threading
import time

GOOD, SLOW, OFFLINE = "good", "slow", "offline"
# Seconds to the first useful byte that still counts as a healthy connection, per service.
SLOW_AFTER = {"voice": 1.8, "claude": 4.5}
MEMORY_S = 90.0             # older observations don't count: connections recover


class NetHealth:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._obs: dict[str, list[tuple[float, bool, float]]] = {}     # service -> [(when, ok, secs)]

    def note_ok(self, service: str, secs: float) -> None:
        self._note(service, True, secs)

    def note_fail(self, service: str) -> None:
        self._note(service, False, 0.0)

    def _note(self, service: str, ok: bool, secs: float) -> None:
        with self._lock:
            obs = self._obs.setdefault(service, [])
            obs.append((self._clock(), ok, secs))
            del obs[:-6]

    def _recent(self, service: str) -> list[tuple[float, bool, float]]:
        cut = self._clock() - MEMORY_S
        return [o for o in self._obs.get(service, ()) if o[0] >= cut]

    def service_state(self, service: str) -> str:
        """One service: offline = its last two tries failed, slow = the last one failed or was slow."""
        with self._lock:
            obs = self._recent(service)
        if not obs:
            return GOOD
        if len(obs) >= 2 and not obs[-1][1] and not obs[-2][1]:
            return OFFLINE
        _, ok, secs = obs[-1]
        return GOOD if ok and secs <= SLOW_AFTER.get(service, 3.0) else SLOW

    def state(self) -> str:
        """Overall: offline only if every service seen recently is offline (else one of them is just down)."""
        with self._lock:
            names = [s for s in self._obs if self._recent(s)]
        states = [self.service_state(s) for s in names]
        if not states or all(s == GOOD for s in states):
            return GOOD
        return OFFLINE if all(s == OFFLINE for s in states) else SLOW

    def reset(self) -> None:
        with self._lock:
            self._obs.clear()


health = NetHealth()
