"""Max perks inside the bot: events in, commands out, and who waits for whom."""

import asyncio
import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import mudae_bot
from mudae_core.account_state import AccountStateStore
from mudae_core.perk_upgrade import _Turns
from mudae_core.totals import SPHERES
from tests.max_perks_mudae import MaxPerksMudae
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client

MUDAE = mudae_bot.TARGET_BOT_ID
HAREM = {"Alpha Made Up": 20_000, "Beta Made Up": 200, "Gamma": 30_000}


class WiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lines = []
        self.accounts = 0

        async def sleep(_client, _seconds, *_args, **_kwargs):
            await asyncio.sleep(0)
            return True

        def log(text, _preset=None, _level="INFO", *_more):
            self.lines.append(text)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = AccountStateStore(os.path.join(folder.name, "state.json"))
        for patch in (mock.patch.object(mudae_bot.BotLogger, "log", log),
                      mock.patch.object(mudae_bot, "_account_state_store", store),
                      mock.patch.object(mudae_bot, "pause_interruptible_sleep", sleep)):
            patch.start()
            self.addCleanup(patch.stop)

    def make(self, stock=40_000, harem=HAREM, script=None, **options):
        """A started account whose commands, lists, messages and reactions go through the bot's own event functions."""
        bot, _rolls = _create_test_client(**options)
        upgrader = bot.max_perks.upgrader
        upgrader.key = str(bot.user.id)
        self.accounts += 1
        upgrader.key += "-{}".format(self.accounts)
        channel = _Channel(5678, lambda: bot)
        bot._fetched_channels[5678] = channel
        upgrader._turns = _Turns()
        upgrader.question_timeout = upgrader.ack_timeout = upgrader.reader.reply_timeout = upgrader.reader.edit_timeout = 0.3
        bot._perk10_sphere_status_seen = True
        bot.account_totals.set_total(SPHERES, stock, "$tu")
        mudae = MaxPerksMudae(harem, stock, buys="skip", script=script, per_page=2, owner=str(bot.user.name))

        def as_message(message):
            return NS(id=message.id, channel=channel, author=NS(id=MUDAE, name="game bot", bot=True),
                      content=getattr(message, "content", ""), embeds=message.embeds, components=message.components,
                      flags=NS(value=0, ephemeral=False), reference=message.reference, interaction=None, mentions=[],
                      guild=channel.guild, created_at=datetime.datetime.now(datetime.timezone.utc), edited_at=None, type=None)

        class Events:
            """Stands where the made-up Mudae expects the upgrader: hands every event to the bot instead."""
            def on_message(_self, message, _text):
                asyncio.ensure_future(bot.events["on_message"](as_message(message)))

            def on_edit(_self, message):
                asyncio.ensure_future(bot.events["on_message_edit"](as_message(message), as_message(message)))

            def on_ack(_self, message_id):
                asyncio.ensure_future(bot.events["on_raw_reaction_add"](
                    NS(message_id=message_id, channel_id=5678, user_id=MUDAE, emoji=NS(name="✅"))))

            def on_refused(_self, message_id):
                asyncio.ensure_future(bot.events["on_raw_reaction_add"](
                    NS(message_id=message_id, channel_id=5678, user_id=MUDAE, emoji=NS(name="⛔"))))
        mudae.upgrader = Events()

        async def send(content, **_more):
            return await mudae.send(channel, content)
        channel.send = send
        upgrader.reader._click = mudae.click

        def create_task(coroutine):
            name = getattr(coroutine, "__qualname__", "")
            if name.startswith("MaxPerksService."):
                return asyncio.get_running_loop().create_task(coroutine)
            coroutine.close()
            return None
        bot.loop.create_task = create_task
        return bot, mudae

    async def settle(self, bot):
        if bot.max_perks._task is not None:
            await asyncio.wait_for(asyncio.shield(bot.max_perks._task), 5)

    def change(self, bot, **changes):
        bot.saved_here = {**getattr(bot, "saved_here", bot._preset_reload.active_preset), **changes}
        return bot._preset_reload.apply(dict(bot.saved_here))

    async def test_turning_it_on_maximizes_through_the_bots_own_events(self):
        for script in (None, {"yes": ["tick on the command"]}):
            bot, mudae = self.make(script=script)
            self.change(bot, auto_max_perks=True)
            await self.settle(bot)
            self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up $ Beta Made Up", "yes"], self.lines[-6:])
            self.assertEqual((bot.account_totals.spheres, mudae.stock), (200, 200))
            self.assertIn("Max perks: 2 character(s) finished", bot.max_perks.upgrader.status)
            self.assertTrue(any("after maximizing perks" in line for line in self.lines))

    async def test_the_owners_amount_starts_it_when_the_stock_is_read(self):
        bot, mudae = self.make(stock=29_800)
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertEqual(mudae.sent, [])
        self.change(bot, max_perks_min_spheres=29_800)
        await self.settle(bot)
        self.assertEqual(mudae.answers, ["yes"])
        # A new $tu looks again.
        bot, mudae = self.make(stock=29_800, auto_max_perks=True)
        bot.max_perks.schedule("$tu")
        await self.settle(bot)
        bot.account_totals.set_total(SPHERES, 30_000, "$tu")
        mudae.stock = 30_000
        bot.max_perks.schedule("$tu")
        await self.settle(bot)
        self.assertEqual(mudae.answers, ["yes"])

    async def press(self, bot, **changes):
        self.change(bot, max_perks_now_round=1, **changes)
        await self.until_idle(bot)

    async def until_idle(self, bot):
        for _ in range(400):
            await asyncio.sleep(0.005)
            if not bot.max_perks.upgrader.active and not bot.max_perks.upgrader._manual_in_flight:
                break

    async def test_the_now_button(self):
        bot, mudae = self.make(stock=600)
        await self.press(bot)
        self.assertEqual((mudae.answers, bot.account_totals.spheres), (["yes"], 0))
        bot, mudae = self.make()
        await self.press(bot, max_perks_min_spheres=1_000_000)
        self.assertEqual(mudae.answers, ["yes"])

    async def test_a_press_that_waits_takes_the_settings_of_when_it_starts(self):
        """Saving another setting meanwhile neither loses the press nor blocks the button."""
        for changes, answers, words in (
                ({"max_perks_min_spheres": 25_000}, ["yes"], "1 character(s) finished"),
                ({"max_perks_keep_spheres": 1_000}, ["n"], "only 4,000 are free")):
            with self.subTest(changes=changes):
                bot, mudae = self.make(stock=5_000, harem={"Alpha Made Up": 25_000})
                self.change(bot, max_perks_daily_cap=9)
                await self.settle(bot)
                self.lines.clear()
                bot.account_totals.set_total(SPHERES, None, "$tu")
                self.change(bot, max_perks_now_round=1)
                for _ in range(5):
                    await asyncio.sleep(0)
                self.change(bot, **changes)
                for _ in range(5):
                    await asyncio.sleep(0)
                self.assertEqual(mudae.sent, [])
                bot.account_totals.set_total(SPHERES, 5_000, "$tu")
                await self.until_idle(bot)
                self.assertEqual(mudae.answers, answers, self.lines)
                self.assertTrue(any(words in line for line in self.lines), self.lines)
                self.assertFalse(any("the settings changed" in line for line in self.lines), self.lines)

    async def test_perk_10_goes_first(self):
        bot, mudae = self.make()
        steps = []
        bot._perk10_task = object()
        wait = bot.max_perks._delay

        async def delay(seconds):
            steps.append((bot.max_perks._wait_to_start(), list(mudae.sent)))
            if len(steps) == 3:
                bot._perk10_task = None
            return await wait(seconds)
        bot.max_perks._delay = delay
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertEqual(steps[:3], [("perk 10 goes first", [])] * 3)
        self.assertEqual(mudae.answers, ["yes"])

    async def test_the_others_wait_while_it_runs(self):
        bot, mudae = self.make()
        seen = []
        send = mudae.send

        async def spy(channel, text):
            service = bot.max_perks
            seen.append((service.holds, service._others_busy(), service._busy()))
            return await send(channel, text)
        mudae.send = spy
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertEqual(set(seen), {(True, "maximizing perks", None)})
        self.assertFalse(bot.max_perks.holds)

    async def test_rolls_do_not_wait_for_the_whole_run(self):
        bot, mudae = self.make(script={"ask": [["the question"]]})
        ways = []
        send = mudae.send

        async def rolls_come(channel, text):
            if text.startswith("$oiall"):
                ways.append(asyncio.ensure_future(bot.max_perks.make_way()))
                await asyncio.sleep(0)
            return await send(channel, text)
        mudae.send = rolls_come
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertTrue(await ways[0])
        self.assertEqual((mudae.answers, bot.account_totals.spheres), (["n"], 40_000))
        self.assertIn("rolls are due", bot.max_perks.upgrader.status)

    async def test_a_changed_setting_ends_a_run(self):
        bot, mudae = self.make()
        send = mudae.send

        async def switch_off(channel, text):
            if text.startswith("$oiall"):
                self.change(bot, auto_max_perks=False)
            return await send(channel, text)
        mudae.send = switch_off
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertEqual((mudae.answers, bot.account_totals.spheres), (["n"], 40_000))

    async def test_nothing_starts_before_the_account_is_known(self):
        bot, mudae = self.make()
        bot.max_perks.upgrader.key = ""
        self.change(bot, auto_max_perks=True, max_perks_now_round=1)
        await asyncio.sleep(0.02)
        self.assertIsNone(bot.max_perks._task)
        self.assertEqual(mudae.sent, [])
        bot.max_perks.signed_in(bot.user.id)
        await self.settle(bot)
        self.assertEqual((bot.max_perks.upgrader.key, mudae.answers), (str(bot.user.id), ["yes"]))

    async def test_a_run_that_does_not_end_puts_the_rolls_off(self):
        bot, mudae = self.make()
        bot.max_perks.make_way = mock.AsyncMock(return_value=False)
        await bot._runtime_start_roll_commands(bot, bot._fetched_channels[5678], 1, False, False)
        self.assertEqual(mudae.sent, [])
        self.assertIn("rolls", mudae_bot.status_dirty_fields(bot))

    async def test_the_players_own_answer_ends_the_run(self):
        bot, mudae = self.make()
        channel = bot._fetched_channels[5678]
        send = mudae.send

        async def answer(where, text):
            if text in ("yes", "n"):
                raise AssertionError("the bot answered too")
            sent = await send(where, text)
            if text.startswith("$oiall"):
                async def by_hand():
                    while not bot.max_perks.upgrader._attempt.question_open:
                        await asyncio.sleep(0)
                    await bot.events["on_message"](NS(
                        id=77, channel=channel, author=NS(id=bot.user.id, name="me", bot=False), content="n", embeds=[],
                        components=[], flags=NS(value=0, ephemeral=False), reference=None, interaction=None, mentions=[],
                        guild=channel.guild, created_at=datetime.datetime.now(datetime.timezone.utc)))
                asyncio.ensure_future(by_hand())
            return sent
        mudae.send = answer
        self.change(bot, auto_max_perks=True)
        await self.settle(bot)
        self.assertIsNone(bot.account_totals.spheres)
        self.assertFalse(bot.max_perks.upgrader.active)


if __name__ == "__main__":
    unittest.main()
