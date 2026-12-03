"""«Pause on Key Limit»: the pause names the account and the resume time, ends when the switch is turned off,
and a stale timer cannot end a later pause. A fake clock; no Discord."""
import datetime
import unittest
from pathlib import Path
from types import SimpleNamespace

from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES
from mudae_core.key_limit import (
    SCOPE_EVERYTHING, SCOPE_ROLLS_ONLY, end_key_limit_pause, key_limit_pause_line, start_key_limit_pause,
)

ROOT = Path(__file__).resolve().parents[1]


class KeyLimitPauseLineTests(unittest.TestCase):
    def test_pause_line_names_the_account_and_the_resume_time(self):
        start = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
        resume = start + datetime.timedelta(hours=1)
        line = key_limit_pause_line(SCOPE_EVERYTHING, "Main #2", resume)
        self.assertIn("on Main #2", line)
        self.assertIn("resuming about " + resume.astimezone().strftime("%H:%M"), line)
        self.assertIn("Turn off", line)
        self.assertIn("Pausing rolls", key_limit_pause_line(SCOPE_ROLLS_ONLY, "Main", resume))


class KeyLimitPauseTimerTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)

    def test_start_sets_the_flag_the_resume_time_and_a_new_generation(self):
        client = SimpleNamespace(key_limit_hit=False, key_limit_pause_scope=SCOPE_EVERYTHING)
        generation, line = start_key_limit_pause(client, 3600, now=self.NOW, account="Main")
        self.assertEqual(generation, 1)
        self.assertTrue(client.key_limit_hit)
        self.assertEqual(client.key_limit_resume_at, self.NOW + datetime.timedelta(hours=1))
        self.assertIn("on Main", line)

    def test_turning_the_switch_off_ends_the_pause_at_once(self):
        client = SimpleNamespace(key_limit_hit=False)
        start_key_limit_pause(client, 3600, now=self.NOW)
        self.assertTrue(end_key_limit_pause(client))
        self.assertFalse(client.key_limit_hit)
        self.assertIsNone(client.key_limit_resume_at)
        self.assertFalse(end_key_limit_pause(client), "nothing left to end")

    def test_a_stale_timer_cannot_cut_a_later_pause_short(self):
        client = SimpleNamespace(key_limit_hit=False)
        first, _ = start_key_limit_pause(client, 3600, now=self.NOW)
        end_key_limit_pause(client)
        later = self.NOW + datetime.timedelta(minutes=30)
        second, _ = start_key_limit_pause(client, 3600, now=later)
        self.assertNotEqual(first, second)
        self.assertFalse(end_key_limit_pause(client, first), "the first timer fires at 13:00")
        self.assertTrue(client.key_limit_hit)
        self.assertEqual(client.key_limit_resume_at, later + datetime.timedelta(hours=1))
        self.assertTrue(end_key_limit_pause(client, second))
        self.assertFalse(client.key_limit_hit)


class KeyLimitPauseWiringTests(unittest.TestCase):
    def test_the_bot_uses_the_helpers_and_reacts_to_the_switch(self):
        source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")
        self.assertIn("start_key_limit_pause(client, pause_seconds, account=preset_name)", source)
        self.assertIn('finish_key_limit_pause("the hour is over", generation)', source)
        self.assertIn('if "pause_on_key_limit" in changed and not client.pause_on_key_limit:', source)
        self.assertIn("pause_on_key_limit", LIVE_CONFIG_ATTRIBUTES)
        self.assertNotIn("await asyncio.sleep(3600 + random.randint(0, 600))", source)


if __name__ == "__main__":
    unittest.main()
