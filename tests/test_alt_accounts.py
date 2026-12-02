"""The accounts of one profile as the roll hand-off sees them, and the hand-off
run through two real ``run_bot`` runtimes (main and alt 1) on one event loop.

Every token, id and name here is made up; nothing talks to Discord.
"""

import asyncio
import datetime
import inspect
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core import alt_roll_claim as arc
from mudae_core.runtime import prepare_active_presets
from tests.test_roll_window_production import _Bot, _Loop

CHANNEL_ID = 123
PROFILE = {"channel_id": CHANNEL_ID, "token": "made-up-main", "tokens": ["made-up-main", "made-up-alt-a", "made-up-alt-b"]}


def links_for(profile, name="Farm"):
    """One link per running account, built from the expanded presets like run_bot does."""
    links = []
    for account_name, data in prepare_active_presets([name], {name: profile}):
        client = SimpleNamespace(target_channel_id=data.get("channel_id"))
        links.append(mudae_bot._ProfileAccountLink(client, account_name, data))
    return links


class LinkTests(unittest.TestCase):
    def test_first_token_is_the_main_and_extra_tokens_are_alts_in_order(self):
        main, alt_a, alt_b = links_for(PROFILE)
        self.assertEqual({main.profile, alt_a.profile, alt_b.profile}, {"Farm"})
        self.assertEqual([link.account_index for link in (main, alt_a, alt_b)], [1, 2, 3])
        self.assertEqual([link.label for link in (main, alt_a, alt_b)], ["the main", "alt 1", "alt 2"])
        self.assertEqual(len({main.key, alt_a.key, alt_b.key}), 3)
        self.assertEqual(main.channel_id, CHANNEL_ID)

    def test_registry_keeps_profiles_apart(self):
        accounts = arc.ProfileAccounts()
        farm = links_for(PROFILE)
        other = links_for({"channel_id": CHANNEL_ID, "token": "made-up-solo"}, "Solo")
        for link in reversed(farm + other):
            accounts.register(link)
        self.assertEqual(accounts.accounts("Farm"), farm)
        self.assertEqual(accounts.siblings(other[0]), [], "a one-token profile has nobody to offer to")
        self.assertIs(accounts.main_of(farm[2]), farm[0])

    def test_precheck_says_why(self):
        (link,) = links_for({"channel_id": CHANNEL_ID, "token": "made-up-solo"}, "Solo")
        self.assertEqual(link.alt_roll_precheck(), "is not connected")
        link.judge_alt_roll = object()
        link.client.is_ready = lambda: True
        link.client.user = SimpleNamespace(id=7)
        link.client.key_limit_hit = False
        link.client.claim_right_available = True
        self.assertIsNone(link.alt_roll_precheck())
        for attribute, value, reason in (
                ("is_paused", True, "is paused"),
                ("claim_right_available", False, "has no claim now"),
                ("is_claiming", True, "is busy claiming"),
                ("is_actively_rolling", True, "is rolling its own batch")):
            with self.subTest(attribute=attribute):
                saved = getattr(link.client, attribute, None)
                setattr(link.client, attribute, value)
                self.assertEqual(link.alt_roll_precheck(), reason)
                setattr(link.client, attribute, saved)

    def test_judge_runs_on_the_accounts_own_loop(self):
        (link,) = links_for({"channel_id": CHANNEL_ID, "token": "made-up-solo"}, "Solo")
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        try:
            link.client.loop = loop
            ran_on = []
            done = threading.Event()

            async def judge(*_args):
                ran_on.append(asyncio.get_running_loop())
                done.set()

            link.judge_alt_roll = judge

            async def ask():
                return link.start_alt_roll_judge(1, CHANNEL_ID, "alt 1", "Rem")

            self.assertTrue(asyncio.run(ask()))
            self.assertTrue(done.wait(5))
            self.assertEqual(ran_on, [loop])
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.close()


# ---------------------------------------------------------------------------
# Two real runtimes (main and alt 1 of one profile)
# ---------------------------------------------------------------------------

def build_account(index, user_id, name, **settings):
    bot = _Bot()
    bot.user = SimpleNamespace(id=user_id, name=name, display_name=name)
    data = {
        "token": "made-up", "prefix": "!", "channel_id": CHANNEL_ID, "roll_command": "wa", "min_kakera": 100,
        "delay_seconds": 0, "mudae_prefix": "$", "key_mode": False, "start_delay": 0, "snipe_mode": False,
        "snipe_delay": 0, "wishlist": [], "series_wishlist": [], "roll_speed": 1.0, "rolling": True,
        "reactive_snipe_on_own_rolls": False, "auto_mk_enabled": False, "claim_emojis": ["heart"],
        "_source_preset_name": "Farm", "_account_index": index, "_account_count": 2,
    }
    data.update(settings)
    mudae_bot._mobile_runtime_stop_event.clear()
    with mock.patch.object(mudae_bot.commands, "Bot", return_value=bot):
        mudae_bot.run_bot(preset_name="Farm" if index == 1 else f"Farm #{index}", preset_data=data,
                          log_function=lambda *_args, **_kwargs: None)
    bot.loop = _Loop()
    return bot


def roll_message(message_id, roller, name, kakera):
    button = SimpleNamespace(emoji=SimpleNamespace(name="heart"), custom_id=f"{message_id}_heart",
                             disabled=False, style=SimpleNamespace(value=2))
    button.click = mock.AsyncMock()
    embed = SimpleNamespace(
        author=SimpleNamespace(name=name), image=SimpleNamespace(url="https://example.invalid/x.png"),
        thumbnail=None, description=f"Some Series\n**{kakera}**<:kakera:123>", footer=SimpleNamespace(text=None),
        color=None,
    )
    message = SimpleNamespace(
        id=message_id, channel=SimpleNamespace(id=CHANNEL_ID), author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
        content="", created_at=datetime.datetime.now(datetime.timezone.utc), embeds=[embed],
        components=[SimpleNamespace(children=[button])], mentions=[],
        interaction=SimpleNamespace(user=SimpleNamespace(id=roller.user.id, name=roller.user.name), name="wa"),
    )
    return message, button


def on_message_helper(bot, name):
    return inspect.getclosurevars(bot.events["on_message"]).nonlocals[name]


class RuntimeHandOff(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.saved_board, self.saved_accounts = mudae_bot._alt_roll_board, mudae_bot._profile_accounts
        mudae_bot._alt_roll_board = arc.AltRollBoard()
        mudae_bot._profile_accounts = arc.ProfileAccounts()
        self.logs = []
        self.log_patch = mock.patch.object(mudae_bot.BotLogger, "log",
                                           side_effect=lambda message, *a, **k: self.logs.append(str(message)))
        self.log_patch.start()

    async def asyncTearDown(self):
        self.log_patch.stop()
        mudae_bot._alt_roll_board, mudae_bot._profile_accounts = self.saved_board, self.saved_accounts

    def accounts(self, main_claim, alt_claim, **settings):
        main = build_account(1, 5001, "MainUser", **settings)
        alt = build_account(2, 5002, "AltUser", **settings)
        for bot, claim in ((main, main_claim), (alt, alt_claim)):
            bot.loop = asyncio.get_running_loop()
            bot.is_ready = lambda: True
            bot.claim_right_available = claim
            bot.rt_available = False
            bot.command_pacer.minimum_delay = bot.command_pacer.maximum_delay = 0
            mudae_bot._profile_accounts.register(bot._alt_claim_link)
        return main, alt

    def mudae_confirms(self, button, name, *bots):
        """Mudae answers the click with the marriage line for whoever clicked."""
        async def married():
            for bot in bots:
                pending = bot.pending_claim
                if pending and pending.get("message_id") is not None:
                    bot._runtime_record_claim_text_evidence(SimpleNamespace(
                        id=pending["confirmation_min_id"] + 1, channel=SimpleNamespace(id=CHANNEL_ID),
                        author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
                        content=f"**{bot.user.name}** and **{name}** are now married!",
                    ))
        button.click.side_effect = married

    async def drain(self, rounds=40):
        for _ in range(rounds):
            pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            if not pending:
                return
            await asyncio.wait(pending, timeout=0.2)

    async def test_off_by_default_nothing_is_offered(self):
        main, alt = self.accounts(main_claim=False, alt_claim=True)
        message, button = roll_message(9001, main, "Rem", 300)
        alt.cached_messages = [message]
        await on_message_helper(main, "offer_own_roll_to_alts")(message, (main.user.id, main.user.name))
        await on_message_helper(alt, "offer_own_roll_to_main")(message, (main.user.id, main.user.name))
        await self.drain()
        self.assertIsNone(mudae_bot._alt_roll_board.get(message.id))
        button.click.assert_not_awaited()

    async def test_alt_claims_a_good_roll_the_main_cannot_claim(self):
        main, alt = self.accounts(main_claim=False, alt_claim=True, alts_claim_main_rolls=True,
                                  main_claims_alt_rolls_mode="prefer the main")
        message, button = roll_message(9002, main, "Rem", 300)
        alt.cached_messages = [message]
        self.mudae_confirms(button, "Rem", main, alt)
        await on_message_helper(main, "offer_own_roll_to_alts")(message, (main.user.id, main.user.name))
        await self.drain()
        button.click.assert_awaited_once()
        self.assertEqual(mudae_bot._alt_roll_board.state(message.id), arc.CLAIMED)
        self.assertTrue(any("claiming Rem rolled by the main" in line for line in self.logs), self.logs)
        self.assertTrue(any("left Rem for alt 1" in line for line in self.logs), self.logs)
        self.assertIn(message.id, main.processed_claim_messages)

    async def test_main_claims_a_good_roll_of_the_alt_in_smart_mode(self):
        main, alt = self.accounts(main_claim=True, alt_claim=False, main_claims_alt_rolls=True)
        message, button = roll_message(9003, alt, "Rem", 300)
        main.cached_messages = [message]
        self.mudae_confirms(button, "Rem", main, alt)
        left = await on_message_helper(alt, "offer_own_roll_to_main")(message, (alt.user.id, alt.user.name))
        await self.drain()
        self.assertTrue(left, "the alt leaves the roll to the main")
        button.click.assert_awaited_once()
        self.assertTrue(any("claimed by the main (smart: alt 1 has no claim)" in line for line in self.logs),
                        self.logs)
        # The alt's own claim paths leave it alone afterwards.
        self.assertFalse(await alt._runtime_claim_character(alt, message.channel, message, kakera_value=300))
        button.click.assert_awaited_once()

    async def test_a_roll_passed_for_a_passing_reason_is_offered_again(self):
        main, alt = self.accounts(main_claim=False, alt_claim=True, alts_claim_main_rolls=True,
                                  main_claims_alt_rolls_mode="prefer the main")
        message, button = roll_message(9006, main, "Rem", 300)
        alt.cached_messages = [message]
        self.mudae_confirms(button, "Rem", main, alt)
        alt.is_claiming = True  # busy with another claim for a moment
        await on_message_helper(main, "offer_own_roll_to_alts")(message, (main.user.id, main.user.name))
        for _ in range(5):
            await asyncio.sleep(0.05)
        button.click.assert_not_awaited()
        self.assertTrue(any("nobody took Rem yet (no alt can take it now: alt 1 is busy claiming)" in line
                            for line in self.logs), self.logs)
        alt.is_claiming = False
        await self.drain(rounds=80)
        button.click.assert_awaited_once()
        self.assertEqual(mudae_bot._alt_roll_board.state(message.id), arc.CLAIMED)

    async def test_nobody_with_a_claim_nobody_clicks(self):
        main, alt = self.accounts(main_claim=False, alt_claim=False, alts_claim_main_rolls=True)
        message, button = roll_message(9004, main, "Rem", 300)
        alt.cached_messages = [message]
        await on_message_helper(main, "offer_own_roll_to_alts")(message, (main.user.id, main.user.name))
        await self.drain()
        button.click.assert_not_awaited()
        self.assertTrue(any("Not claiming Rem (rolled by the main, 300 ka): nobody of this profile can claim it now" in line
                            for line in self.logs), self.logs)

    async def test_a_roll_below_everyones_minimum_is_left_alone(self):
        main, alt = self.accounts(main_claim=False, alt_claim=True, alts_claim_main_rolls=True)
        message, button = roll_message(9005, main, "Nobody", 20)
        alt.cached_messages = [message]
        await on_message_helper(main, "offer_own_roll_to_alts")(message, (main.user.id, main.user.name))
        await self.drain()
        button.click.assert_not_awaited()
        self.assertIsNone(mudae_bot._alt_roll_board.get(message.id))


if __name__ == "__main__":
    unittest.main()
