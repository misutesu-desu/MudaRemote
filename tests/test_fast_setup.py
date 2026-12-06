import asyncio
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import mudae_bot
from mudae_core.account_state import AccountStateStore
from mudae_core.config import validate_preset
from mudae_core import fast_setup
from mudae_core.fast_setup import (
    DEFAULT_FAST_SETUP_MESSAGE, FastSetup, fast_setup_commands, fast_setup_message, rearm,
    validate_fast_setup_settings,
)
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client

EXTRA = ["$setfooter", "$perstogglebutton 2"]


def round_calls(message, prefix="$"):
    return [mock.call("channel", text) for _, text in fast_setup_commands(message, prefix)]


class FastSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "account_state.json")
        self.store = AccountStateStore(self.path)
        self.setup = FastSetup(self.store, "7001")
        self.send = mock.AsyncMock(return_value=True)
        self.sleep = mock.AsyncMock(return_value=True)
        patch = mock.patch.object(fast_setup, "_sleep", self.sleep)
        patch.start()
        self.addCleanup(patch.stop)

    def test_default_and_prefix_replacement(self):
        self.assertEqual(
            DEFAULT_FAST_SETUP_MESSAGE,
            "$ta claim rolls daily jump kakerareact kakerapower kakerainfo kakerastock jump rt dk vote "
            "jump oh spherestock perk9b perk8 perk8b perk9 omegakeys shop6",
        )
        self.assertEqual(fast_setup_message("  ", "!"), "!" + DEFAULT_FAST_SETUP_MESSAGE[1:])
        self.assertEqual(fast_setup_message("  $tuarrange claim $daily  ", "m!"), "m!tuarrange claim $daily")

    async def test_sends_once_and_survives_a_new_store(self):
        self.assertFalse(await self.setup.run(False, 0, self.send, "channel"))
        self.assertTrue(await self.setup.run(True, 0, self.send, "channel"))
        self.assertFalse(await self.setup.run(True, 0, self.send, "channel"))
        fresh = FastSetup(AccountStateStore(self.path), "7001")
        self.assertFalse(fresh.effective_enabled(True, 0))
        self.assertFalse(await fresh.run(True, 0, self.send, "channel"))
        self.assertTrue(FastSetup(self.store, "7002").is_due(True, 0))
        self.assertEqual(self.send.await_args_list, round_calls(""))
        self.assertEqual([call.args[1] for call in self.send.await_args_list], [DEFAULT_FAST_SETUP_MESSAGE] + EXTRA)
        self.assertEqual(self.sleep.await_count, 2)

    async def test_rearm_sends_the_new_round_once(self):
        self.assertTrue(await self.setup.run(True, 0, self.send, "channel"))
        data = rearm({"fast_setup": False, "fast_setup_round": 0})
        self.assertEqual(data, {"fast_setup": True, "fast_setup_round": 1})
        self.assertTrue(await self.setup.run(
            data["fast_setup"], data["fast_setup_round"], self.send, "channel",
            prefix="!", message="$ta claim rolls",
        ))
        self.assertFalse(await self.setup.run(True, 1, self.send, "channel"))
        self.assertEqual(self.send.await_args_list, round_calls("") + [
            mock.call("channel", "!ta claim rolls"), mock.call("channel", "!setfooter"),
            mock.call("channel", "!perstogglebutton 2"),
        ])

    async def test_sending_mark_blocks_a_second_send_and_an_exception_leaves_uncertain(self):
        during_send = []

        async def fail(_channel, _message):
            fresh = FastSetup(AccountStateStore(self.path), "7001")
            during_send.append(fresh.record())
            during_send.append(await fresh.run(True, 0, self.send, "channel"))
            raise RuntimeError("connection lost")

        log = mock.Mock()
        self.assertFalse(await self.setup.run(True, 0, fail, "channel", log=log))
        record, sent_again = during_send
        self.assertEqual(record["state"], "sending")
        self.assertFalse(sent_again)
        fresh = FastSetup(AccountStateStore(self.path), "7001")
        self.assertEqual(fresh.record()["state"], "uncertain")
        self.assertFalse(await fresh.run(True, 0, self.send, "channel"))
        self.send.assert_not_awaited()
        message, level = log.call_args.args
        self.assertEqual(level, "WARN")
        self.assertIn("Use Send again", message)
        self.assertTrue(message.isascii())

    async def test_false_send_restores_the_previous_record(self):
        blocked_send = mock.AsyncMock(return_value=False)
        self.assertFalse(await self.setup.run(True, 0, blocked_send, "channel"))
        self.assertIsNone(self.setup.record())
        self.assertTrue(await self.setup.run(True, 0, self.send, "channel"))
        previous = self.setup.record()
        self.assertFalse(await self.setup.run(True, 1, blocked_send, "channel"))
        self.assertEqual(FastSetup(AccountStateStore(self.path), "7001").record(), previous)
        self.assertTrue(self.setup.is_due(True, 1))

    async def test_new_round_waits_for_an_in_progress_send(self):
        sending = asyncio.Event()
        finish = asyncio.Event()
        self.setup.mark(0)
        previous = self.setup.record()

        async def blocked_send(_channel, _message):
            sending.set()
            await finish.wait()
            return False

        first = asyncio.create_task(self.setup.run(True, 1, blocked_send, "channel"))
        await sending.wait()
        self.send.return_value = False
        second = asyncio.create_task(FastSetup(self.store, "7001").run(True, 2, self.send, "channel"))
        await asyncio.sleep(0)
        self.send.assert_not_awaited()
        finish.set()
        self.assertFalse(await first)
        self.assertFalse(await second)
        self.send.assert_awaited_once()
        self.assertEqual(self.setup.record(), previous)

    async def test_a_round_cut_short_sends_only_the_missing_commands(self):
        send = mock.AsyncMock(side_effect=[True, False])
        self.assertFalse(await self.setup.run(True, 0, send, "channel"))
        record = FastSetup(AccountStateStore(self.path), "7001").record()
        self.assertEqual((record["state"], record["steps"]), ("partial", {"ta": "sent"}))
        self.assertTrue(self.setup.is_due(True, 0))
        self.assertTrue(await self.setup.run(True, 0, self.send, "channel"))
        self.assertEqual([call.args[1] for call in self.send.await_args_list], EXTRA)
        self.assertEqual(self.setup.record()["state"], "sent")
        self.assertFalse(self.setup.is_due(True, 0))

    async def test_a_failed_later_command_is_not_sent_again(self):
        send = mock.AsyncMock(side_effect=[True, RuntimeError("connection lost")])
        log = mock.Mock()
        self.assertFalse(await self.setup.run(True, 0, send, "channel", log=log))
        self.assertEqual(self.setup.record()["steps"], {"ta": "sent", "setfooter": "uncertain"})
        self.assertFalse(await self.setup.run(True, 0, self.send, "channel"))
        self.send.assert_not_awaited()
        self.assertIn("$setfooter", log.call_args.args[0])

    async def test_a_stopped_wait_ends_the_run_and_a_record_without_steps_is_finished(self):
        wait = mock.AsyncMock(return_value=False)
        self.assertFalse(await self.setup.run(True, 0, self.send, "channel", wait=wait))
        self.send.assert_awaited_once_with("channel", DEFAULT_FAST_SETUP_MESSAGE)
        self.assertTrue(self.setup.is_due(True, 0))
        self.setup.store.put("7001", "fast_setup", {"round": 0, "state": "sent", "at": "2026-01-01T00:00:00+00:00"})
        self.assertFalse(self.setup.is_due(True, 0))

    def test_validation(self):
        for message in ("", " \t", "  $ta claim  ", "$tuarrange " + "x" * 1889):
            with self.subTest(message=message):
                self.assertEqual(validate_fast_setup_settings({
                    "fast_setup_round": 2, "fast_setup_message": message,
                }), [])
        for message in ("$tu", "$ta ", "!ta claim", "$ta claim\nrolls", "$ta claim\n", "$ta " + "x" * 1897, 123):
            with self.subTest(message=message):
                self.assertTrue(validate_fast_setup_settings({"fast_setup_message": message}))
        for round_number in (-1, True, 1.5):
            with self.subTest(round_number=round_number):
                self.assertTrue(validate_fast_setup_settings({"fast_setup_round": round_number}))
        errors = validate_preset({"fast_setup_message": "$daily"}, require_runtime=False)
        self.assertTrue(any(error.startswith("Fast setup message must start") for error in errors))


class FastSetupBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_sends_once_through_guarded_send_to_the_command_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd = os.getcwd()
            try:
                os.chdir(directory)
                with mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": directory}), mock.patch.multiple(
                    mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                    _mobile_runtime_stop_event=threading.Event(),
                ), mock.patch.object(mudae_bot.BotLogger, "log") as log, mock.patch.object(
                    mudae_bot, "pause_interruptible_sleep", new=mock.AsyncMock(return_value=True),
                ), mock.patch.object(mudae_bot.discord, "TextChannel", _Channel):
                    bot, roll_channel = _create_test_client(
                        fast_setup=True, skip_initial_commands=True, _live_preset_push_only=True,
                    )
                    command_channel = _Channel(5678, lambda: bot)
                    command_channel.name = "commands"
                    bot._fetched_channels[command_channel.id] = command_channel
                    with mock.patch.object(bot.command_pacer, "run", wraps=bot.command_pacer.run) as paced:
                        await bot.events["on_ready"]()
                        await bot.events["on_ready"]()
                        self.assertEqual(paced.await_count, 3)  # one paced send per command, the second ready sends none

                    self.assertTrue(bot._live_preset_ready)
                    self.assertEqual(command_channel.sent, [DEFAULT_FAST_SETUP_MESSAGE] + EXTRA)
                    self.assertEqual(roll_channel.sent, [])
                    store = AccountStateStore(Path(directory, "account_state.json"))
                    self.assertEqual(store.get(str(bot.user.id), "fast_setup")["state"], "sent")
                    log.assert_any_call("Fast setup sent in the command channel.", bot.preset_name, "INFO")

                    updated = rearm(dict(bot._preset_reload.active_preset))
                    updated["fast_setup_message"] = "$tuarrange claim rolls"
                    bot._preset_reload.offer(updated)
                    tasks = []
                    with mock.patch.object(
                        bot.loop, "create_task", side_effect=lambda coro: tasks.append(asyncio.create_task(coro)),
                    ):
                        await bot._preset_reload.poll_once()
                    self.assertEqual(len(tasks), 1)
                    await tasks[0]
                    self.assertEqual(command_channel.sent,
                                     [DEFAULT_FAST_SETUP_MESSAGE] + EXTRA + ["$tuarrange claim rolls"] + EXTRA)
                    self.assertEqual(bot.fast_setup_runner.record()["round"], 1)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
