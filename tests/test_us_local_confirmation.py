"""Mudae answers `$us N` with a ✅ when it used exactly N stacked rolls, or with a text
("You don't have any/enough rolls stacked!") when it used none. Without either the rolls are
tried: «limited» at the first of them says there were none. No $tu is asked for it."""
import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.status import clear_status_dirty, status_dirty_fields, status_refresh_reasons
from tests.test_kakera_snipe_ownership import _create_test_client


def _closure(function):
    return dict(zip(function.__code__.co_freevars, function.__closure__))


def _send_auto_us(bot, acks):
    """Return (send_auto_us, sent_commands) with Discord and Mudae's answers replaced.

    An answer is True (✅), False (refused in words) or None (no word at all).
    """
    check_rolls = _closure(bot._runtime_check_status)['check_rolls_left_tu'].cell_contents
    cells = _closure(check_rolls)['send_auto_us'].cell_contents
    inner = _closure(cells)
    sent = []

    async def send(_channel, content):
        sent.append(content)
        return SimpleNamespace(id=1000 + len(sent))

    answers = iter(acks)
    inner['guarded_send'].cell_contents = send
    inner['stock_answer'].cell_contents = mock.AsyncMock(side_effect=lambda *a, **k: next(answers))
    inner['active_delay'].cell_contents = mock.AsyncMock(return_value=True)
    return cells, sent


class UsLocalConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.channel = _create_test_client()
        clear_status_dirty(self.bot)
        self.bot.rolling_enabled = True
        self.bot.rolls_left = 0
        self.bot.us_pulled_this_cycle = 0
        self.bot._local_extra_rolls_pending = 0

    async def test_acknowledged_us_is_counted_locally_without_a_tu(self):
        send_auto_us, sent = _send_auto_us(self.bot, [True])
        self.assertTrue(await send_auto_us(10, self.channel))
        bot = self.bot
        self.assertEqual(sent, [bot.mudae_prefix + 'us 10'])
        self.assertEqual((bot.rolls_left, bot._local_extra_rolls_pending, bot.us_pulled_this_cycle), (10, 10, 10))
        self.assertEqual(bot._us_unconfirmed, 0)
        self.assertEqual(status_dirty_fields(bot), set(), status_refresh_reasons(bot))

    def test_panic_lead_leaves_room_for_the_saved_rolls(self):
        bot = self.bot
        lead = _closure(bot._runtime_check_status)['panic_lead_minutes'].cell_contents
        bot.roll_speed = 2.0
        bot.panic_roll_minutes = 1
        bot.claim_right_available = True
        bot.auto_us_enabled = False
        without_saved_rolls = lead()
        bot.auto_us_enabled = True
        bot.auto_us_limit = 100
        self.assertGreater(lead(), without_saved_rolls + 2)
        bot.us_pulled_this_cycle = 100
        self.assertEqual(lead(), without_saved_rolls)

    async def test_us_without_an_answer_is_tried_by_rolling(self):
        send_auto_us, _ = _send_auto_us(self.bot, [None])
        self.assertTrue(await send_auto_us(10, self.channel))
        bot = self.bot
        self.assertEqual((bot.rolls_left, bot._local_extra_rolls_pending, bot.us_pulled_this_cycle), (10, 10, 10))
        self.assertEqual(bot._us_unconfirmed, 10)
        self.assertEqual(status_dirty_fields(bot), set(), status_refresh_reasons(bot))
        # «Limited» at the first of them: nothing was given, and $us rests until the reset.
        await bot.events['on_message'](SimpleNamespace(
            id=9100, channel=self.channel, guild=None, author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
            content=f'**{bot.user.name}**, the roulette is limited to 10 uses per hour. **30** min left.',
            embeds=[], components=[], interaction=None, interaction_metadata=None,
            created_at=datetime.datetime.now(datetime.timezone.utc),
        ))
        self.assertEqual((bot._us_unconfirmed, bot._local_extra_rolls_pending, bot.us_pulled_this_cycle), (0, 0, 0))
        self.assertTrue(bot.us_failed_this_cycle)

    async def test_refused_us_costs_nothing_and_rests_until_the_reset(self):
        send_auto_us, _ = _send_auto_us(self.bot, [False])
        self.assertFalse(await send_auto_us(10, self.channel))
        bot = self.bot
        self.assertEqual((bot.rolls_left, bot._local_extra_rolls_pending, bot.us_pulled_this_cycle), (0, 0, 0))
        self.assertTrue(bot.us_failed_this_cycle)
        self.assertEqual(status_dirty_fields(bot), set(), status_refresh_reasons(bot))

    async def test_bulk_us_is_counted_chunk_by_chunk(self):
        self.bot.bulk_us_enabled = True
        send_auto_us, sent = _send_auto_us(self.bot, [True, True, True])
        self.assertTrue(await send_auto_us(45, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['20', '20', '5'])
        self.assertEqual((self.bot.rolls_left, self.bot.us_pulled_this_cycle), (45, 45))

    async def test_a_missing_answer_stops_the_bulk_request_there(self):
        self.bot.bulk_us_enabled = True
        send_auto_us, sent = _send_auto_us(self.bot, [True, None, True])
        self.assertTrue(await send_auto_us(45, self.channel))
        bot = self.bot
        self.assertEqual(len(sent), 2)
        self.assertEqual((bot.rolls_left, bot.us_pulled_this_cycle, bot._us_unconfirmed), (40, 40, 20))


if __name__ == '__main__':
    unittest.main()


class UsLocalRollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_us_rolls_start_without_a_tu(self):
        import asyncio
        from tests.test_roll_window_production import _build_runtime, _Channel

        bot = _build_runtime()
        channel = _Channel()
        bot._main_channel = channel
        bot.command_pacer.minimum_delay = bot.command_pacer.maximum_delay = 0
        bot.rolling_enabled = True
        bot.roll_speed = 0
        bot.rolls_left = 3
        bot._local_extra_rolls_pending = 3
        clear_status_dirty(bot)
        send = channel.send

        async def send_with_picture(content, **kwargs):
            bot._rolls_received += content.startswith('$wa')
            return await send(content, **kwargs)

        channel.send = send_with_picture
        with mock.patch.object(mudae_bot, 'pause_interruptible_sleep', mock.AsyncMock(return_value=True)):
            await asyncio.wait_for(bot._runtime_check_status(bot, channel, '$', proceed_to_rolls=True), 20)
        self.assertNotIn('$tu', channel.sent)
        self.assertEqual(sum(1 for c in channel.sent if c.startswith('$wa')), 3, channel.sent)
        self.assertEqual(bot._local_extra_rolls_pending, 0)
