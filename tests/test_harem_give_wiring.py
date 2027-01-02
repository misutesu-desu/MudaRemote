import asyncio
import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.harem_give import HAREM_GIVE_DEFAULTS, HaremGiveSettings
from mudae_core.harem_give_service import HaremGiveService
from mudae_core.status import status_dirty_fields
from tests.test_harem_list import list_message
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client

ALT_ID, MAIN_ID = 7001, 9001


class Server:
    """One Discord channel: what either account writes is answered by Mudae and seen by both."""

    def __init__(self, pages=3):
        self.pages = pages
        self.sent = []  # (account, text)
        self.accounts = {}
        self.next_id = 50000
        self.before_reply = None

    def channel(self, user_id):
        channel = _Channel(5678, lambda: None)

        async def send(text, **_kwargs):
            self.next_id += 1
            sent = NS(id=self.next_id, created_at=datetime.datetime.now(datetime.timezone.utc))
            self.sent.append((user_id, text))
            await self.mudae(user_id, text)
            return sent
        channel.send = send
        return channel

    async def mudae(self, user_id, text):
        if self.before_reply is not None:
            await self.before_reply(user_id, text)
        if text == "$mm":
            page = list_message(0, owner="snipe-bot", pages=self.pages, buttons=())
            await self.say(embeds=page.embeds)
        elif text == "$give <@{}>".format(MAIN_ID):
            await self.say("<@{}>, Who do you want to give to <@{}> ?".format(ALT_ID, MAIN_ID))
        elif text.startswith("Page "):
            self.chosen = ", ".join(text.split()[1:])
            await self.say("<@{}>, snipe-bot wants to give you Harem page(s) n\u00b0{}. Do you confirm? (y/n/yes/no)\n"
                           "(Enhanced multitrade: this gift is free)".format(MAIN_ID, self.chosen))
        elif text == "y" and user_id == MAIN_ID:
            await self.say("Harem page(s) n\u00b0{} given to <@{}>".format(self.chosen, MAIN_ID))

    async def say(self, content="", *, author=mudae_bot.TARGET_BOT_ID, embeds=()):
        self.next_id += 1
        for user_id, bot in self.accounts.items():
            await bot.events["on_message"](NS(
                id=self.next_id, channel=bot._fetched_channels[5678], author=NS(id=author), content=content,
                created_at=datetime.datetime.now(datetime.timezone.utc), embeds=list(embeds), components=[],
                interaction=None, reference=None))


class HaremGiveWiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        self.delays = []
        for patch in (
            mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": directory.name}),
            mock.patch.multiple(
                mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                _mobile_runtime_stop_event=threading.Event(), _tu_interval_coordinator=GlobalIntervalCoordinator(),
            ),
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=self.advance_delay),
            mock.patch.object(mudae_bot.discord, "TextChannel", _Channel),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        log = mock.patch.object(mudae_bot.BotLogger, "log")
        self.log = log.start()
        self.addCleanup(log.stop)
        self.server = Server()

    async def advance_delay(self, _client, seconds, **_kwargs):
        self.delays.append(seconds)
        return True

    def lines(self):
        return [call.args[0] for call in self.log.call_args_list]

    async def account(self, user_id, **settings):
        bot, _channel = _create_test_client(
            skip_initial_commands=True, _live_preset_push_only=True, main_account_id=str(MAIN_ID), **settings)
        bot.user.id = user_id
        if user_id == MAIN_ID:
            bot.user.name = bot.user.display_name = "main-user"
        bot._fetched_channels[5678] = self.server.channel(user_id)
        await bot.events["on_ready"]()
        # Only the give runs; the account's own loops stay recorded by the fake loop.
        bot.loop.call_soon_threadsafe = lambda callback, *args: callback(*args)
        bot.harem_give.tasks = []
        create_task = bot.loop.create_task

        def start(coroutine):
            if coroutine.__name__ == "run_harem_give":
                task = asyncio.get_running_loop().create_task(coroutine)
                bot.harem_give.tasks.append(task)
                return task
            return create_task(coroutine)
        bot.loop.create_task = start
        self.server.accounts[user_id] = bot
        return bot

    async def pair(self, **settings):
        main = await self.account(MAIN_ID)
        alt = await self.account(ALT_ID, **{"auto_give_harem": True, **settings})
        mudae_bot._active_clients[:] = [main, alt]
        return main, alt

    async def run_give(self, alt):
        with mock.patch("mudae_core.harem_give_service.asyncio.run_coroutine_threadsafe",
                        new=lambda coroutine, _loop: asyncio.ensure_future(coroutine)), \
                mock.patch("mudae_core.harem_give_service.asyncio.wrap_future", new=lambda future: future):
            alt.harem_give.schedule("test")
            for task in alt.harem_give.tasks:
                await asyncio.wait_for(task, 20)

    async def test_alt_gives_its_pages_and_the_main_confirms(self):
        main, alt = await self.pair()
        self.assertIn("harem_give_schedule_task", [task.__name__ for task in alt.loop.created_tasks])
        await self.run_give(alt)
        self.assertEqual(self.server.sent, [
            (ALT_ID, "$mm"), (ALT_ID, "$give <@{}>".format(MAIN_ID)), (ALT_ID, "Page 1 2 3"), (MAIN_ID, "y")])
        self.assertTrue(any(line.startswith("Harem give: gave 3 harem page(s)") for line in self.lines()), self.lines())
        self.assertFalse(main.harem_give.holds or alt.harem_give.holds)

    async def test_the_main_itself_never_gives(self):
        main = await self.account(MAIN_ID, auto_give_harem=True)
        mudae_bot._active_clients[:] = [main]
        await self.run_give(main)
        self.assertEqual(self.server.sent, [])
        self.assertIn("Harem give waits: this is the main account (test).", self.lines())

    async def test_no_give_without_the_running_main(self):
        alt = await self.account(ALT_ID, auto_give_harem=True)
        mudae_bot._active_clients[:] = [alt]
        await self.run_give(alt)
        self.assertEqual(self.server.sent, [])
        self.assertTrue(any("main account is not running in this app" in line for line in self.lines()))

    async def test_a_paused_main_is_not_asked(self):
        main, alt = await self.pair()
        main.is_paused = True
        await self.run_give(alt)
        self.assertNotIn("$give <@{}>".format(MAIN_ID), [text for _who, text in self.server.sent])

    async def test_off_by_default(self):
        _main, alt = await self.pair(auto_give_harem=False)
        alt.harem_give.schedule("test")
        self.assertEqual(alt.harem_give.tasks, [])

    async def test_rolls_status_and_perk10_wait_during_a_give(self):
        main, alt = await self.pair()
        seen = []

        async def during(_user_id, text):
            if text.startswith("Page "):
                await alt._runtime_start_roll_commands(alt, alt._main_channel, 1, False, False)
                seen.append((alt.harem_give.holds, main.harem_give.holds, set(status_dirty_fields(alt))))
            elif text == "y":
                await main._runtime_start_roll_commands(main, main._main_channel, 1, False, False)
                seen.append((alt.harem_give.holds, main.harem_give.holds, set(status_dirty_fields(main))))
        self.server.before_reply = during
        await self.run_give(alt)
        self.assertEqual([item[:2] for item in seen], [(True, False), (True, True)])
        self.assertTrue(all("rolls" in item[2] for item in seen))
        self.assertEqual(self.lines().count("Own roll batch deferred: harem pages are being given."), 2)
        self.assertEqual([text for _who, text in self.server.sent][-1], "y")

    async def test_settings_switched_off_stop_an_open_give(self):
        _main, alt = await self.pair()

        async def switch_off(_user_id, text):
            if text.startswith("$give"):
                alt.auto_give_harem = False
        self.server.before_reply = switch_off
        await self.run_give(alt)
        self.assertEqual(self.server.sent[-1], (ALT_ID, "$exit"))

    async def test_n_typed_on_the_main_ends_the_give_without_another_word(self):
        main, alt = await self.pair()

        async def by_hand(_user_id, text):
            if text.startswith("Page "):
                async def typed():
                    await self.server.say("n", author=MAIN_ID)
                say = self.server.say

                async def then_typed(*args, **kwargs):
                    self.server.say = say
                    await say(*args, **kwargs)
                    await typed()
                self.server.say = then_typed
        self.server.before_reply = by_hand
        await self.run_give(alt)
        self.assertEqual(self.server.sent[-1], (ALT_ID, "Page 1 2 3"))
        self.assertTrue(any("you answered Mudae yourself" in line for line in self.lines()))

    async def test_live_settings_reach_the_account(self):
        _main, alt = await self.pair(auto_give_harem=False)
        alt.harem_give_pages = 3
        alt.auto_give_harem = True
        self.assertEqual(alt.harem_give.settings(), HaremGiveSettings(enabled=True, pages=3))
        alt.harem_give.settings_changed({"wishlist"})
        self.assertEqual(alt.harem_give.tasks, [])
        alt.harem_give.settings_changed({"auto_give_harem"})
        self.assertEqual(len(alt.harem_give.tasks), 1)
        alt.harem_give.tasks[0].cancel()
        await asyncio.gather(*alt.harem_give.tasks, return_exceptions=True)

    def test_every_setting_is_live(self):
        from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES
        self.assertEqual(set(HAREM_GIVE_DEFAULTS) - set(LIVE_CONFIG_ATTRIBUTES), set())


class AccountLoopTests(unittest.TestCase):
    def test_the_answer_is_sent_from_the_mains_own_loop(self):
        """Every account runs in a thread of its own."""
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        self.addCleanup(loop.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(loop.call_soon_threadsafe, loop.stop)
        seen = []

        async def send(_channel, text):
            seen.append((threading.current_thread(), text))
            return NS(id=1)

        def service(client):
            return HaremGiveService(
                client, send=send, delay=None, log=lambda *_line: None, channel=None, own_names=None,
                busy=lambda: None, wake=lambda: seen.append((threading.current_thread(), "wake")),
                accounts=lambda: [main, alt])
        main = NS(user=NS(id=MAIN_ID), main_account_id="", loop=loop, get_channel=lambda _id: object())
        alt = NS(user=NS(id=ALT_ID), main_account_id=str(MAIN_ID))
        main.harem_give, alt.harem_give = service(main), service(alt)
        self.assertIsNone(alt.harem_give.running_main())  # not signed in yet
        main.harem_give.signed_in(MAIN_ID, store=None, click=None)
        partner = alt.harem_give.running_main()

        async def confirm():
            partner.hold(True)
            self.assertTrue(main.harem_give.holds)
            receipt = await partner.answer(5678, "y")
            partner.hold(False)
            return receipt
        self.assertEqual(asyncio.run(confirm()).id, 1)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop).result(5)
        self.assertEqual(seen, [(thread, "y"), (thread, "wake")])


if __name__ == "__main__":
    unittest.main()
