import asyncio
import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from tests.test_account_totals import TU_RAW
from tests.test_harem_list import list_message
from tests.test_kakera_snipe_ownership import _Bot, _Channel, _create_test_client

MAIN_USER_ID = 7002
KAKERA_EMOJI = "<:kakera:469835869059153940>"
GIVEK = "$givek <@{}> 159247".format(MAIN_USER_ID)


def _create_main_client(**preset_options):
    """A second running account (the main), built like _create_test_client's."""
    bot = _Bot(user_id=MAIN_USER_ID, user_name="main-bot")
    with mock.patch.object(mudae_bot.commands, "Bot", return_value=bot):
        mudae_bot.run_bot(
            preset_name="test-give-main",
            preset_data={
                "token": "dummy-token-two", "prefix": "!", "channel_id": 1234, "roll_command": "wa",
                "min_kakera": 300, "delay_seconds": 0, "mudae_prefix": "$", "rolling": False,
                "command_channel_id": "5678", **preset_options,
            },
            log_function=lambda *_args, **_kwargs: None,
        )
    bot.command_pacer.minimum_delay = 0
    bot.command_pacer.maximum_delay = 0
    bot.command_pacer._next_command_at = 0
    return bot


class GiveWiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        self.tasks = []
        self.next_reply_id = 9000
        self.kakera_question = "snipe-bot, do you really want to give 159247 {} ? (y/n/yes/no)".format(KAKERA_EMOJI)
        self.harem_pages = 3
        self.main_sent = []
        for patch in (
            mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": directory.name}),
            mock.patch.multiple(
                mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                _mobile_runtime_stop_event=threading.Event(), _tu_interval_coordinator=GlobalIntervalCoordinator(),
            ),
            mock.patch.object(mudae_bot.BotLogger, "log"),
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=self.advance_delay),
            mock.patch.object(mudae_bot.discord, "TextChannel", _Channel),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.addAsyncCleanup(self.cancel_tasks)

    async def cancel_tasks(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def advance_delay(self, _client, seconds, **_kwargs):
        return True

    def start_gives(self, bot):
        create_task = bot.loop.create_task

        def start(coroutine):
            if coroutine.__name__ in ("run_auto_give", "run_harem_give"):
                task = asyncio.create_task(coroutine)
                self.tasks.append(task)
                return task
            return create_task(coroutine)

        bot.loop.create_task = start

    async def ready(self, **preset_options):
        options = dict(skip_initial_commands=True, _live_preset_push_only=True, main_account_id=str(MAIN_USER_ID))
        options.update(preset_options)
        self.bot, self.roll_channel = _create_test_client(**options)
        self.command_channel = _Channel(5678, lambda: self.bot)
        self.bot._fetched_channels[self.command_channel.id] = self.command_channel
        send = self.command_channel.send

        async def simulate_mudae(content):
            sent = await send(content)
            if content == "$tu":
                await self.receive(f"**{self.bot.user.name}**\n{TU_RAW}")
            elif content.startswith("$givek"):
                await self.receive(self.kakera_question)
            elif content == "$mm":
                page = list_message(self.next_reply_id + 1, owner=self.bot.user.name, pages=self.harem_pages,
                                    channel=self.command_channel, reference=sent.id, buttons=())
                await self.receive(embeds=page.embeds, components=page.components, reference=sent.id)
            elif content.startswith("$give "):
                await self.receive(f"<@{self.bot.user.id}>, Who do you want to give to <@{MAIN_USER_ID}> ?")
            elif content.startswith("Page "):
                await self.receive(f"<@{MAIN_USER_ID}>, **{self.bot.user.name}** wants to give you Harem page(s) "
                                   f"n°{', '.join(content.split()[1:])}. Do you confirm? (y/n/yes/no)\n"
                                   "(Enhanced multitrade: this gift is free)")
            elif content == "Y":
                await self.react(sent.id, "✅")
            return sent

        self.command_channel.send = simulate_mudae
        self.start_gives(self.bot)
        await self.bot.events["on_ready"]()
        self.assertEqual(self.bot.kakera_giver.key, str(self.bot.user.id))
        self.assertIn("give_schedule_task", [task.__name__ for task in self.bot.loop.created_tasks])

    async def ready_main(self):
        self.main = _create_main_client(main_account_id=str(MAIN_USER_ID), skip_initial_commands=True,
                                        _live_preset_push_only=True)
        main_channel = _Channel(5678, lambda: self.main)
        send = main_channel.send

        async def main_sends(content):
            sent = await send(content)
            self.main_sent.append(content)
            if content == "Y":
                pages = ", ".join(str(page) for page in range(1, self.harem_pages + 1))
                await self.receive(f"Harem page(s) n°{pages} given to <@{MAIN_USER_ID}>")
            return sent

        main_channel.send = main_sends
        self.main._fetched_channels[5678] = main_channel
        self.main._main_channel = _Channel(1234, lambda: self.main)
        self.main._fetched_channels[1234] = self.main._main_channel
        self.start_gives(self.main)
        await self.main.events["on_ready"]()
        # The fake client has no real event loop; its answers run on the test's loop.
        self.main._gift_partner.loop = asyncio.get_running_loop()
        # The fake run() returns at once and unregisters both accounts; both run in the app here.
        mudae_bot._active_clients[:] = [self.bot, self.main]

    async def receive(self, content="", *, embeds=(), components=(), reference=None):
        self.next_reply_id += 1
        await self.bot.events["on_message"](SimpleNamespace(
            id=self.next_reply_id, channel=self.command_channel, author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
            content=content, created_at=datetime.datetime.now(datetime.timezone.utc),
            embeds=embeds, components=components, interaction=None, reference=reference,
        ))

    async def react(self, message_id, emoji):
        await self.bot.events["on_raw_reaction_add"](SimpleNamespace(
            message_id=message_id, user_id=mudae_bot.TARGET_BOT_ID, emoji=SimpleNamespace(name=emoji),
        ))

    async def read_tu(self):
        await self.bot._runtime_check_status(self.bot, self.roll_channel, "$", proceed_to_rolls=False)
        self.assertEqual(self.bot.account_totals.kakera, 159247)

    async def finish(self):
        for task in list(self.tasks):
            await asyncio.wait_for(task, timeout=1)
        self.assertEqual(self.roll_channel.sent, [])

    async def test_off_sends_no_give(self):
        await self.ready()
        await self.read_tu()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$tu"])

    async def test_tu_triggers_the_kakera_give_to_the_main(self):
        await self.ready(auto_give_kakera=True)
        await self.read_tu()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$tu", GIVEK, "Y"])
        self.assertEqual(self.bot.account_totals.kakera, 0)
        self.assertEqual(self.bot.kakera_giver.gives_today(), 1)

    async def test_a_question_about_another_amount_is_declined(self):
        self.kakera_question = self.kakera_question.replace("159247", "999999")
        await self.ready(auto_give_kakera=True)
        await self.read_tu()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$tu", GIVEK, "n"])
        self.assertEqual(self.bot.account_totals.kakera, 159247)

    async def test_without_a_main_account_nothing_is_given(self):
        await self.ready(auto_give_kakera=True, main_account_id="")
        await self.read_tu()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$tu"])
        self.assertIn("no Main Account ID", self.bot.kakera_giver.status)

    async def test_the_main_account_never_gives_to_itself(self):
        await self.ready(auto_give_kakera=True, main_account_id=str(7001))
        await self.read_tu()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$tu"])

    async def test_harem_give_the_main_account_answers_y(self):
        await self.ready()
        await self.ready_main()
        reload = self.bot._preset_reload
        reload.offer(dict(reload.active_preset, auto_give_harem=True))
        await reload.poll_once()
        await self.finish()
        self.assertEqual(self.command_channel.sent, ["$mm", f"$give <@{MAIN_USER_ID}>", "Page 1 2 3"])
        self.assertEqual(self.main_sent, ["Y"])
        self.assertEqual(self.bot.harem_giver.gives_today(), 1)
        self.assertFalse(mudae_bot.main_receiving(MAIN_USER_ID))

    async def test_harem_give_waits_when_the_main_account_is_not_running(self):
        await self.ready()
        reload = self.bot._preset_reload
        reload.offer(dict(reload.active_preset, auto_give_harem=True))
        await reload.poll_once()
        await self.finish()
        self.assertEqual(self.command_channel.sent, [])
        self.assertIn("not running", self.bot.harem_giver.status)

    async def test_own_rolls_wait_while_receiving_harem_pages(self):
        await self.ready()
        user_id = str(self.bot.user.id)
        # Patch the registry mudae_bot really uses (other tests may re-import mudae_core modules).
        with mock.patch.dict(mudae_bot.main_receiving.__globals__, {"_receiving_mains": {user_id}}):
            await self.bot._runtime_start_roll_commands(self.bot, self.roll_channel, 1, False, False)
        self.assertEqual(self.roll_channel.sent, [])
        self.assertIn("give-busy", mudae_bot.status_refresh_reasons(self.bot))


if __name__ == "__main__":
    unittest.main()
