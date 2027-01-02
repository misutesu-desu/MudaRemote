import asyncio
import datetime
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core import manual_commands as mc
from mudae_core.fast_setup import DEFAULT_FAST_SETUP_MESSAGE
from mudae_core.totals import KAKERA, SOURCE_MANUAL, SOURCE_TU, SPHERES
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


class Clock:
    def __init__(self):
        self.now = 50.0

    def __call__(self):
        return self.now


class CommandTests(unittest.TestCase):
    def test_classify(self):
        cases = {
            "$tu": (mc.TU, "tu"), "  $TU ": (mc.TU, "tu"),
            "$m": (mc.ROLL, "m"), "$wa": (mc.ROLL, "wa"), "$rt": (mc.RT, "rt"),
            "$givek <@1> 500": (mc.GIVEK, "givek"), "$givesp <@1> 100": (mc.GIVESP, "givesp"),
            "$give <@1>": (mc.GIVE, "give"), "$oi Name $ 10": (mc.OI, "oi"),
            "$oic A $ B $ 10": (mc.OIC, "oic"), "$oh": (mc.SPHERE_GAME, "oh"),
            "$oc 1": (mc.SPHERE_GAME, "oc"), "$oq": (mc.SPHERE_GAME, "oq"), "$ot": (mc.SPHERE_GAME, "ot"),
            "$dk": (mc.DK, "dk"), "$daily": (mc.DAILY, "daily"), "$us 5": (mc.US, "us"),
            "$mk": (mc.MK, "mk"), "$im Rem": (mc.OTHER, "im"),
            "hello there": (None, ""), "y please": (None, ""), "$": (None, ""),
        }
        for answer in ("y", "N", "yes", "no", "cancel", "$exit"):
            cases[answer] = (mc.ANSWER, answer.lower())
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(mc.classify_command(text), expected)
        self.assertEqual(mc.classify_command("!tu", "!"), (mc.TU, "tu"))
        self.assertEqual(mc.classify_command("!stats", "!", extra_tu_aliases=("stats",)), (mc.TU, "stats"))
        self.assertEqual(mc.classify_command("!custom", "!", "custom"), (mc.ROLL, "custom"))
        self.assertEqual(mc.mentioned_ids("$givek <@123> <@!456> 5"), ["123", "456"])

    def test_every_roll_pool_is_a_roll_whatever_the_preset_uses(self):
        for gender in "whm":
            for pool in ("", "x", "a", "g", "b"):
                with self.subTest(gender=gender, pool=pool):
                    self.assertEqual(mc.classify_command("$" + gender + pool, "$", "wa"), (mc.ROLL, gender + pool))


class MarriageTests(unittest.TestCase):
    def test_parse_marriage(self):
        cases = {
            "**Maliss** and **Satella** are now married!": ("Maliss", "Satella"),
            "> **Maliss** and **Yoruichi Shihoin** are now married! <3": ("Maliss", "Yoruichi Shihoin"),
            "Roll result\n**Maliss** and **Satella** are now married!": ("Maliss", "Satella"),
            "**Satella** is now married to **Maliss**": None,
            "$tu": None,
            "": None,
            None: None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(mc.parse_marriage(text), expected)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.ledger = mc.AppSendLedger(monotonic=self.clock)

    def test_confirmed_send_matches_only_its_id(self):
        token = self.ledger.expect(555, "$tu")
        self.assertTrue(self.ledger.confirm(token, 9))
        self.assertTrue(self.ledger.is_app_message(9, 555, "edited content"))
        self.assertFalse(self.ledger.is_app_message(10, 555, "$tu"))

    def test_pending_send_matches_normalized_content_in_its_channel(self):
        token = self.ledger.expect(555, "$tu")
        self.clock.now += mc.APP_SEND_MATCH_SECONDS - 1
        self.assertFalse(self.ledger.is_app_message(9, 777, "$tu"))
        self.assertTrue(self.ledger.is_app_message(10, 555, "  $TU "))
        self.assertFalse(self.ledger.confirm(token, 10))
        self.assertTrue(self.ledger.is_app_message(10, 555, "edited content"))
        self.assertFalse(self.ledger.is_app_message(11, 555, "$tu"))

    def test_expired_and_cancelled_sends_do_not_match(self):
        self.ledger.expect(555, "$tu")
        self.clock.now += mc.APP_SEND_MATCH_SECONDS + 1
        self.assertFalse(self.ledger.is_app_message(9, 555, "$tu"))
        token = self.ledger.expect(555, "$tu")
        self.ledger.cancel(token)
        self.assertFalse(self.ledger.is_app_message(10, 555, "$tu"))


class BusyWindowTests(unittest.TestCase):
    def test_busy_until_reply_or_timeout(self):
        clock = Clock()
        watch = mc.ManualCommandWatch(monotonic=clock)
        watch.begin(mc.GIVEK, "givek", 555, 1)
        self.assertIn("givek", watch.busy_reason())
        clock.now += mc.BUSY_SECONDS - 1
        self.assertIsNotNone(watch.busy_reason())
        clock.now += 1
        self.assertIsNone(watch.busy_reason())

        command = watch.begin(mc.DK, "dk", 555, 2, "$dk")
        self.assertIs(watch.current(), command)
        self.assertEqual(command.content, "$dk")
        self.assertIsNone(watch.on_bot_reply(777))
        self.assertIsNotNone(watch.busy_reason())
        self.assertIs(watch.on_bot_reply(555), command)
        self.assertTrue(command.replied)
        self.assertIsNone(watch.busy_reason())


class ManualCommandsBotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        log_patch = mock.patch.object(mudae_bot.BotLogger, "log")
        self.log = log_patch.start()
        self.addCleanup(log_patch.stop)
        for patch in (
            mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": directory.name}),
            mock.patch.multiple(
                mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                _mobile_runtime_stop_event=threading.Event(),
            ),
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=mock.AsyncMock(return_value=True)),
            mock.patch.object(mudae_bot.discord, "TextChannel", _Channel),
        ):
            patch.start()
            self.addCleanup(patch.stop)

        self.bot, self.roll_channel = _create_test_client(
            fast_setup=True, skip_initial_commands=True, _live_preset_push_only=True, snipe_channels=[9876],
        )
        self.bot.manual_watch = mc.ManualCommandWatch(monotonic=Clock())
        self.command_channel = _Channel(5678, lambda: self.bot)
        self.command_channel.name = "commands"
        self.bot._fetched_channels[self.command_channel.id] = self.command_channel

    async def receive(self, content, *, channel=None, author_id=None, message_id=9001, interaction=None):
        await self.bot.events["on_message"](SimpleNamespace(
            id=message_id, channel=channel or self.command_channel,
            author=SimpleNamespace(id=self.bot.user.id if author_id is None else author_id),
            content=content, created_at=datetime.datetime.now(datetime.timezone.utc),
            embeds=[], components=[], interaction=interaction,
        ))

    async def test_guarded_send_echoes_are_not_manual(self):
        original_send = self.command_channel.send

        async def send_with_echo(content):
            sent = await original_send(content)
            await self.receive(content, message_id=sent.id)
            self.assertIsNone(self.bot.manual_watch.current())
            return sent

        with mock.patch.object(self.command_channel, "send", new=send_with_echo):
            await self.bot.events["on_ready"]()
        self.assertEqual(self.command_channel.sent, [DEFAULT_FAST_SETUP_MESSAGE, "$setfooter", "$perstogglebutton 2"])
        await self.receive(DEFAULT_FAST_SETUP_MESSAGE, message_id=8001)
        self.assertIsNone(self.bot.manual_watch.current())
        await self.receive(DEFAULT_FAST_SETUP_MESSAGE, message_id=8004)
        self.assertEqual(self.bot.manual_watch.current().kind, mc.OTHER)

    async def test_cancelled_send_can_still_echo_once(self):
        send = self.bot.sphere_runtime._send
        with mock.patch.object(self.command_channel, "send", new=mock.AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await send(self.command_channel, "$oic")
        ledger = self.bot.app_sends
        self.assertTrue(ledger.is_app_message(1, self.command_channel.id, "$oic"))
        self.assertFalse(ledger.is_app_message(2, self.command_channel.id, "$oic"))

    async def test_guarded_send_cancels_failed_records_and_preserves_outcomes(self):
        send = self.bot.sphere_runtime._send
        for returned, expected in ((False, False), (None, True)):
            with self.subTest(returned=returned), mock.patch.object(
                self.command_channel, "send", new=mock.AsyncMock(return_value=returned),
            ):
                self.assertIs(await send(self.command_channel, "$oic"), expected)
                self.assertFalse(self.bot.app_sends.is_app_message(9001, self.command_channel.id, "$oic"))
        error = RuntimeError("send failed")
        with mock.patch.object(self.command_channel, "send", new=mock.AsyncMock(side_effect=error)):
            with self.assertRaises(RuntimeError) as raised:
                await send(self.command_channel, "$oic")
        self.assertIs(raised.exception, error)
        self.assertFalse(self.bot.app_sends.is_app_message(9001, self.command_channel.id, "$oic"))

    async def test_manual_oic_marks_spheres_unknown_and_waits_for_reply_in_its_channel(self):
        totals = self.bot.account_totals
        totals.set_total(KAKERA, 50000, SOURCE_TU)
        totals.set_total(SPHERES, 900, SOURCE_TU)
        await self.receive("$oic A $ B $ 10")
        self.assertIsNone(totals.spheres)
        self.assertEqual(totals.snapshot()["spheres_source"], SOURCE_MANUAL)
        self.assertEqual(totals.kakera, 50000)
        self.assertIn("$oic", self.bot.manual_watch.busy_reason())
        self.log.assert_any_call(
            "saw your $oic - spheres unknown until the next $tu", self.bot.preset_name, "INFO", self.bot,
        )
        await self.receive("Reply elsewhere", channel=self.roll_channel, author_id=mudae_bot.TARGET_BOT_ID)
        self.assertIsNotNone(self.bot.manual_watch.busy_reason())
        await self.receive("Reply in command channel", author_id=mudae_bot.TARGET_BOT_ID)
        self.assertIsNone(self.bot.manual_watch.busy_reason())
        self.assertEqual(self.command_channel.sent, [])
        self.assertEqual(self.roll_channel.sent, [])

    async def test_manual_givek_and_answer_in_snipe_channel(self):
        totals = self.bot.account_totals
        totals.set_total(KAKERA, 50000, SOURCE_TU)
        totals.set_total(SPHERES, 900, SOURCE_TU)
        snipe_channel = _Channel(9876, lambda: self.bot)
        await self.receive("$givek <@1> 20", channel=snipe_channel)
        self.assertIsNone(totals.kakera)
        self.assertEqual(totals.snapshot()["kakera_source"], SOURCE_MANUAL)
        self.assertEqual(totals.spheres, 900)
        self.log.assert_any_call(
            "saw your $givek - kakera unknown until the next $tu", self.bot.preset_name, "INFO", self.bot,
        )
        before = totals.snapshot()
        await self.receive("no", channel=snipe_channel, message_id=9002)
        self.assertEqual(self.bot.manual_watch.current().kind, mc.ANSWER)
        self.assertEqual(totals.snapshot(), before)
        self.assertEqual(snipe_channel.sent, [])

    async def test_fast_setup_retries_after_manual_reply(self):
        await self.receive("$oic A $ B $ 10")
        original_create_task = self.bot.loop.create_task
        health_tasks = []

        def capture_health_task(coroutine):
            if coroutine.__name__ == "health_monitor_task":
                health_tasks.append(coroutine)
                self.addCleanup(coroutine.close)
                return None
            return original_create_task(coroutine)

        with mock.patch.object(self.bot.loop, "create_task", side_effect=capture_health_task):
            await self.bot.events["on_ready"]()
        self.assertEqual(self.command_channel.sent, [])
        self.assertIsNone(getattr(self.bot, "fast_setup_runner", None))
        self.assertEqual(len(health_tasks), 1)

        await self.receive("Confirmed", author_id=mudae_bot.TARGET_BOT_ID)
        self.assertIsNone(self.bot.manual_watch.busy_reason())
        self.assertEqual(self.command_channel.sent, [])

        with mock.patch.object(self.bot, "is_closed", side_effect=[False, False, True]), mock.patch.object(
            mudae_bot.asyncio, "sleep", new=mock.AsyncMock(),
        ):
            await health_tasks[0]
        self.assertEqual(self.command_channel.sent, [DEFAULT_FAST_SETUP_MESSAGE, "$setfooter", "$perstogglebutton 2"])
        self.assertEqual(self.bot.fast_setup_runner.record()["state"], "sent")
        self.assertEqual(self.roll_channel.sent, [])

    def tu_reply(self):
        return (
            f"**{self.bot.user.name}**, you can claim now!\n"
            "You have **3** rolls left. Next rolls reset in **40** min.\n"
            "$rt is available!\n2 $dk available\n$daily is on cooldown."
        )

    async def test_reply_to_a_hand_sent_tu_is_kept_for_the_status_check(self):
        # Asked for: read the $tu the player sends, so extra $us rolls are seen.
        await self.receive("$tu", message_id=9101)
        await self.receive(self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9102)
        self.assertEqual(self.bot._manual_tu_snapshot[0], self.tu_reply())

    async def test_hand_sent_tu_keeps_the_power_revision_it_was_read_at(self):
        await self.receive("$tu", message_id=9106)
        self.bot.dk_power_revision = 7
        await self.receive(self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9107)
        self.bot.dk_power_revision = 8
        self.assertEqual(self.bot._manual_tu_snapshot[2], 7)

    async def test_hand_sent_tu_in_another_channel_of_the_same_server_is_kept(self):
        # Reported: a $tu typed in a channel the bot does not use made the bot send
        # its own $tu right after, though Mudae's status is the same server-wide.
        lounge = _Channel(4545, lambda: self.bot)
        await self.receive("$tu", channel=lounge, message_id=9110)
        await self.receive(self.tu_reply(), channel=lounge, author_id=mudae_bot.TARGET_BOT_ID, message_id=9111)
        self.assertEqual(self.bot._manual_tu_snapshot[0], self.tu_reply())

    async def test_tu_reply_without_a_hand_sent_tu_is_not_kept(self):
        await self.receive(self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9103)
        self.assertIsNone(self.bot._manual_tu_snapshot)

    async def test_hand_sent_tu_answered_in_another_channel_is_not_kept(self):
        await self.receive("$tu", message_id=9104)
        await self.receive(
            self.tu_reply(), channel=self.roll_channel, author_id=mudae_bot.TARGET_BOT_ID, message_id=9105,
        )
        self.assertIsNone(self.bot._manual_tu_snapshot)

    async def claim_message(self, owner, **extra):
        self.bot.claim_right_available = True
        for name, value in extra.items():
            setattr(self.bot, name, value)
        await self.receive(
            f"**{owner}** and **Satella** are now married!",
            author_id=mudae_bot.TARGET_BOT_ID, message_id=9201,
        )

    async def test_claim_made_by_hand_marks_the_claim_used(self):
        await self.claim_message(self.bot.user.name)
        self.assertFalse(self.bot.claim_right_available)
        self.log.assert_any_call(
            "saw your claim of Satella - claim marked used", self.bot.preset_name, "INFO", self.bot,
        )

    async def test_claim_of_someone_else_is_ignored(self):
        await self.claim_message("Someone Else")
        self.assertTrue(self.bot.claim_right_available)

    async def test_claim_while_the_app_claims_is_ignored(self):
        await self.claim_message(self.bot.user.name, is_claiming=True)
        self.assertTrue(self.bot.claim_right_available)
        await self.claim_message(self.bot.user.name, is_claiming=False, pending_claim={"character": "Satella"})
        self.assertTrue(self.bot.claim_right_available)
        self.bot.pending_claim = None

    async def test_claim_in_a_server_the_bot_does_not_use_is_ignored(self):
        # Same rule as the hand-sent $tu: only the server the bot plays in counts.
        self.bot.claim_right_available = True
        elsewhere = _Channel(4444, lambda: self.bot)
        elsewhere.guild = SimpleNamespace(id=888)
        await self.receive(
            f"**{self.bot.user.name}** and **Satella** are now married!",
            channel=elsewhere, author_id=mudae_bot.TARGET_BOT_ID, message_id=9203,
        )
        self.assertTrue(self.bot.claim_right_available)

    async def test_claim_already_known_to_be_used_logs_nothing(self):
        self.bot.claim_right_available = False
        await self.receive(
            f"**{self.bot.user.name}** and **Satella** are now married!",
            author_id=mudae_bot.TARGET_BOT_ID, message_id=9202,
        )
        self.assertFalse(any("claim marked used" in str(call) for call in self.log.call_args_list))

    def slash_tu(self):
        return SimpleNamespace(name="tu", user=SimpleNamespace(id=self.bot.user.id))

    async def test_hand_sent_slash_tu_is_kept(self):
        await self.receive(
            self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9106, interaction=self.slash_tu(),
        )
        self.assertEqual(self.bot._manual_tu_snapshot[0], self.tu_reply())

    async def test_reply_to_the_bots_own_slash_tu_is_not_kept(self):
        # The bot sends /tu itself; reading that reply as the player's made every
        # $tu start another status pass and the bot spammed $tu and rolls.
        future = asyncio.get_running_loop().create_future()
        self.bot._tu_response_future = future
        self.bot._tu_response_channel_id = self.command_channel.id
        await self.receive(
            self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9107, interaction=self.slash_tu(),
        )
        self.assertEqual(future.result(), self.tu_reply())
        self.assertIsNone(self.bot._manual_tu_snapshot)

    async def test_late_reply_to_the_bots_own_slash_tu_is_not_kept(self):
        self.bot._own_slash_tu_sent = (self.command_channel.id, time.monotonic())
        await self.receive(
            self.tu_reply(), author_id=mudae_bot.TARGET_BOT_ID, message_id=9108, interaction=self.slash_tu(),
        )
        self.assertIsNone(self.bot._manual_tu_snapshot)

    async def test_slash_tu_in_a_server_the_bot_does_not_use_is_not_kept(self):
        elsewhere = _Channel(4444, lambda: self.bot)
        elsewhere.guild = SimpleNamespace(id=888)
        await self.receive(
            self.tu_reply(), channel=elsewhere, author_id=mudae_bot.TARGET_BOT_ID, message_id=9109,
            interaction=self.slash_tu(),
        )
        self.assertIsNone(self.bot._manual_tu_snapshot)


if __name__ == "__main__":
    unittest.main()
