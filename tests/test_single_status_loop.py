import asyncio
import inspect
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import discord

import mudae_bot
from mudae_core.account_state import AccountStateStore


class _FakeBot:
    def __init__(self, loop, channel):
        self.loop = loop
        self._channel = channel
        self.user = SimpleNamespace(id=1001, name="bot", display_name="bot")
        self.events = {}
        self._main_channel = None
        self._closed = False

    def event(self, fn):
        self.events[fn.__name__] = fn
        return fn

    def run(self, _token, reconnect=True, log_handler=None):
        return None

    def get_channel(self, channel_id):
        return self._channel if channel_id == self._channel.id else None

    def is_closed(self):
        return self._closed

    async def close(self):
        self._closed = True


class SingleStatusLoopTests(unittest.IsolatedAsyncioTestCase):
    def _build_client(self, *, rolling=True, loot_mode="off"):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)

        channel = object.__new__(discord.TextChannel)
        channel.id = 123456
        channel.name = "general"
        channel.guild = SimpleNamespace(
            id=1,
            me=SimpleNamespace(id=1001),
            get_member=lambda _uid: None,
        )

        loop = asyncio.get_running_loop()
        bot = _FakeBot(loop, channel)
        created = []
        orig_create_task = loop.create_task

        def tracked_create_task(coro, **kwargs):
            task = orig_create_task(coro, **kwargs)
            created.append(task)
            return task

        mudae_bot._mobile_runtime_stop_event.clear()
        preset = {
            "token": "dummy_token",
            "prefix": "!",
            "channel_id": 123456,
            "roll_command": "wa",
            "min_kakera": 100,
            "delay_seconds": 0,
            "mudae_prefix": "$",
            "key_mode": False,
            "start_delay": 1.0,
            "skip_initial_commands": True,
            "fast_setup": False,
            "rolling": rolling,
            "loot_mode": loot_mode,
        }
        store = AccountStateStore(os.path.join(tmpdir.name, "account_state.json"))
        with mock.patch.object(mudae_bot.commands, "Bot", return_value=bot), \
             mock.patch.object(mudae_bot, "_active_clients", []), \
             mock.patch.object(mudae_bot, "_get_account_state_store", return_value=store):
            mudae_bot.run_bot("single-loop-test", preset)
        return bot, created, tracked_create_task

    async def _shutdown(self, bot, created, *gates):
        for gate in gates:
            gate.set()
        bot._runtime_stopping = True
        await bot.close()
        for task in created:
            if not task.done():
                task.cancel()
        if created:
            await asyncio.gather(*created, return_exceptions=True)

    @staticmethod
    def _loop_tasks(created, name):
        return [t for t in created if t.get_coro().cr_code.co_name == name]

    async def _assert_reconnect_keeps_single_loop(self, *, rolling, reconnect_event, loot_mode="off"):
        bot, created, tracked_create_task = self._build_client(rolling=rolling, loot_mode=loot_mode)
        in_ready = asyncio.Event()
        release_ready = asyncio.Event()
        loop_gate = asyncio.Event()
        seen = False

        async def fake_sleep(_client, _seconds, abort_on_pause=False):
            nonlocal seen
            if not seen and any(f.function == "on_ready" for f in inspect.stack()):
                seen = True
                in_ready.set()
                await release_ready.wait()
                return True
            await loop_gate.wait()
            return True

        async def fake_loot(_ch):
            await loop_gate.wait()

        bot.is_paused = True
        perms = SimpleNamespace(send_messages=True, read_messages=True, use_application_commands=True)
        stack = [
            mock.patch.object(bot.loop, "create_task", side_effect=tracked_create_task),
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", side_effect=fake_sleep),
            mock.patch.object(discord.TextChannel, "permissions_for", return_value=perms),
        ]
        if loot_mode != "off":
            stack.append(mock.patch.object(bot.loot_automation, "run", fake_loot))

        target_coro = (
            "fake_loot" if loot_mode != "off"
            else ("main_status_loop" if rolling else "snipe_only_status_loop")
        )
        try:
            with stack[0], stack[1], stack[2]:
                if len(stack) > 3:
                    stack[3].__enter__()
                try:
                    first_ready = asyncio.create_task(bot.events["on_ready"]())
                    await asyncio.wait_for(in_ready.wait(), timeout=2.0)

                    await asyncio.wait_for(
                        asyncio.create_task(bot.events[reconnect_event]()),
                        timeout=2.0,
                    )
                    await asyncio.sleep(0)
                    reconnect_task = bot._main_loop_task
                    self.assertIsNotNone(reconnect_task)
                    self.assertFalse(reconnect_task.done())

                    release_ready.set()
                    await asyncio.wait_for(first_ready, timeout=2.0)
                    await asyncio.sleep(0)

                    tasks = self._loop_tasks(created, target_coro)
                    live = [t for t in tasks if not t.done()]
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(len(live), 1)
                    self.assertIs(bot._main_loop_task, reconnect_task)
                    self.assertTrue(bot._live_preset_ready)
                finally:
                    if len(stack) > 3:
                        stack[3].__exit__(None, None, None)
        finally:
            await self._shutdown(bot, created, release_ready, loop_gate)

    async def test_reconnect_during_on_ready_keeps_single_loop_with_rolling(self):
        for event_name in ("on_resumed", "on_ready"):
            with self.subTest(event=event_name):
                await self._assert_reconnect_keeps_single_loop(rolling=True, reconnect_event=event_name)

    async def test_reconnect_during_on_ready_keeps_single_loop_without_rolling(self):
        for event_name in ("on_resumed", "on_ready"):
            with self.subTest(event=event_name):
                await self._assert_reconnect_keeps_single_loop(rolling=False, reconnect_event=event_name)

    async def test_reconnect_during_on_ready_keeps_single_loop_in_loot_mode(self):
        for event_name in ("on_resumed", "on_ready"):
            with self.subTest(event=event_name):
                await self._assert_reconnect_keeps_single_loop(
                    rolling=False, loot_mode="kl", reconnect_event=event_name,
                )


if __name__ == "__main__":
    unittest.main()
