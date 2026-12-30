import asyncio
import datetime
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES
from mudae_core.claiming import (
    CLAIM_WINDOW_SECONDS,
    ClaimCandidate,
    claim_priority_delay,
    claim_priority_line,
    order_claim_candidates,
)
from mudae_core.config import validate_preset
from mudae_core.coordinator import ClaimCoordinator
from tests.test_kakera_snipe_ownership import _build_roll_message, _create_test_client


def candidate(message_id, value, is_series=False):
    return ClaimCandidate(SimpleNamespace(id=message_id), f"C{message_id}", value, is_series)


class ClaimPriorityRuleTests(unittest.TestCase):
    def test_wait_adds_the_account_delay_and_leaves_time_for_the_click(self):
        self.assertEqual(claim_priority_delay(30), 30)
        self.assertEqual(claim_priority_delay(30, 5), 35)
        self.assertEqual(claim_priority_delay(1), 1)
        for wait, delay in ((45, 0), (45, 5), (40, 60)):
            self.assertEqual(claim_priority_delay(wait, delay), CLAIM_WINDOW_SECONDS - 2)

    def test_wait_never_carries_a_ready_claim_past_its_reset(self):
        self.assertEqual(claim_priority_delay(30, 1, seconds_to_reset=12), 10)
        self.assertEqual(claim_priority_delay(30, 1, seconds_to_reset=1), 0)
        self.assertEqual(claim_priority_delay(30, 1, seconds_to_reset=-5), 0)
        self.assertEqual(claim_priority_delay(30, 1, seconds_to_reset=3000), 31)

    def test_series_go_first_then_value_then_the_newest(self):
        items = [candidate(1, 900), candidate(2, 80, True), candidate(3, 300), candidate(4, 120, True), candidate(5, 900)]
        self.assertEqual([item.message.id for item in order_claim_candidates(items)], [4, 2, 5, 1, 3])

    def test_line_names_the_choice_and_what_was_passed_over(self):
        self.assertEqual(claim_priority_line([candidate(1, 210)]), "Claim priority: chose C1 (210 ka), the only candidate.")
        self.assertEqual(
            claim_priority_line([candidate(1, 80, True), candidate(2, 210)]),
            "Claim priority: chose C1 (80 ka, series) over C2 (210 ka).")
        self.assertIn("and 3 more.", claim_priority_line([candidate(i, 1) for i in range(9)]))


class ClaimPrioritySettingTests(unittest.TestCase):
    def errors(self, **data):
        return [line for line in validate_preset(data) if "Claim Priority Wait" in line]

    def test_only_whole_seconds_from_1_to_45_are_accepted(self):
        for value in (1, 30, 45, "30"):
            self.assertEqual(self.errors(claim_priority_wait=value), [], value)
        self.assertEqual(self.errors(), [])
        for value in (0, -1, 46, 2.5, "", "soon", True, None):
            self.assertEqual(len(self.errors(claim_priority_wait=value)), 1, value)

    def test_every_preset_waits_30_seconds_unless_it_says_otherwise(self):
        self.assertEqual(_create_test_client()[0].claim_priority_wait, 30)
        for saved, used in ((1, 1), (45, 45), (0, 1), (99, 45), ("nope", 30), (None, 30)):
            self.assertEqual(_create_test_client(claim_priority_wait=saved)[0].claim_priority_wait, used, saved)

    def test_it_is_listed_everywhere_a_setting_has_to_be(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn("claim_priority_wait", LIVE_CONFIG_ATTRIBUTES)
        example = json.loads((root / "presets.example.json").read_text(encoding="utf-8"))
        self.assertEqual([preset["claim_priority_wait"] for preset in example.values()], [30] * len(example))
        self.assertIn("'claim_priority_wait'", (root / "desktop/settings.ts").read_text(encoding="utf-8"))
        self.assertIn('"claim_priority_wait"', (root / "android/generate_schema.py").read_text(encoding="utf-8"))


class ClaimPriorityRuntimeTests(unittest.IsolatedAsyncioTestCase):
    """Rolls go through the real on_message; only the clock is held."""

    def setUp(self):
        # Finished rolls are remembered for the whole process.
        coordinator = mock.patch.object(mudae_bot, "_claim_coordinator", ClaimCoordinator())
        coordinator.start()
        self.addCleanup(coordinator.stop)
        self.waits, self.logs, self.claims = [], [], []
        self.time_up = asyncio.Event()
        self.awake = True
        self.messages, self.taken = {}, {}

        async def sleep(client, seconds, abort_on_pause=True):
            if seconds >= 10:
                self.waits.append(seconds)
                await self.time_up.wait()
            return self.awake
        for patch in (
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", sleep),
            mock.patch.object(mudae_bot.BotLogger, "log", side_effect=lambda text, *a, **k: self.logs.append(str(text))),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def client(self, **options):
        options = {"claim_emojis": ["heart"], "min_kakera": 1000, "kakera_snipe_mode": True,
                   "kakera_snipe_threshold": 200, "series_snipe_mode": True, "series_wishlist": ["Touhou"],
                   "wishlist": ["Reimu"], **options}
        bot, channel = _create_test_client(**options)
        bot.loop = asyncio.get_running_loop()
        bot._claim_evidence_event = asyncio.Event()
        bot.claim_right_available, bot.rt_available = True, False
        bot.next_claim_reset_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=40)

        async def fetch(message_id):
            return self.messages[message_id]
        channel.fetch_message = fetch
        return bot, channel

    async def roll(self, bot, channel, message_id, name, value, series="Other", owner=None, age=0, winner=None):
        owner = owner or SimpleNamespace(id=42, name="someone")
        message, button = _build_roll_message(channel, message_id, owner.id, owner.name, "heart")
        message.embeds[0].author.name = name
        message.embeds[0].description = f"{series}\n**{value}**<:kakera:123>"
        message.created_at -= datetime.timedelta(seconds=age)
        self.messages[message_id] = message

        async def click():
            self.claims.append((bot.user.name, name))
            pending = bot.pending_claim
            bot._runtime_record_claim_text_evidence(SimpleNamespace(
                id=pending["confirmation_min_id"] + 1, channel=channel,
                author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
                content=f"**{winner or bot.user.name}** and **{name}** are now married!",
            ))
        button.click.side_effect = click
        await bot.events["on_message"](message)
        await asyncio.sleep(0)
        return message

    async def finish(self):
        self.time_up.set()
        for _ in range(8):
            pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            if not pending:
                return
            await asyncio.wait(pending, timeout=2)

    def names(self):
        return [name for _, name in self.claims]

    async def test_the_most_valuable_character_of_the_wait_is_claimed(self):
        bot, channel = self.client(snipe_delay=3)
        for message_id, name, value in ((1, "Low", 210), (2, "High", 640), (3, "Middle", 350), (4, "Cheap", 199)):
            await self.roll(bot, channel, message_id, name, value)
        self.assertEqual(self.names(), [])
        self.assertEqual(len(self.waits), 1)
        self.assertAlmostEqual(self.waits[0], 33.15, delta=0.11)
        await self.finish()
        self.assertEqual(self.names(), ["High"])
        self.assertFalse(bot.claim_right_available)
        self.assertIsNone(bot._claim_priority)
        self.assertTrue(any("chose High (640 ka) over Middle (350 ka), Low (210 ka)." in line for line in self.logs), self.logs)

    async def test_a_wished_character_is_claimed_at_once_and_ends_the_choice(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Low", 900)
        await self.roll(bot, channel, 2, "Reimu", 60)
        self.assertEqual(self.names(), ["Reimu"])
        await self.finish()
        self.assertEqual(self.names(), ["Reimu"])
        self.assertTrue(any("1 candidate(s) left alone, the claim is already used." in line for line in self.logs), self.logs)

    async def test_a_wished_character_never_waits_for_being_in_a_series_too(self):
        for snipe_mode in (True, False):
            with self.subTest(snipe_mode=snipe_mode):
                self.claims.clear()
                bot, channel = self.client(snipe_mode=snipe_mode)
                await self.roll(bot, channel, 10 + snipe_mode, "Reimu", 60, "Touhou Project")
                self.assertEqual(self.names(), ["Reimu"])
                self.assertEqual(self.waits, [])

    async def test_a_series_match_goes_before_a_more_valuable_one(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Rich", 900)
        await self.roll(bot, channel, 2, "Cirno", 80, "Touhou Project")
        self.assertEqual(self.names(), [])
        await self.finish()
        self.assertEqual(self.names(), ["Cirno"])

    async def test_the_next_best_is_claimed_when_the_best_was_taken_meanwhile(self):
        bot, channel = self.client()
        best = await self.roll(bot, channel, 1, "Best", 900)
        await self.roll(bot, channel, 2, "Second", 400)
        best.embeds[0].footer = SimpleNamespace(text="Belongs to someone")
        best.components = []
        await self.finish()
        self.assertEqual(self.names(), ["Second"])

    async def test_the_next_best_is_tried_when_someone_else_wins_the_click(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Best", 900, winner="somebody else")
        await self.roll(bot, channel, 2, "Second", 400)
        await self.finish()
        self.assertEqual(self.names(), ["Best", "Second"])
        self.assertFalse(bot.claim_right_available)
        self.assertEqual(sum(line.startswith("Snipe Verification") for line in self.logs), 2, self.logs)

    async def test_a_roll_seen_twice_is_one_candidate(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Only", 400)
        await bot.events["on_message"](self.messages[1])
        await self.finish()
        self.assertEqual(self.names(), ["Only"])
        self.assertTrue(any("chose Only (400 ka), the only candidate." in line for line in self.logs), self.logs)

    async def test_nothing_waits_while_the_claim_is_used(self):
        bot, channel = self.client()
        bot.claim_right_available = False
        await self.roll(bot, channel, 1, "Rich", 900)
        self.assertIsNone(bot._claim_priority)
        self.assertEqual((self.waits, self.names()), ([], []))

    async def test_restore_goes_to_the_best_candidate_its_own_rules_allow(self):
        bot, channel = self.client(auto_rt_enabled=True, rt_min_kakera=500)
        bot.claim_right_available, bot.rt_available = False, True
        await self.roll(bot, channel, 1, "Below", 400)
        self.assertIsNone(bot._claim_priority)
        await self.roll(bot, channel, 2, "Good", 600)
        await self.roll(bot, channel, 3, "Better", 700)
        self.assertEqual([item.name for item in bot._claim_priority["items"]], ["Good", "Better"])

    async def test_a_pause_drops_the_wait_and_the_next_roll_starts_another(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Before", 400)
        self.awake = False
        await self.finish()
        self.assertEqual(self.names(), [])
        self.assertIsNone(bot._claim_priority)
        self.awake = True
        await self.roll(bot, channel, 2, "After", 300)
        await self.finish()
        self.assertEqual(self.names(), ["After"])

    async def test_an_expired_button_is_not_clicked(self):
        bot, channel = self.client()
        await self.roll(bot, channel, 1, "Old", 900, age=50)
        await self.roll(bot, channel, 2, "Fresh", 300)
        await self.finish()
        self.assertEqual(self.names(), ["Fresh"])

    async def test_a_claim_about_to_reset_is_not_kept_waiting(self):
        bot, channel = self.client()
        bot.next_claim_reset_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=17)
        await self.roll(bot, channel, 1, "Now", 400)
        self.assertAlmostEqual(self.waits[0], 15.1, delta=0.4)

    async def test_rolls_made_by_hand_wait_too_but_not_their_kakera(self):
        bot, channel = self.client(reactive_snipe_on_own_rolls=True, min_kakera=300, kakera_snipe_mode=False)
        self.assertTrue(bot.enable_reactive_self_snipe)
        await self.roll(bot, channel, 1, "Fine", 310, owner=bot.user)
        await self.roll(bot, channel, 2, "Finer", 320, owner=bot.user)
        await self.roll(bot, channel, 3, "Poor", 290, owner=bot.user)
        self.assertEqual(self.names(), [])
        crystal, button = _build_roll_message(channel, 4, bot.user.id, bot.user.name, client=bot)
        await bot.events["on_message"](crystal)
        button.click.assert_awaited()
        await self.finish()
        self.assertEqual(self.names(), ["Finer"])

    async def test_a_batch_keeps_rolling_during_the_wait_and_stops_for_the_claim(self):
        bot, channel = self.client(rolling_enabled=True, reactive_snipe_on_own_rolls=True, min_kakera=300)
        bot.is_actively_rolling = True
        await self.roll(bot, channel, 1, "Fine", 310, owner=bot.user)
        await self.roll(bot, channel, 2, "Finer", 320, owner=bot.user)
        self.assertFalse(bot.interrupt_rolling)
        await self.finish()
        self.assertEqual(self.names(), ["Finer"])
        self.assertEqual((bot.interrupt_rolling, bot._roll_interrupt_reason), (True, "claim-attempt"))

    async def test_a_wished_roll_of_a_batch_is_claimed_at_once(self):
        bot, channel = self.client(rolling_enabled=True, reactive_snipe_on_own_rolls=True, min_kakera=300)
        bot.is_actively_rolling = True
        await self.roll(bot, channel, 1, "Fine", 310, owner=bot.user)
        await self.roll(bot, channel, 2, "Reimu", 50, owner=bot.user)
        self.assertEqual(self.names(), ["Reimu"])

    async def test_with_instant_self_claim_off_a_batch_is_kept_until_its_end(self):
        bot, channel = self.client(rolling_enabled=True, reactive_snipe_on_own_rolls=False, min_kakera=300)
        bot.is_actively_rolling = True
        await self.roll(bot, channel, 1, "Fine", 310, owner=bot.user)
        self.assertIsNone(bot._claim_priority)
        self.assertEqual([message.id for message in bot.collected_rolls], [1])

    async def test_the_end_of_a_hybrid_batch_chooses_without_waiting_longer(self):
        bot, channel = self.client(rolling_enabled=True, reactive_snipe_on_own_rolls=True, min_kakera=300)
        bot.is_actively_rolling = True
        await self.roll(bot, channel, 1, "Fine", 310, owner=bot.user)
        await self.roll(bot, channel, 2, "Finer", 320, owner=bot.user)
        finish = inspect.getclosurevars(bot._runtime_start_roll_commands).nonlocals["finish_claim_priority"]
        await finish()
        self.assertEqual(self.names(), ["Finer"])
        await finish()
        await self.finish()
        self.assertEqual(self.names(), ["Finer"])

    async def test_two_accounts_do_not_claim_the_same_character(self):
        first, channel = self.client()
        second, _ = self.client()
        second.user = SimpleNamespace(id=7002, name="other-bot", display_name="other-bot")
        for bot in (first, second):
            bot._main_channel = channel
        best = await self.roll(first, channel, 1, "Best", 900)
        await second.events["on_message"](best)
        other = await self.roll(second, channel, 2, "Second", 400)
        await first.events["on_message"](other)
        await self.finish()
        self.assertEqual(sorted(self.names()), ["Best", "Second"])


if __name__ == "__main__":
    unittest.main()
