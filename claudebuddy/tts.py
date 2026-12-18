"""Read answers aloud with the built-in Windows voices (SAPI). Optional, best effort."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
SVSF_ASYNC, SVSF_PURGE = 1, 2


class Speaker:
    def __init__(self):
        self._voice = None

    def _get(self):
        if self._voice is None:
            import comtypes.client
            self._voice = comtypes.client.CreateObject("SAPI.SpVoice")
        return self._voice

    def say(self, text: str) -> bool:
        if not text.strip():
            return False
        try:
            v = self._get()
            self._pick_voice(v, text)
            v.Speak(text[:4000], SVSF_ASYNC | SVSF_PURGE)
            return True
        except Exception:  # noqa: BLE001
            log.warning("text-to-speech unavailable", exc_info=True)
            return False

    def stop(self):
        try:
            if self._voice is not None:
                self._voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _pick_voice(v, text: str):
        """Use a Hebrew voice for Hebrew text if one is installed (otherwise the default voice)."""
        hebrew = sum(1 for ch in text if "\u0590" <= ch <= "\u05ff") > len(text) * 0.2
        try:
            voices = v.GetVoices()
            for i in range(voices.Count):
                tok = voices.Item(i)
                desc = tok.GetDescription()
                if hebrew and "hebrew" in desc.lower():
                    v.Voice = tok
                    return
                if not hebrew and "hebrew" not in desc.lower() and "hebrew" in v.Voice.GetDescription().lower():
                    v.Voice = tok
                    return
        except Exception:  # noqa: BLE001
            pass
