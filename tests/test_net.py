"""Connection health: how good/slow/offline is decided (fake clock)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy.net import GOOD, MEMORY_S, OFFLINE, SLOW, NetHealth  # noqa: E402


class NetTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.h = NetHealth(clock=lambda: self.now)

    def test_unknown_is_good(self):
        self.assertEqual(self.h.state(), GOOD)

    def test_one_failure_is_slow_two_is_offline(self):
        self.h.note_fail("voice")
        self.assertEqual(self.h.state(), SLOW)
        self.h.note_fail("voice")
        self.assertEqual(self.h.state(), OFFLINE)

    def test_one_service_down_is_not_offline(self):
        self.h.note_fail("voice")
        self.h.note_fail("voice")
        self.h.note_ok("claude", 1.0)
        self.assertEqual(self.h.service_state("voice"), OFFLINE)
        self.assertEqual(self.h.state(), SLOW)

    def test_slow_answer(self):
        self.h.note_ok("claude", 9.0)
        self.assertEqual(self.h.state(), SLOW)
        self.h.note_ok("claude", 1.2)
        self.assertEqual(self.h.state(), GOOD)

    def test_old_trouble_is_forgotten(self):
        self.h.note_fail("claude")
        self.h.note_fail("claude")
        self.now += MEMORY_S + 1
        self.assertEqual(self.h.state(), GOOD)


class SettingsMigration(unittest.TestCase):
    def load(self, **data):
        import json
        import tempfile
        from unittest import mock

        from claudebuddy import config
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            with mock.patch.object(config, "SETTINGS_PATH", path):
                return config.Settings.load()

    def test_old_default_voice_becomes_the_faster_one(self):
        self.assertEqual(self.load(settings_rev=2, voice_en="en-US-AvaMultilingualNeural").voice_en, "en-US-AvaNeural")

    def test_choices_are_kept(self):
        self.assertEqual(self.load(settings_rev=2, voice_en="en-GB-SoniaNeural").voice_en, "en-GB-SoniaNeural")
        s = self.load(settings_rev=3, voice_en="en-US-AvaMultilingualNeural")       # picked again in Settings
        self.assertEqual(s.voice_en, "en-US-AvaMultilingualNeural")


if __name__ == "__main__":
    unittest.main()
