import asyncio
import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


class AutoDivorceReplyTests(unittest.IsolatedAsyncioTestCase):
    """Other players rolling in the channel must not make an auto-divorce give up."""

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
            mock.patch.object(mudae_bot, "DIVORCE_REPLY_SECONDS", 0.5),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot, self.channel = _create_test_client()
        self.next_id = 20000

    def mudae_message(self, content):
        self.next_id += 1
        return SimpleNamespace(
            id=self.next_id, channel=self.channel, author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
            content=content, created_at=datetime.datetime.now(datetime.timezone.utc),
            embeds=[], components=[], interaction=None,
        )

    def answer_with(self, replies, noise=0):
        """Reply to each send as Mudae would, with other players' rolls in between."""
        original_send = self.channel.send
        pending = list(replies)

        async def send(content, **kwargs):
            sent = await original_send(content, **kwargs)
            reply = pending.pop(0) if pending else None

            async def deliver():
                await asyncio.sleep(0)
                for index in range(noise):
                    mudae_bot_message = self.mudae_message(f"Some Character {index}\nSome Series")
                    await self.bot.events["on_message"](mudae_bot_message)
                if reply is not None:
                    await self.bot.events["on_message"](self.mudae_message(reply))

            asyncio.get_running_loop().create_task(deliver())
            return sent

        self.channel.send = send

    def prompt(self, name="Satella"):
        return f"**{self.bot.user.name}**, do you really want to divorce **{name}**? (y/n/yes/no)"

    def result(self, name="Satella"):
        return f"**{self.bot.user.name}** and **{name}** are now divorced. (+120 <:kakera:1>)"

    async def test_divorce_goes_through_while_others_roll(self):
        # Reported: with someone else rolling, the y/n question left the last 8
        # messages before the bot looked, and the divorce silently stopped.
        self.answer_with([self.prompt(), self.result()], noise=12)
        self.assertTrue(await self.bot._runtime_execute_auto_divorce(self.bot, self.channel, "Satella"))
        self.assertEqual(self.channel.sent, ["$divorce Satella", "y"])
        self.assertIsNone(self.bot._divorce_reply_waiter)

    async def test_missing_question_is_logged_and_no_yes_is_sent(self):
        self.answer_with([None])
        self.assertFalse(await self.bot._runtime_execute_auto_divorce(self.bot, self.channel, "Satella"))
        self.assertEqual(self.channel.sent, ["$divorce Satella"])
        self.assertTrue(any("did not ask to confirm" in str(call) for call in self.log.call_args_list))

    async def test_question_for_another_character_is_not_answered(self):
        self.answer_with([self.prompt("Emilia")])
        self.assertFalse(await self.bot._runtime_execute_auto_divorce(self.bot, self.channel, "Satella"))
        self.assertEqual(self.channel.sent, ["$divorce Satella"])

    async def test_question_is_not_taken_for_the_result(self):
        self.answer_with([self.prompt(), self.prompt()])
        self.assertFalse(await self.bot._runtime_execute_auto_divorce(self.bot, self.channel, "Satella"))
        self.assertEqual(self.channel.sent, ["$divorce Satella", "y"])
        self.assertTrue(any("Could not confirm the divorce" in str(call) for call in self.log.call_args_list))


if __name__ == "__main__":
    unittest.main()
