"""Mudae answers `$us N` with a ✅ when it used exactly N stacked rolls, or with a text
("You don't have any/enough rolls stacked!") when it used none. Without either the rolls are
tried: «limited» at the first of them says there were none. No $tu is asked for it."""
import asyncio
import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

from mudae_core.status import clear_status_dirty, parse_saved_rolls_left, saved_rolls_refusal, status_dirty_fields, status_refresh_reasons
import mudae_bot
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
    said = {True: (True, None), False: (False, 'any'), None: (False, None)}
    if acks:
        inner['saved_rolls_answer'].cell_contents = mock.AsyncMock(side_effect=lambda *a, **k: said[next(answers)])
    inner['active_delay'].cell_contents = mock.AsyncMock(return_value=True)
    return cells, sent


PORTUGUESE_CARD = ('<:rollstack:633217516461883404> Stacks rolls: **9** ($us)\n'
                   '<:mudapin:633217444365729792> Mudapins: **2** ($mp)\n'
                   '<:rtcd:633217436992143361> $rt: **-1h** recarga')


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

    async def test_a_large_us_that_gave_nothing_lowers_the_next_step(self):
        for asked, cap in ((100, 20), (20, 100)):
            with self.subTest(asked=asked):
                self.setUp()
                send_auto_us, _ = _send_auto_us(self.bot, [None])
                await send_auto_us(asked, self.channel)
                await self._say(9100, f'**{self.bot.user.name}**, the roulette is limited to 10 uses per hour. **30** min left.')
                self.assertEqual((self.bot._us_unconfirmed, self.bot._us_batch_cap), (0, cap))

    async def test_refused_us_costs_nothing_and_rests_until_the_reset(self):
        send_auto_us, _ = _send_auto_us(self.bot, [False])
        self.assertFalse(await send_auto_us(10, self.channel))
        bot = self.bot
        self.assertEqual((bot.rolls_left, bot._local_extra_rolls_pending, bot.us_pulled_this_cycle), (0, 0, 0))
        self.assertTrue(bot.us_failed_this_cycle)
        self.assertEqual(status_dirty_fields(bot), set(), status_refresh_reasons(bot))

    async def test_bulk_us_is_counted_chunk_by_chunk(self):
        self.bot.us_batch_size = 20
        self.bot.bulk_us_enabled = True
        send_auto_us, sent = _send_auto_us(self.bot, [True, True, True])
        self.assertTrue(await send_auto_us(45, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['20', '20', '5'])
        self.assertEqual((self.bot.rolls_left, self.bot.us_pulled_this_cycle), (45, 45))

    async def test_a_missing_answer_stops_the_bulk_request_there(self):
        self.bot.us_batch_size = 20
        self.bot.bulk_us_enabled = True
        send_auto_us, sent = _send_auto_us(self.bot, [True, None, True])
        self.assertTrue(await send_auto_us(45, self.channel))
        bot = self.bot
        self.assertEqual(len(sent), 2)
        self.assertEqual((bot.rolls_left, bot.us_pulled_this_cycle, bot._us_unconfirmed), (40, 40, 20))

    async def test_a_hundred_go_into_one_command_by_default(self):
        self.bot.bulk_us_enabled = True
        send_auto_us, sent = _send_auto_us(self.bot, [True, True, True])
        self.assertTrue(await send_auto_us(250, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['100', '100', '50'])

    def _answers(self, answers, left=None):
        """send_auto_us with Mudae's answers to each $us and the number $lk shows."""
        send_auto_us, sent = _send_auto_us(self.bot, [])
        cells = _closure(send_auto_us)
        cells['saved_rolls_answer'].cell_contents = mock.AsyncMock(side_effect=answers)
        ask = cells['ask_saved_rolls_left'].cell_contents = mock.AsyncMock(return_value=left)
        return send_auto_us, sent, ask

    async def test_not_enough_stacked_takes_what_lk_shows(self):
        bot = self.bot
        send_auto_us, sent, ask = self._answers([(False, 'enough'), (True, None)], left=41)
        self.assertTrue(await send_auto_us(100, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['100', '41'])
        self.assertEqual((bot.rolls_left, bot.us_pulled_this_cycle, bot._us_unconfirmed), (41, 41, 0))
        self.assertTrue(bot.us_failed_this_cycle)  # the last ones: no more $us until the reset
        self.assertEqual(ask.await_count, 1)

    async def test_without_saved_rolls_us_rests_until_the_reset(self):
        enough, none = (False, 'enough'), (False, 'any')
        for answers, left, amounts, looks in (
                ([none], 50, ['100'], 0), ([enough], 0, ['100'], 1), ([enough, enough], 30, ['100', '30'], 1),
                ([enough, enough], None, ['100', '20'], 1)):
            with self.subTest(answers=answers, left=left):
                self.setUp()
                send_auto_us, sent, ask = self._answers(answers, left)
                self.assertFalse(await send_auto_us(100, self.channel))
                self.assertEqual(([c.rsplit(' ', 1)[1] for c in sent], ask.await_count), (amounts, looks))
                self.assertTrue(self.bot.us_failed_this_cycle)
                self.assertEqual((self.bot.rolls_left, self.bot._us_unconfirmed), (0, 0))

    async def test_smaller_steps_after_a_large_us_brought_nothing(self):
        bot = self.bot
        bot._us_batch_cap = 20             # set when a $us 100 without an answer gave no rolls
        send_auto_us, sent = _send_auto_us(bot, [True, True, True])
        self.assertTrue(await send_auto_us(60, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['20', '20', '20'])

    async def test_an_unreadable_lk_falls_back_to_twenty(self):
        send_auto_us, sent, _ = self._answers([(False, 'enough'), (True, None)])
        self.assertTrue(await send_auto_us(100, self.channel))
        self.assertEqual([c.rsplit(' ', 1)[1] for c in sent], ['100', '20'])
        self.assertEqual(self.bot.rolls_left, 20)
        self.assertFalse(self.bot.us_failed_this_cycle)  # more may be stacked

    async def _say(self, number, content='', title=None, author=mudae_bot.TARGET_BOT_ID, reply_to=None,
                   card='Rolls stacked: **1,661.7** ($us)'):
        embeds = [SimpleNamespace(title=title, description=card, fields=[], author=None,
                                  footer=None, image=None, thumbnail=None, color=None, url=None)] if title else []
        reference = SimpleNamespace(message_id=reply_to) if reply_to else None
        await self.bot.events['on_message'](SimpleNamespace(
            id=number, channel=self.channel, guild=None, author=SimpleNamespace(id=author, bot=True), content=content,
            embeds=embeds, components=[], interaction=None, interaction_metadata=None, reference=reference,
            created_at=datetime.datetime.now(datetime.timezone.utc)))
        await asyncio.sleep(0)

    async def test_only_the_answer_to_this_us_refuses_it(self):
        answer = _closure(_send_auto_us(self.bot, [])[0])['saved_rolls_answer'].cell_contents

        async def no_tick(*_args):
            await asyncio.sleep(30)

        _closure(answer)['await_mudae_command_ack'].cell_contents = no_tick
        self.bot.process_commands = mock.AsyncMock()
        text = "You don't have enough rolls stacked!"
        asking = asyncio.ensure_future(answer(1001, '$us 100', self.channel.id))
        await asyncio.sleep(0)
        await self._say(1, text, reply_to=5)     # to somebody else's command
        await self._say(2, text, author=77)      # not Mudae
        await self._say(3, '**somebody**, ' + text.lower())
        self.assertFalse(asking.done())
        await self._say(4, text, reply_to=1001)
        self.assertEqual(await asyncio.wait_for(asking, 2), (False, 'enough'))
        self.assertIsNone(self.bot._us_refusal_waiter)

    async def test_portuguese_refusal_without_a_reply_or_a_name(self):
        answer = _closure(_send_auto_us(self.bot, [])[0])['saved_rolls_answer'].cell_contents

        async def no_tick(*_args):
            await asyncio.sleep(30)

        _closure(answer)['await_mudae_command_ack'].cell_contents = no_tick
        self.bot.process_commands = mock.AsyncMock()
        asking = asyncio.ensure_future(answer(1001, '$us 10', self.channel.id))
        await asyncio.sleep(0)
        text = 'Você não tem stacks suficientes!'
        await self._say(1, text, reply_to=5)     # to somebody else's command
        await self._say(2, '**somebody**, ' + text.lower())
        self.assertFalse(asking.done())
        await self._say(3, text)
        self.assertEqual(await asyncio.wait_for(asking, 2), (False, 'enough'))

    async def test_portuguese_lk_card_is_read(self):
        ask = _closure(_send_auto_us(self.bot, [])[0])['ask_saved_rolls_left'].cell_contents
        asking = asyncio.ensure_future(ask(self.channel))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await self._say(9202, title=f'{self.bot.user.name} - Kakeraloots', card=PORTUGUESE_CARD)
        self.assertEqual(await asyncio.wait_for(asking, 2), 9)

    async def test_only_this_accounts_lk_card_is_read(self):
        ask = _closure(_send_auto_us(self.bot, [])[0])['ask_saved_rolls_left'].cell_contents
        asking = asyncio.ensure_future(ask(self.channel))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await self._say(9200, title='somebody else - Kakeraloots')
        self.assertFalse(asking.done())
        await self._say(9201, title=f'{self.bot.user.name} - Kakeraloots')
        self.assertEqual(await asyncio.wait_for(asking, 2), 1661)
        self.assertIsNone(self.bot._saved_rolls_waiter)


class SavedRollsTextTests(unittest.TestCase):
    def test_refusals(self):
        self.assertEqual(saved_rolls_refusal("You don't have enough rolls stacked!"), "enough")
        self.assertEqual(saved_rolls_refusal("**me**, you don\u2019t have any rolls stacked!"), "any")
        self.assertIsNone(saved_rolls_refusal("+10,169.4 rolls stacked"))
        self.assertEqual(saved_rolls_refusal("Você não tem stacks suficientes!"), "enough")
        self.assertIsNone(saved_rolls_refusal("Você não tem kakera suficiente!"))

    def test_card_numbers(self):
        for text, whole in (("Rolls stacked: **1,661.7** ($us)", 1661), ("Rolls stacked: **40**", 40), ("Rolls stacked: 0.7", 0),
                            ("Rolls stacked: **1,661** ($us)", 1661), ("Rolls stacked: 12,345.25", 12345), ("nothing", None),
                            (PORTUGUESE_CARD, 9), ("+10 stacks rolls\n+349 kakera", None)):
            self.assertEqual(parse_saved_rolls_left(text), whole, text)

    def test_the_batch_size_is_checked(self):
        from mudae_core.config import validate_preset
        def errors(value):
            return [line for line in validate_preset({"us_batch_size": value}) if "us_batch_size" in line]
        self.assertEqual((errors(100), errors(1)), ([], []))
        for bad in (0, 101, "x"):
            self.assertTrue(errors(bad), bad)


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
