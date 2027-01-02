"""Claim the best roll on the real bot wiring: claim, $rt and the round driver (fakes only)."""

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from tests.test_kakera_snipe_ownership import _build_roll_message, _create_test_client


class BestRollWiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.channel = _create_test_client()
        self.bot.claim_right_available = False
        self.bot.rt_available = True
        self.bot.auto_rt_enabled = True
        self.bot.min_kakera = 300
        self.bot.rt_min_kakera = 150
        self.bot.wishlist = []
        # The claim coordinator is process-wide: a fresh roll id for each test.
        BestRollWiringTests.next_id = getattr(BestRollWiringTests, "next_id", 99300) + 1
        self.message, _ = _build_roll_message(self.channel, BestRollWiringTests.next_id,
                                              self.bot.user.id, self.bot.user.name)
        self.message.embeds[0].description = "Re:Zero\n**170**<:kakera:1>"
        self.claim_button = SimpleNamespace(emoji=SimpleNamespace(name="\U0001f496"), disabled=False,
                                            custom_id="claim", click=mock.AsyncMock())
        self.message.components = [SimpleNamespace(children=[self.claim_button])]
        self.channel.fetch_message = mock.AsyncMock(return_value=self.message)
        self.bot.cached_messages = [self.message]
        self.logs = []
        original_send = self.channel.send

        async def send_and_ack(content, **kwargs):
            sent = await original_send(content, **kwargs)
            if str(content).endswith("rt"):
                # Mudae's check mark on the $rt command.
                payload = SimpleNamespace(message_id=sent.id, user_id=mudae_bot.TARGET_BOT_ID,
                                          emoji=SimpleNamespace(name="✅"))
                asyncio.get_running_loop().call_later(
                    0.05, lambda: asyncio.ensure_future(self.bot.events["on_raw_reaction_add"](payload)))
            return sent

        self.channel.send = send_and_ack
        # The shared fake loop drops tasks; the claim click and the round driver need real ones.
        tasks = []

        def create_task(coroutine):
            task = asyncio.get_running_loop().create_task(coroutine)
            tasks.append(task)
            return task

        self.bot.loop.create_task = create_task
        self.addCleanup(lambda: [task.cancel() for task in tasks])
        cells = dict(zip(self.bot._runtime_claim_character.__code__.co_freevars,
                         self.bot._runtime_claim_character.__closure__))
        cells["verify_snipe_outcome"].cell_contents = mock.AsyncMock(return_value=mudae_bot.ClaimOutcome.SUCCESS)

    def capture_logs(self):
        return mock.patch.object(mudae_bot.BotLogger, "log",
                                 side_effect=lambda text, *a, **k: self.logs.append(str(text)))

    async def claim(self, seconds_left=30):
        with self.capture_logs():
            return await asyncio.wait_for(self.bot._runtime_claim_best_roll(
                self.message.id, self.channel.id, "Rem", 170, time.monotonic() + seconds_left), 5)

    def sent_rt(self):
        return [text for text in self.channel.sent if str(text).endswith("rt")]

    async def test_claim_available_claims_without_rt(self):
        self.bot.claim_right_available = True
        self.assertTrue(await self.claim())
        self.assertEqual(self.sent_rt(), [])
        self.claim_button.click.assert_awaited()
        self.assertIn("Nothing met the minimum this round: claiming the best roll, Rem (170 ka).", self.logs)

    async def test_no_claim_rt_minimum_met_sends_rt_then_claims(self):
        self.assertTrue(await self.claim())
        self.assertEqual(len(self.sent_rt()), 1)
        self.claim_button.click.assert_awaited()
        self.assertTrue(any("claiming the best roll with $rt, Rem (170 ka)" in line for line in self.logs), self.logs)

    async def test_zero_rt_minimum_never_rt(self):
        self.bot.rt_min_kakera = 0
        self.assertFalse(await self.claim())
        self.assertEqual(self.sent_rt(), [])
        self.claim_button.click.assert_not_awaited()
        self.assertIn("Nothing met the minimum this round: not claiming Rem (170 ka), the claim is used.", self.logs)

    async def test_below_rt_minimum_or_auto_rt_off(self):
        for change, why in ((dict(rt_min_kakera=200), "below the $rt minimum of 200"),
                            (dict(auto_rt_enabled=False), "Use $rt Automatically is off")):
            with self.subTest(why=why):
                self.setUp()
                for key, value in change.items():
                    setattr(self.bot, key, value)
                self.assertFalse(await self.claim())
                self.assertEqual(self.sent_rt(), [])
                self.claim_button.click.assert_not_awaited()
                self.assertTrue(any(line.endswith("$rt was not used: " + why + ".") for line in self.logs), self.logs)

    async def test_too_late_in_the_window(self):
        self.assertFalse(await self.claim(seconds_left=3))
        self.assertEqual(self.sent_rt(), [])
        self.assertTrue(any("too late in the roll's claim window for $rt" in line for line in self.logs), self.logs)

    async def test_claimed_or_uncached_roll_is_left(self):
        self.bot.claim_right_available = True
        self.bot.cached_messages = []
        self.assertFalse(await self.claim())
        self.claim_button.click.assert_not_awaited()
        self.assertTrue(any("the roll is no longer cached" in line for line in self.logs), self.logs)

    async def test_round_driver_claims_the_best_roll_after_the_batch(self):
        self.bot.claim_right_available = True
        self.bot.claim_best_when_nothing_qualifies = True
        self.bot.claim_best_when = "every round"
        self.bot.is_actively_rolling = False
        with mock.patch.object(mudae_bot._best_roll, "DRIVER_STEP_SECONDS", 0.05), self.capture_logs():
            self.bot._runtime_note_best_roll(self.message, "Rem", 170, False, False)
            for _ in range(100):
                if self.claim_button.click.await_count:
                    break
                await asyncio.sleep(0.05)
        # the round settles for ROUND_SETTLE_SECONDS before it claims
        self.claim_button.click.assert_awaited()
        self.assertEqual(self.sent_rt(), [])

    async def test_round_driver_stands_down_after_a_qualifying_roll(self):
        self.bot.claim_right_available = True
        self.bot.claim_best_when_nothing_qualifies = True
        self.bot.claim_best_when = "every round"
        self.bot.is_actively_rolling = False
        with mock.patch.object(mudae_bot._best_roll, "DRIVER_STEP_SECONDS", 0.05), self.capture_logs():
            self.bot._runtime_note_best_roll(self.message, "Wanted", 500, True, False)
            # a later roll of the same batch joins the stood-down round
            self.bot._runtime_note_best_roll(self.message, "Rem", 170, False, False)
            await asyncio.sleep(mudae_bot._best_roll.ROUND_SETTLE_SECONDS + 0.5)
        self.claim_button.click.assert_not_awaited()

    def test_hooks_are_in_place(self):
        claim_vars = self.bot._runtime_claim_character.__code__.co_freevars
        self.assertIn("note_character_claimed", claim_vars)
        self.assertIn("verify_snipe_outcome", claim_vars)


if __name__ == "__main__":
    unittest.main()
