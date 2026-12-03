"""Hybrid panic claiming must not hold a roll past its claim window."""

import asyncio
import datetime
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core import claiming
from tests.test_kakera_snipe_ownership import _build_roll_message, _create_test_client

ROOT = Path(__file__).resolve().parents[1]
UTC = datetime.timezone.utc


class PureRules(unittest.TestCase):
    def test_a_roll_that_meets_the_minimum_is_never_deferred(self):
        self.assertFalse(claiming.hybrid_defers_roll(True, True))
        self.assertTrue(claiming.hybrid_defers_roll(True, False))
        self.assertFalse(claiming.hybrid_defers_roll(False, False))
        self.assertFalse(claiming.hybrid_defers_roll(False, True))

    def test_roll_age(self):
        now = datetime.datetime(2030, 1, 1, tzinfo=UTC)
        self.assertEqual(claiming.roll_age_seconds(now - datetime.timedelta(seconds=50), now), 50.0)
        self.assertEqual(claiming.roll_age_seconds(now + datetime.timedelta(seconds=5), now), 0.0)
        self.assertIsNone(claiming.roll_age_seconds(None, now))
        self.assertIsNone(claiming.roll_age_seconds(datetime.datetime(2030, 1, 1), now))

    def test_window_closed_line(self):
        self.assertEqual(claiming.window_closed_line("Rem", 50.4),
                         "Not claiming Rem: its claim window closed 50s after it was rolled.")


class ClaimCharacterSaysWhy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.channel = _create_test_client()
        self.message, _ = _build_roll_message(self.channel, 98301, self.bot.user.id, self.bot.user.name)
        self.lines = []
        patcher = mock.patch.object(
            mudae_bot.BotLogger, "log", side_effect=lambda text, *a, **k: self.lines.append(str(text)))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def claim(self):
        return await self.bot._runtime_claim_character(self.bot, self.channel, self.message)

    async def test_another_claim_being_sent(self):
        self.bot.is_claiming = True
        self.assertFalse(await self.claim())
        self.assertIn("Not claiming Rem: another claim of this account is still being sent.", self.lines)

    async def test_already_handled(self):
        self.bot.processed_claim_messages.add(self.message.id)
        self.assertFalse(await self.claim())
        self.assertIn("Not claiming Rem: this account already handled this roll.", self.lines)

    async def test_no_claim_and_no_rt(self):
        self.bot.claim_right_available = False
        self.bot.rt_available = False
        self.assertFalse(await self.claim())
        self.assertIn("Not claiming Rem: no claim and no usable $rt now.", self.lines)


class Wiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")

    def section(self, start, end):
        return self.source[self.source.index(start):self.source.index(end, self.source.index(start))]

    def test_hybrid_route_uses_the_deferral_rule(self):
        route = self.section("hybrid_window = getattr(client, 'enable_hybrid_panic_claim'", "basic_panic_fallback =")
        self.assertIn("hybrid_defers_roll(hybrid_window, meets_own_minimum)", route)
        self.assertIn("is_wl or k_val >= client.current_min_kakera_for_roll_claim", route)

    def test_batch_claim_skips_a_closed_window_and_says_so(self):
        batch = self.section("async def handle_mudae_messages(", "if is_free_event(embed):")
        self.assertIn("roll_age_seconds(getattr(msg, \"created_at\", None))", batch)
        self.assertIn("window_closed_line(", batch)


if __name__ == "__main__":
    unittest.main()
