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
from mudae_core.status import status_dirty_fields, status_refresh_reasons
from mudae_core.totals import SOURCE_UPGRADE
from tests.test_account_totals import SPHERE_STOCK, TU_RAW
from tests.test_harem_list import list_message
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client
from tests.test_perk_upgrade import question


TU_WITH_STOCK = TU_RAW.replace(SPHERE_STOCK, SPHERE_STOCK.replace("905", "3,000")).replace(" (+**1** stored)", "")
NAMES = ["Character One", "Character Two", "Character Three", "Character Four"]
OIC = "$oic Character One $ Character Two $ Character Three $ 10"


class Perk10WiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)

        self.waiting_for_manual = asyncio.Event()
        self.release_manual_wait = asyncio.Event()
        self.tasks = []
        self.next_reply_id = 9000
        self.question = question(3000, 3)
        self.refuse = False
        self.turn_off_on_question = False
        self.begin_manual_during_tu = False
        self.check_roll_deferral = False
        self.page_edit = None
        self.edits_before_reply = None
        self.tu_content = TU_WITH_STOCK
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
        if seconds == 3.0 and self.begin_manual_during_tu:
            self.waiting_for_manual.set()
            await self.release_manual_wait.wait()
        return True

    async def ready(self, enabled=True):
        self.bot, self.roll_channel = _create_test_client(
            auto_perk10=enabled, auto_oh_enabled=True, skip_initial_commands=True, _live_preset_push_only=True,
        )
        self.command_channel = _Channel(5678, lambda: self.bot)
        self.command_channel.name = "commands"
        self.bot._fetched_channels[self.command_channel.id] = self.command_channel
        send = self.command_channel.send
        create_task = self.bot.loop.create_task

        def start_perk10(coroutine):
            if coroutine.__name__ in ("run_perk10", "run_perk10_now"):
                task = asyncio.create_task(coroutine)
                self.tasks.append(task)
                return task
            return create_task(coroutine)

        async def simulate_mudae(content):
            sent = await send(content)
            if content == "$tu":
                await self.receive(f"**{self.bot.user.name}**\n{self.tu_content}")
                if self.begin_manual_during_tu:
                    await self.receive("$im Character One", author_id=self.bot.user.id)
            elif content == "$mmz-":
                if self.check_roll_deferral:
                    await self.bot._runtime_start_roll_commands(self.bot, self.roll_channel, 1, False, False)
                if self.edits_before_reply is not None:
                    await self.edits_before_reply()
                await self.send_list_reply(sent.id)
            elif content == OIC:
                if self.refuse:
                    await self.react(sent.id, "\U0001f6d1")
                else:
                    if self.turn_off_on_question:
                        self.bot.auto_perk10 = False
                    await self.receive(embeds=[SimpleNamespace(fields=[SimpleNamespace(value=self.question)])])
            elif content.lower() == "y":
                await self.react(sent.id, "\u2705")
            return sent

        self.bot.loop.create_task = start_perk10
        self.command_channel.send = simulate_mudae
        self.assertIsNone(self.bot.perk_upgrader)
        await self.bot.events["on_ready"]()
        self.assertEqual(self.bot.perk_upgrader.key, str(self.bot.user.id))
        self.assertIn("perk10_schedule_task", [task.__name__ for task in self.bot.loop.created_tasks])

    async def send_list_reply(self, command_id):
        multi_page = self.page_edit is not None
        page = list_message(
            self.next_reply_id + 1, owner=self.bot.user.name, pages=2 if multi_page else 1,
            names=NAMES[:2] if multi_page else NAMES, channel=self.command_channel, reference=command_id,
            buttons=("\u2b05\ufe0f", "\u27a1\ufe0f") if multi_page else (),
        )
        if multi_page:
            page_two = list_message(page.id, owner=self.bot.user.name, page=2, pages=2, names=NAMES[2:],
                                    channel=self.command_channel, buttons=())
            page_two.author = SimpleNamespace(id=mudae_bot.TARGET_BOT_ID)

            async def click_next():
                if self.page_edit == "raw":
                    self.command_channel.fetch_message = mock.AsyncMock(return_value=page_two)
                    await self.bot.events["on_raw_message_edit"](SimpleNamespace(
                        channel_id=self.command_channel.id, message_id=page.id, cached_message=None, data={},
                    ))
                    self.command_channel.fetch_message.assert_awaited_once_with(page.id)
                else:
                    await self.bot.events["on_message_edit"](page, page_two)

            page.components[0].children[1].click = click_next
        await self.receive(embeds=page.embeds, components=page.components, reference=page.reference)

    async def receive(self, content="", *, author_id=mudae_bot.TARGET_BOT_ID, embeds=(), components=(), reference=None):
        self.next_reply_id += 1
        await self.bot.events["on_message"](SimpleNamespace(
            id=self.next_reply_id, channel=self.command_channel, author=SimpleNamespace(id=author_id),
            content=content, created_at=datetime.datetime.now(datetime.timezone.utc),
            embeds=embeds, components=components, interaction=None, reference=reference,
        ))

    async def react(self, message_id, emoji):
        await self.bot.events["on_raw_reaction_add"](SimpleNamespace(
            message_id=message_id, user_id=mudae_bot.TARGET_BOT_ID, emoji=SimpleNamespace(name=emoji),
        ))

    async def read_tu(self):
        await self.bot._runtime_check_status(self.bot, self.roll_channel, "$", proceed_to_rolls=False)
        self.assertTrue(self.bot._perk10_sphere_status_seen)
        self.assertEqual(self.bot.account_totals.kakera, 159247)

    async def finish_upgrade(self):
        self.assertEqual(len(self.tasks), 1)
        await asyncio.wait_for(self.tasks[0], timeout=1)
        self.assertFalse(self.bot.perk_upgrader.active)
        self.assertEqual(self.roll_channel.sent, [])

    async def test_off_sends_no_upgrade_commands(self):
        await self.ready(enabled=False)
        await self.read_tu()
        self.assertEqual(self.tasks, [])
        self.assertEqual(self.command_channel.sent, ["$tu"])
        self.assertEqual(self.roll_channel.sent, [])

    async def test_tu_triggers_upgrade_after_sphere_games(self):
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])
        self.assertEqual(self.bot.account_totals.spheres, 0)
        self.assertEqual(self.bot.account_totals.snapshot()["spheres_source"], SOURCE_UPGRADE)

    async def test_turning_automatic_upgrade_off_mid_pass_answers_n(self):
        self.turn_off_on_question = True
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "n"])

    async def test_mismatching_question_is_declined(self):
        self.question = question(3000, 2)
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "n"])
        self.assertEqual(self.bot.account_totals.spheres, 3000)

    async def test_rejection_reaction_stops_after_oic(self):
        self.refuse = True
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC])
        self.assertEqual(self.bot.account_totals.spheres, 3000)
        self.assertIn("refusal reaction", self.bot.perk_upgrader.status)

    async def test_cached_list_page_edit_reaches_the_reader(self):
        self.page_edit = "cached"
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def test_uncached_list_page_edit_reaches_the_reader(self):
        self.page_edit = "raw"
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def edit_list_in(self, author_id):
        self.next_reply_id += 1
        page = list_message(self.next_reply_id, owner=self.bot.user.name, pages=1, names=NAMES,
                            channel=self.command_channel, buttons=())
        page.author = SimpleNamespace(id=author_id)
        await self.bot.events["on_message_edit"](page, page)

    async def test_another_users_edit_is_not_read_as_the_list(self):
        async def edits():
            await self.edit_list_in(4242)
            await self.edit_list_in(None)

        self.edits_before_reply = edits
        await self.ready()
        with mock.patch.object(self.bot.perk_upgrader, "on_edit") as on_edit:
            await self.read_tu()
            await self.finish_upgrade()
            on_edit.assert_not_called()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def test_mudae_edit_can_fill_in_the_pending_list(self):
        async def edits():
            await self.edit_list_in(mudae_bot.TARGET_BOT_ID)

        self.edits_before_reply = edits
        self.send_list_reply = mock.AsyncMock()  # the edit is the only list that arrives
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def test_raw_edit_needs_a_watched_page_from_mudae(self):
        await self.ready()
        mudae = mudae_bot.TARGET_BOT_ID
        reader = self.bot.perk_upgrader.reader
        queue = reader._watch(70)
        self.addCleanup(reader._unwatch, 70, queue)
        for name, message_id, data, fetched_author, fetches, accepted in (
            ("watched page without an author", 70, {}, mudae, 1, True),
            ("watched page from Mudae", 70, {"author": {"id": str(mudae)}}, mudae, 1, True),
            ("unknown message without an author", 71, {}, mudae, 0, False),
            ("payload from another user", 70, {"author": {"id": "4242"}}, 4242, 0, False),
            ("fetched message from another user", 70, {}, 4242, 1, False),
            ("missing fetched author", 70, {}, None, 1, False),
            ("conflicting authors", 70, {"author": {"id": str(mudae)}}, 4242, 1, False),
        ):
            with self.subTest(name):
                message = list_message(message_id, channel=self.command_channel)
                message.author = SimpleNamespace(id=fetched_author) if fetched_author else None
                self.command_channel.fetch_message = mock.AsyncMock(return_value=message)
                await self.bot.events["on_raw_message_edit"](SimpleNamespace(
                    channel_id=self.command_channel.id, message_id=message_id, cached_message=None, data=data,
                ))
                self.assertEqual(self.command_channel.fetch_message.await_count, fetches)
                self.assertEqual(queue.empty(), not accepted)
                while not queue.empty():
                    queue.get_nowait()

    async def test_last_sphere_game_result_triggers_upgrade_with_its_new_stock(self):
        self.tu_content = TU_WITH_STOCK.replace("**0** $oh", "**1** $oh")
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertIn("sphere games are still available", self.bot.perk_upgrader.status)
        self.assertEqual(self.command_channel.sent, ["$tu"])

        self.tasks.clear()
        self.bot.sphere_game_counts["oh"] = 0
        self.bot._sphere_game_response_kind = "oh"
        self.bot._sphere_game_response_channel_id = self.command_channel.id
        # Another player's result in the same channel, not this account's board: ignored.
        await self.receive("<:spR:11> +100 (Stock: **9,100**)")
        self.assertNotEqual(self.bot.account_totals.spheres, 9100)
        self.bot._own_sphere_board_ids[self.next_reply_id + 1] = True
        await self.receive("<:spR:11> +100 (Stock: **3,100**)")
        self.bot._sphere_game_response_kind = None
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])
        self.assertEqual(self.bot.account_totals.spheres, 100)

    async def test_manual_command_defers_upgrade_until_mudae_replies(self):
        self.begin_manual_during_tu = True
        await self.ready()
        await self.read_tu()
        await asyncio.wait_for(self.waiting_for_manual.wait(), timeout=1)
        self.assertIn("$im", self.bot.manual_watch.busy_reason())
        self.assertEqual(self.command_channel.sent, ["$tu"])
        await self.receive("Character One")
        self.assertIsNone(self.bot.manual_watch.busy_reason())
        self.release_manual_wait.set()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def test_own_roll_batch_is_deferred_while_the_upgrade_is_active(self):
        self.check_roll_deferral = True
        await self.ready()
        await self.read_tu()
        await self.finish_upgrade()
        self.assertIn("rolls", status_dirty_fields(self.bot))
        self.assertIn("perk10-busy", status_refresh_reasons(self.bot))
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])

    async def test_increasing_the_saved_round_requests_one_pass_with_auto_off(self):
        await self.ready(enabled=False)
        await self.read_tu()
        reload = self.bot._preset_reload
        data = dict(reload.active_preset, perk10_now_round=1, perk10_min_spheres=4000)
        reload.offer(data)
        await reload.poll_once()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])
        self.assertFalse(self.bot.auto_perk10)
        self.assertEqual(self.bot.perk10_min_spheres, 4000)
        reload.offer(data)
        await reload.poll_once()
        self.assertEqual(len(self.tasks), 1)

    async def test_enabling_automatic_upgrades_live_uses_the_existing_stock(self):
        await self.ready(enabled=False)
        await self.read_tu()
        reload = self.bot._preset_reload
        reload.offer(dict(reload.active_preset, auto_perk10=True))
        await reload.poll_once()
        await self.finish_upgrade()
        self.assertEqual(self.command_channel.sent, ["$tu", "$mmz-", OIC, "Y"])


if __name__ == "__main__":
    unittest.main()
