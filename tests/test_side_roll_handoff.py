"""Side rolls: an alt rolls for the main when the main found nothing.

The fakes below stand in for running accounts (the real handles live in
mudae_bot.py and wrap a Discord client). All ids are made up.
"""

import asyncio
import inspect
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES, configure_client
from mudae_core.config import validate_preset
from mudae_core.coordinator import ClaimCoordinator, SideRollCoordinator, normalize_max_sides
from tests.test_kakera_snipe_ownership import _create_test_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = {"side_rolls_for_main": False, "side_rolls_max_per_reset": 1, "side_claim_leftovers": False}


class FakeMain:
    def __init__(self, key="main-1", name="main", group="Preset A", channel_id=111,
                 enabled=True, max_sides=1, leftovers=False, user_id=9001):
        self.key = key
        self.name = name
        self.group = group
        self.account_index = 1
        self.channel_id = channel_id
        self.user_id = user_id
        self.claim_available = True
        self.reset_key = "reset-1"
        self.enabled = enabled
        self.max_sides = max_sides
        self.leftovers = leftovers
        # Cards the Main's own rules would claim (by name).
        self.wants = set()
        self.claim_coordinator = ClaimCoordinator()

    def options(self):
        return {"enabled": self.enabled, "max_sides": self.max_sides, "leftovers": self.leftovers}

    def claim_open(self):
        return self.claim_available

    def claim_reset_key(self):
        return self.reset_key

    def is_ready(self):
        return True

    def is_paused(self):
        return False

    def is_rolling(self):
        return False

    def rolls_left(self):
        return 0

    def judge(self, handoff, message_id, card):
        """What the Main's on_message does with a card a Side rolled."""
        claimed = False
        if self.claim_available and card in self.wants and self.claim_coordinator.reserve_claim(message_id):
            self.claim_coordinator.mark_completed(message_id)
            self.claim_available = False
            claimed = True
        handoff.record_main_decision(message_id, claimed, card if claimed else None)
        return claimed


class FakeSide:
    def __init__(self, main, key, name, *, rolls=("Rem",), rolls_left=None, order=1,
                 channel_id=None, paused=False, rolling=False, fails=False, user_id=None):
        self.main = main
        self.key = key
        self.name = name
        self.group = main.group
        # Token order: the main is token 1, so alt N is token N + 1.
        self.account_index = order + 1
        self.channel_id = main.channel_id if channel_id is None else channel_id
        self.user_id = user_id or (abs(hash(key)) % 10000 + 10)
        self.cards = list(rolls)
        self._rolls_left = len(self.cards) if rolls_left is None else rolls_left
        self.paused = paused
        self.rolling = rolling
        self.fails = fails
        self.sent = []
        self.self_claimed = []
        self.wants = set()
        self.claim_available = True

    def is_ready(self):
        return True

    def is_paused(self):
        return self.paused

    def is_rolling(self):
        return self.rolling

    def rolls_left(self):
        return self._rolls_left

    async def run_handoff_rolls(self, handoff):
        if self.fails:
            raise RuntimeError("gateway closed")
        for index, card in enumerate(self.cards):
            if handoff.should_stop() or self._rolls_left <= 0:
                break
            self._rolls_left -= 1
            message_id = "{}-{}".format(self.key, index)
            self.sent.append(card)
            assert handoff.is_side_roll(self.user_id, self.channel_id)
            handoff.note_side_roll()
            self.main.judge(handoff, message_id, card)
            # Leftovers: only after the Main passed, with the Side's own rules.
            if (handoff.claim_leftovers and handoff.main_decision(message_id) is False
                    and self.claim_available and card in self.wants
                    and self.main.claim_coordinator.reserve_claim(message_id)):
                self.claim_available = False
                self.self_claimed.append(card)
            await asyncio.sleep(0)


def run(coro):
    return asyncio.run(coro)


class SideRollHandoffTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = SideRollCoordinator()
        self.lines = []

    def log(self, message, level="INFO"):
        self.lines.append((level, message))

    def handoff(self, main, **kwargs):
        return run(self.coordinator.run_for_main(main, log=self.log, **kwargs))

    def register(self, *handles):
        for handle in handles:
            self.coordinator.register(handle)

    def test_main_with_no_claim_asks_its_side_and_claims_from_the_side_roll(self):
        main = FakeMain()
        main.wants = {"Rem"}
        side = FakeSide(main, "side-a", "alt 1", rolls=("Ram", "Rem", "Emilia"))
        self.register(main, side)

        summary = self.handoff(main)

        self.assertEqual(summary["asked"], ["alt 1"])
        self.assertEqual(summary["claimed"], "Rem")
        self.assertFalse(main.claim_available)
        # The Side stopped rolling as soon as the Main claimed.
        self.assertEqual(side.sent, ["Ram", "Rem"])
        self.assertEqual(side.self_claimed, [])
        self.assertIn(("CLAIM", "Side rolls: the main found nothing, asking alt 1 to roll."), self.lines)
        self.assertIsNone(self.coordinator.handoff_for_main(main.key))
        self.assertIsNone(self.coordinator.handoff_for_side(side.key))

    def test_option_off_does_nothing(self):
        main = FakeMain(enabled=False)
        side = FakeSide(main, "side-a", "Alt")
        self.register(main, side)
        summary = self.handoff(main)
        self.assertEqual(summary, {"asked": [], "claimed": None, "reason": "off"})
        self.assertEqual(side.sent, [])
        self.assertEqual(self.lines, [])

    def test_used_claim_means_no_handoff(self):
        main = FakeMain()
        main.claim_available = False
        side = FakeSide(main, "side-a", "Alt")
        self.register(main, side)
        self.assertEqual(self.handoff(main)["reason"], "claim-used")
        self.assertEqual(side.sent, [])

    def test_side_without_rolls_is_skipped_and_the_next_side_is_used(self):
        main = FakeMain(max_sides=2)
        main.wants = {"Rem"}
        empty = FakeSide(main, "side-a", "Empty", rolls_left=0, order=1)
        second = FakeSide(main, "side-b", "Second", rolls=("Rem",), order=2)
        self.register(main, second, empty)

        summary = self.handoff(main)

        self.assertEqual(summary["asked"], ["Second"])
        self.assertEqual(summary["claimed"], "Rem")
        self.assertEqual(empty.sent, [])
        self.assertTrue(any("Empty skipped, it has no rolls left" in line for _, line in self.lines))

    def test_second_side_rolls_when_the_first_found_nothing(self):
        main = FakeMain(max_sides=2)
        main.wants = {"Rem"}
        first = FakeSide(main, "side-a", "First", rolls=("Ram",), order=1)
        second = FakeSide(main, "side-b", "Second", rolls=("Rem",), order=2)
        self.register(main, first, second)

        summary = self.handoff(main)

        self.assertEqual(summary["asked"], ["First", "Second"])
        self.assertEqual(summary["claimed"], "Rem")
        self.assertEqual(first.sent, ["Ram"])
        self.assertEqual(second.sent, ["Rem"])

    def test_max_sides_per_reset_is_respected_across_calls(self):
        main = FakeMain(max_sides=1)
        first = FakeSide(main, "side-a", "First", rolls=("Ram",), order=1)
        second = FakeSide(main, "side-b", "Second", rolls=("Rem",), order=2)
        self.register(main, first, second)

        self.assertEqual(self.handoff(main)["asked"], ["First"])
        self.assertEqual(second.sent, [])
        # Another batch ends in the same claim window: the limit still holds.
        self.assertEqual(self.handoff(main)["reason"], "limit")
        self.assertEqual(second.sent, [])
        # After the claim reset a new window starts.
        main.reset_key = "reset-2"
        self.assertEqual(self.handoff(main)["asked"], ["Second"])

    def test_stops_when_the_main_claim_window_resets_mid_roll(self):
        main = FakeMain(max_sides=3)
        first = FakeSide(main, "side-a", "First", rolls=("A", "B", "C"))
        second = FakeSide(main, "side-b", "Second", rolls=("D",), order=2)
        original_judge = main.judge

        def judge_and_reset(handoff, message_id, card):
            result = original_judge(handoff, message_id, card)
            if card == "A":
                main.reset_key = "reset-2"
            return result

        main.judge = judge_and_reset
        self.register(main, first, second)

        summary = self.handoff(main)

        self.assertEqual(first.sent, ["A"])
        self.assertEqual(second.sent, [])
        self.assertEqual(summary["reason"], "claim-window-changed")

    def test_a_failing_side_does_not_stop_the_main_or_the_next_side(self):
        main = FakeMain(max_sides=2)
        main.wants = {"Rem"}
        broken = FakeSide(main, "side-a", "Broken", fails=True, order=1)
        good = FakeSide(main, "side-b", "Good", rolls=("Rem",), order=2)
        self.register(main, broken, good)

        summary = self.handoff(main)

        self.assertEqual(summary["asked"], ["Broken", "Good"])
        self.assertEqual(summary["claimed"], "Rem")
        self.assertTrue(any(level == "WARN" and "Broken could not roll" in line
                            for level, line in self.lines))
        self.assertIsNone(self.coordinator.handoff_for_side(broken.key))

    def test_ineligible_sides_paused_rolling_or_other_channel(self):
        main = FakeMain(max_sides=5)
        paused = FakeSide(main, "s1", "Paused", paused=True)
        busy = FakeSide(main, "s2", "Busy", rolling=True)
        elsewhere = FakeSide(main, "s3", "Elsewhere", channel_id=222)
        self.register(main, paused, busy, elsewhere)

        summary = self.handoff(main)

        self.assertEqual(summary["asked"], [])
        self.assertEqual(summary["reason"], "no-side")
        text = " ".join(line for _, line in self.lines)
        self.assertIn("is paused", text)
        self.assertIn("is in its own rolling session", text)
        self.assertIn("is not in this channel", text)
        self.assertIn("no alt can roll for it now", text)

    def test_side_never_claims_for_itself_unless_leftovers_is_on(self):
        main = FakeMain(leftovers=False)
        side = FakeSide(main, "side-a", "Alt", rolls=("Ram",))
        side.wants = {"Ram"}
        self.register(main, side)
        self.handoff(main)
        self.assertEqual(side.self_claimed, [])

        main2 = FakeMain(key="main-2", group="Preset B", leftovers=True)
        side2 = FakeSide(main2, "side-b", "Alt2", rolls=("Ram",))
        side2.wants = {"Ram"}
        coordinator = SideRollCoordinator()
        coordinator.register(main2)
        coordinator.register(side2)
        run(coordinator.run_for_main(main2, log=self.log))
        self.assertEqual(side2.self_claimed, ["Ram"])
        self.assertTrue(main2.claim_available)

    def test_leftovers_never_take_a_card_the_main_claimed(self):
        main = FakeMain(leftovers=True)
        main.wants = {"Rem"}
        side = FakeSide(main, "side-a", "Alt", rolls=("Rem",))
        side.wants = {"Rem"}
        self.register(main, side)
        self.handoff(main)
        self.assertFalse(main.claim_available)
        self.assertEqual(side.self_claimed, [])

    def test_alts_of_another_preset_are_not_used(self):
        main = FakeMain()
        other_main = FakeMain(key="main-2", group="Preset B")
        foreign = FakeSide(other_main, "side-x", "alt 1")
        self.register(main, other_main, foreign)
        self.assertEqual(self.coordinator.sides_for(main), [])
        self.assertEqual(self.coordinator.sides_for(other_main), [foreign])
        self.assertIs(self.coordinator.resolve_main(foreign), other_main)

    def test_only_the_first_token_is_a_main(self):
        main = FakeMain()
        side = FakeSide(main, "side-a", "alt 1")
        self.register(main, side)
        self.assertIsNone(self.coordinator.resolve_main(main))
        self.assertIs(self.coordinator.resolve_main(side), main)
        # An alt has no alts of its own.
        self.assertEqual(self.coordinator.sides_for(side), [])

    def test_alts_are_asked_in_token_order(self):
        main = FakeMain(max_sides=3)
        third = FakeSide(main, "side-c", "alt 3", rolls=("C",), order=3)
        first = FakeSide(main, "side-a", "alt 1", rolls=("A",), order=1)
        second = FakeSide(main, "side-b", "alt 2", rolls=("B",), order=2)
        self.register(main, third, first, second)
        self.assertEqual(self.coordinator.sides_for(main), [first, second, third])
        self.assertEqual(self.handoff(main)["asked"], ["alt 1", "alt 2", "alt 3"])

    def test_no_running_main_means_no_link(self):
        orphan_main = FakeMain()
        side = FakeSide(orphan_main, "side-a", "alt 1")
        self.register(side)
        self.assertIsNone(self.coordinator.resolve_main(side))

    def test_unregistering_a_side_closes_its_handoff(self):
        main = FakeMain()
        side = FakeSide(main, "side-a", "Alt")
        self.register(main, side)
        seen = {}

        async def roll(handoff):
            seen["handoff"] = handoff
            self.coordinator.unregister(side)
            self.assertTrue(handoff.should_stop())

        side.run_handoff_rolls = roll
        self.handoff(main)
        self.assertTrue(seen["handoff"].closed)
        self.assertEqual(self.coordinator.accounts(), [main])

    def test_a_hanging_side_is_abandoned_and_the_next_side_rolls(self):
        main = FakeMain(max_sides=2)
        main.wants = {"Rem"}
        hung = FakeSide(main, "side-a", "Hung", order=1)
        good = FakeSide(main, "side-b", "Good", rolls=("Rem",), order=2)

        async def never_finishes(handoff):
            await asyncio.Event().wait()

        hung.run_handoff_rolls = never_finishes
        self.register(main, hung, good)
        summary = self.handoff(main, timeout_seconds=0.05)
        self.assertEqual(summary["asked"], ["Hung", "Good"])
        self.assertEqual(summary["claimed"], "Rem")
        self.assertTrue(any("took too long" in line for _, line in self.lines))

    def test_a_side_that_disconnects_mid_roll_releases_the_main_at_once(self):
        main = FakeMain()
        side = FakeSide(main, "side-a", "Gone")

        async def disconnect(handoff):
            self.coordinator.unregister(side)
            await asyncio.Event().wait()

        side.run_handoff_rolls = disconnect
        self.register(main, side)
        summary = self.handoff(main, timeout_seconds=30)
        self.assertEqual(summary["asked"], ["Gone"])
        self.assertTrue(any("stopped while rolling" in line for _, line in self.lines))

    def test_handoff_rejects_rolls_from_other_users_or_channels(self):
        main = FakeMain()
        side = FakeSide(main, "side-a", "Alt", user_id=5555)
        self.register(main, side)
        captured = {}

        async def roll(handoff):
            captured["side"] = handoff.is_side_roll(5555, main.channel_id)
            captured["other_user"] = handoff.is_side_roll(6666, main.channel_id)
            captured["other_channel"] = handoff.is_side_roll(5555, 999)
            captured["active"] = self.coordinator.handoff_for_main(main.key) is handoff

        side.run_handoff_rolls = roll
        self.handoff(main)
        self.assertEqual(captured, {"side": True, "other_user": False, "other_channel": False, "active": True})


class SideRollSettingsTests(unittest.TestCase):
    OPTIONS = {
        "bot_name": "MudaRemote", "claim_emojis": [], "kakera_emojis": [],
        "sphere_emojis": [], "slash_available": True,
    }

    def configured(self, **preset):
        client = SimpleNamespace(hourly_tu_refresh=False)
        configure_client(client, "test", {"channel_id": 1, **preset}, **self.OPTIONS)
        return client

    def test_defaults_are_off(self):
        client = self.configured()
        self.assertEqual({key: getattr(client, key) for key in SETTINGS}, SETTINGS)

    def test_values_are_loaded_and_live_updatable(self):
        client = self.configured(side_rolls_for_main=True, side_rolls_max_per_reset=3, side_claim_leftovers=True)
        self.assertEqual((client.side_rolls_for_main, client.side_rolls_max_per_reset, client.side_claim_leftovers),
                         (True, 3, True))
        self.assertEqual(self.configured(side_rolls_max_per_reset=99).side_rolls_max_per_reset, 10)
        self.assertEqual(normalize_max_sides("x"), 1)
        for key in SETTINGS:
            self.assertIn(key, LIVE_CONFIG_ATTRIBUTES)

    def test_validation(self):
        base = {"prefix": "!", "mudae_prefix": "$", "roll_command": "wa",
                "claim_interval": 180, "roll_interval": 60, "max_dk_power": 100}
        self.assertEqual(validate_preset(dict(base), require_runtime=False), [])
        self.assertEqual(validate_preset(dict(base, side_rolls_for_main=True, side_rolls_max_per_reset=10,
                                              side_claim_leftovers=True), require_runtime=False), [])
        for bad in ({"side_rolls_max_per_reset": 0}, {"side_rolls_max_per_reset": 11},
                    {"side_rolls_max_per_reset": True}, {"side_rolls_max_per_reset": "2"},
                    {"side_rolls_for_main": "yes"}, {"side_claim_leftovers": 1}):
            with self.subTest(bad=bad):
                self.assertTrue(validate_preset(dict(base, **bad), require_runtime=False))

    def test_editor_schema_and_example_expose_the_settings(self):
        with open(os.path.join(ROOT, "mudae_preset_editor.py"), encoding="utf-8") as handle:
            editor = handle.read()
        with open(os.path.join(ROOT, "android", "generate_schema.py"), encoding="utf-8") as handle:
            schema = handle.read()
        with open(os.path.join(ROOT, "presets.example.json"), encoding="utf-8") as handle:
            example = json.load(handle)["Example"]
        for key, default in SETTINGS.items():
            self.assertIn('"{}": {}'.format(key, default), editor)
            self.assertIn('"{}"'.format(key), schema)
            self.assertEqual(example[key], default)
        self.assertIn('self.add_checkbox(\n            claim_frame.content, "side_rolls_for_main"', editor)


class SideRollBotWiringTests(unittest.TestCase):
    def setUp(self):
        patches = (
            mock.patch.multiple(
                mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                _mobile_runtime_stop_event=threading.Event(), _side_roll_coordinator=SideRollCoordinator(),
            ),
            mock.patch.object(mudae_bot.BotLogger, "log"),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def account(self, index, count=2, **options):
        bot, _channel = _create_test_client(
            _source_preset_name="Shared", _account_index=index, _account_count=count, **options)
        # The fake client's run returns at once, which unregisters it; register it again.
        mudae_bot._side_roll_coordinator.register(bot._account_link)
        return bot

    def test_tokens_of_one_preset_are_linked_as_main_and_alt(self):
        main = self.account(1, side_rolls_for_main=True, side_rolls_max_per_reset=2)
        alt = self.account(2)
        coordinator = mudae_bot._side_roll_coordinator
        self.assertEqual((main._account_link.name, alt._account_link.name), ("main", "alt 1"))
        self.assertIs(coordinator.resolve_main(alt._account_link), main._account_link)
        self.assertEqual(coordinator.sides_for(main._account_link), [alt._account_link])
        self.assertEqual(main._account_link.options(), {"enabled": True, "max_sides": 2, "leftovers": False})
        self.assertIsNotNone(alt._account_link.roll_for_main)

    def test_option_off_asks_no_alt(self):
        main = self.account(1)
        alt = self.account(2)
        alt._account_link.run_handoff_rolls = mock.AsyncMock()
        summary = asyncio.run(mudae_bot._side_roll_coordinator.run_for_main(main._account_link, log=lambda *_: None))
        self.assertEqual(summary["reason"], "off")
        alt._account_link.run_handoff_rolls.assert_not_called()

    def test_hooks_are_in_place(self):
        source = inspect.getsource(mudae_bot.run_bot)
        batch = source[source.index("async def start_roll_commands"):source.index("async def roll_for_main")]
        self.assertIn("await ask_sides_to_roll_for_main()", batch)
        self.assertIn("handoff_for_side(_account_link_key(client)) is not None", batch)
        handler = source[source.index("async def on_message(message)"):]
        self.assertIn("await judge_side_roll_for_main(main_handoff, message)", handler)
        self.assertIn("await process_own_roll_for_main(side_handoff, message)", handler)
        self.assertLess(handler.index("judge_side_roll_for_main"), handler.index('roll_context = "normal-self"'))


if __name__ == "__main__":
    unittest.main()
