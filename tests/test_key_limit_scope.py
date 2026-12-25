"""The key limit pause scope: everything (old behaviour) or rolls only."""
import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.bot_config import apply_live_config
from mudae_core.config import validate_preset
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.key_limit import (
    AREA_OTHER, AREA_ROLLS, SCOPE_EVERYTHING, SCOPE_ROLLS_ONLY, key_limit_blocks, key_limit_pause_line,
    normalize_scope, validate_key_limit_settings,
)
from mudae_core.runtime import is_tu_still_required
from mudae_core.spheres import SPHERE_GAME_KINDS
from mudae_core.status import clear_status_dirty, mark_status_dirty
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


class KeyLimitScopeLogicTests(unittest.TestCase):
    def test_unknown_or_missing_scope_falls_back_to_everything(self):
        self.assertEqual(normalize_scope(None), SCOPE_EVERYTHING)
        self.assertEqual(normalize_scope("sometimes"), SCOPE_EVERYTHING)
        self.assertEqual(normalize_scope("Rolls_Only"), SCOPE_ROLLS_ONLY)

    def test_validation_rejects_an_unknown_scope(self):
        self.assertEqual(validate_key_limit_settings({}), [])
        self.assertEqual(validate_key_limit_settings({"key_limit_pause_scope": "rolls only"}), [])
        self.assertEqual(len(validate_key_limit_settings({"key_limit_pause_scope": "never"})), 1)
        self.assertTrue(any("Key limit" in error for error in validate_preset(
            {"key_limit_pause_scope": "never"}, require_runtime=False)))

    def test_blocks(self):
        client = SimpleNamespace(key_limit_hit=False, key_limit_pause_scope=SCOPE_ROLLS_ONLY)
        self.assertFalse(key_limit_blocks(client, AREA_ROLLS))
        client.key_limit_hit = True
        self.assertTrue(key_limit_blocks(client, AREA_ROLLS))
        self.assertFalse(key_limit_blocks(client, AREA_OTHER))
        client.key_limit_pause_scope = SCOPE_EVERYTHING
        self.assertTrue(key_limit_blocks(client, AREA_OTHER))
        self.assertTrue(key_limit_blocks(SimpleNamespace(key_limit_hit=True), AREA_OTHER))

    def test_pause_line_names_the_scope(self):
        self.assertEqual(key_limit_pause_line(SCOPE_EVERYTHING), "Key Limit Hit. Pausing 1h.")
        self.assertIn("Pausing rolls", key_limit_pause_line(SCOPE_ROLLS_ONLY))


class KeyLimitScopeBotTests(unittest.IsolatedAsyncioTestCase):
    SNAPSHOT = (
        'You can claim now!\nNext claim reset in **60** min.\n'
        'You have **10** rolls left. Next rolls reset in **60** min.\n'
        '$rt is available!\nPower: **100%**\n'
        'Each kakera reaction consumes 40%\n1 $dk available\n'
        '$daily is on cooldown.\n$p is unavailable.\n18/20 buttons clicked.\nYou can react'
    )

    def setUp(self):
        async def sleep(_client, seconds, *args, **kwargs):
            return True

        for patch in (
            mock.patch.object(mudae_bot, 'pause_interruptible_sleep', sleep),
            mock.patch.object(mudae_bot.BotLogger, 'log'),
            mock.patch.object(mudae_bot, '_tu_interval_coordinator', GlobalIntervalCoordinator()),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot, self.channel = _create_test_client()
        clear_status_dirty(self.bot)
        self.sent = []

        async def send(content, **kwargs):
            self.sent.append(content)
            if content == '$tu':
                self.bot._tu_response_future.set_result(self.SNAPSHOT)
            return SimpleNamespace(id=len(self.sent))

        for channel in (self.channel, _Channel(5678, lambda: self.bot)):
            channel.send = send
        self.bot._fetched_channels[5678] = channel
        self.bot.last_tu_snapshot_complete = False
        self.bot.last_tu_query_utc = None
        self.bot._tu_next_allowed_monotonic = 0
        self.bot.key_limit_hit = True
        # Off in the test client, and then no roll work ever asks for a $tu.
        self.bot.rolling_enabled = True

    async def check(self):
        await self.bot._runtime_check_status(self.bot, self.channel, '$', proceed_to_rolls=True)

    async def test_everything_scope_stops_the_status_loop(self):
        self.bot.key_limit_pause_scope = SCOPE_EVERYTHING
        await self.check()
        self.assertEqual(self.sent, [])

    async def test_rolls_only_scope_keeps_tu_but_sends_no_roll(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        for _ in range(3):
            await self.check()
        self.assertEqual(self.sent.count('$tu'), 1, self.sent)
        roll = '$' + self.bot.roll_command
        self.assertNotIn(roll, self.sent)
        self.assertFalse(any(str(item).startswith(('$us', '$mk')) for item in self.sent), self.sent)

    async def count_tu(self, checks=6):
        for _ in range(checks):
            await self.check()
            self.bot._tu_next_allowed_monotonic = 0
        return self.sent.count('$tu')

    async def test_rolls_only_scope_does_not_repeat_tu_for_the_rolls_left(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        self.assertEqual(await self.count_tu(), 1, self.sent)

    async def test_rolls_only_scope_does_not_repeat_tu_for_saved_rolls(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        self.SNAPSHOT = self.SNAPSHOT.replace('**10** rolls', '**0** rolls')
        self.bot.auto_us_enabled = True
        self.assertEqual(await self.count_tu(), 1, self.sent)

    async def test_rolls_only_scope_does_not_repeat_tu_for_a_scheduled_roll(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        self.bot.scheduled_roll_due = True
        self.assertEqual(await self.count_tu(), 1, self.sent)

    async def test_new_status_demand_costs_no_second_tu_in_the_hour_during_the_pause(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        await self.count_tu(2)
        mark_status_dirty(self.bot, {"dk"}, reason="dk-schedule")
        self.assertEqual(await self.count_tu(3), 1, self.sent)

    async def test_an_old_tu_or_a_passed_claim_reset_is_asked_again(self):
        bot = self.bot
        bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        await self.check()
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertEqual(is_tu_still_required(bot), (False, "key-limit-pause"))
        bot.last_tu_query_utc = now - datetime.timedelta(minutes=31)
        self.assertTrue(is_tu_still_required(bot)[0])
        bot.last_tu_query_utc = now - datetime.timedelta(minutes=2)
        self.assertFalse(is_tu_still_required(bot)[0])
        with mock.patch.object(bot, "_advance_predicted_reset_cycles", None):
            bot.next_claim_reset_at_utc = now - datetime.timedelta(minutes=1)
            self.assertTrue(is_tu_still_required(bot)[0])

    async def test_a_waiting_sphere_board_asks_at_most_every_five_minutes(self):
        bot = self.bot
        bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        await self.check()
        kind = SPHERE_GAME_KINDS[0]
        setattr(bot, f"auto_{kind}_enabled", True)
        bot.sphere_game_counts[kind] = 1
        bot._sphere_game_retry_after[kind] = 0.0
        self.assertFalse(is_tu_still_required(bot)[0])
        bot.last_tu_query_utc -= datetime.timedelta(minutes=6)
        self.assertTrue(is_tu_still_required(bot)[0])

    async def test_the_rolls_left_count_again_once_the_pause_ends(self):
        self.bot.key_limit_pause_scope = SCOPE_ROLLS_ONLY
        await self.check()
        self.bot.key_limit_hit = False
        self.assertTrue(is_tu_still_required(self.bot)[0])

    def test_scope_is_applied_live(self):
        bot = self.bot
        bot.key_limit_pause_scope = SCOPE_EVERYTHING
        changed = apply_live_config(
            bot, {**self._preset(), "key_limit_pause_scope": "rolls only"},
            bot_name="test", claim_emojis=[], kakera_emojis=[], sphere_emojis=[], slash_available=False,
        )
        self.assertIn("key_limit_pause_scope", changed)
        self.assertEqual(bot.key_limit_pause_scope, SCOPE_ROLLS_ONLY)

    def _preset(self):
        return {"channel_id": self.channel.id, "token": "x", "min_kakera": self.bot.base_min_kakera}


if __name__ == '__main__':
    unittest.main()
