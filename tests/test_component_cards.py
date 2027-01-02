"""Raw messages and the press that is sent once, against the installed Discord library (no network)."""

import asyncio
import types
import unittest
from unittest import mock

import aiohttp
import discord
from discord import http as discord_http
from discord import utils as discord_utils

from mudae_core.component_cards import (
    RawButtonPress, RawMessages, caller_id, component_rows, embed_text, fetch_raw, is_components_v2, is_ephemeral,
    message_text, outline, raw_of, reference_id,
)
from tests.shop_cards import BOT_ID, OTHER_ID, OWN_ID, PRICED, card, embed_card, text_message

LEVELS = {1: 0, 2: 2, 3: 3, 4: 10, 5: 6, 6: 10, 7: 2, 8: 0, 9: 1, 10: 4}
NS = types.SimpleNamespace


class ReadingTests(unittest.TestCase):
    def test_a_card_of_sections(self):
        rows, loose = component_rows(card(LEVELS, label=PRICED))
        buttons = [row.button for row in rows if row.button is not None]
        self.assertEqual((len(buttons), loose), (10, ()))
        self.assertEqual((buttons[4].custom_id, buttons[4].label, buttons[4].disabled), ("shop-5-6", "28K", False))
        self.assertEqual((buttons[3].label, buttons[3].disabled), ("MAX", True))
        self.assertIn("[**LVL 3**]", message_text(card(LEVELS)))

    def test_flags_and_owners(self):
        data = card(LEVELS, reference=77, extra={"interaction_metadata": {"user": {"id": str(OWN_ID)}}})
        self.assertTrue(is_components_v2(data))
        self.assertFalse(is_ephemeral(data))
        self.assertTrue(is_ephemeral(text_message("x", 1, ephemeral=True)))
        self.assertEqual((reference_id(data), caller_id(data)), (77, str(OWN_ID)))

    def test_the_outline_for_the_log_has_no_ids(self):
        text = outline(card(LEVELS, label=PRICED))
        self.assertNotIn(str(BOT_ID), text)
        self.assertNotIn("900000000000000001", text)

    def test_an_ordinary_message_of_the_library(self):
        wanted = embed_card(LEVELS)
        state = mock.MagicMock()
        channel = NS(id=555, guild=None, type=discord.ChannelType.text)
        rows = [NS(children=[NS(custom_id=item["custom_id"], label=item["label"], disabled=item["disabled"], style=NS(value=2),
                                emoji=NS(name=item["emoji"]["name"])) for item in row["components"]])
                for row in wanted["components"]]
        message = NS(id=9000, channel=channel, author=NS(id=BOT_ID), content="", flags=NS(value=0), application_id=None,
                     embeds=[discord.Embed.from_dict(embed) for embed in wanted["embeds"]], components=rows, mentions=[],
                     reference=NS(message_id=4), interaction=NS(user=NS(id=OWN_ID)), _state=state)
        data = raw_of(message)
        self.assertEqual(component_rows(data), component_rows(wanted))
        self.assertEqual(embed_text(data), embed_text(wanted))
        self.assertEqual((reference_id(data), caller_id(data)), (4, str(OWN_ID)))


class TapTests(unittest.TestCase):
    def test_raw_messages_are_kept_and_the_library_still_gets_them(self):
        seen = []
        client = NS(_connection=NS(parsers={"MESSAGE_CREATE": seen.append}))
        tap = RawMessages(BOT_ID)
        self.assertTrue(tap.attach(client))
        parse = client._connection.parsers["MESSAGE_CREATE"]
        for data in (card(LEVELS, 1), text_message("private", 2, ephemeral=True), text_message("plain", 3),
                     {**card(LEVELS, 4), "author": {"id": str(OTHER_ID)}}, {"broken": True}):
            parse(data)
        self.assertEqual(len(seen), 5)
        self.assertEqual([tap.get(number) is not None for number in (1, 2, 3, 4)], [True, True, False, False])
        for number in range(100, 200):
            parse(card(LEVELS, number))
        self.assertIsNone(tap.get(100))
        self.assertIsNotNone(tap.get(199))

    def test_a_client_without_parsers(self):
        self.assertFalse(RawMessages(BOT_ID).attach(NS()))


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_request_and_none_on_failure(self):
        get = mock.AsyncMock(return_value=card(LEVELS))
        self.assertEqual((await fetch_raw(NS(http=NS(get_message=get)), 5, 9000))["id"], "9000")
        get.assert_awaited_once_with(5, 9000)
        self.assertIsNone(await fetch_raw(NS(http=NS(get_message=mock.AsyncMock(side_effect=RuntimeError))), 5, 9000))


class _Response:
    def __init__(self, status):
        self.status = self.status_code = status
        self.reason = "made up"
        self.headers = {"content-type": "application/json", "Retry-After": "0", "Via": "1.1 test"}
        self.url = "https://discord.invalid/"

    async def text(self, encoding=None):
        return '{"message": "made up", "retry_after": 0.0, "global": false, "code": 0}' if self.status >= 300 else ""

    async def atext(self):
        return await self.text()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class PressOnceTests(unittest.IsolatedAsyncioTestCase):
    """The library's own ``interact`` and ``request`` run; only the socket is made up."""

    def client(self, answers):
        posts = []

        class Session:
            connector = None
            _closed = closed = False

            def request(self, method, url, **more):
                posts.append((method, url, more))
                answer = answers.pop(0) if len(answers) > 1 else answers[0]
                if isinstance(answer, Exception):
                    raise answer
                reply = _Response(answer)

                class Context:
                    def __await__(self):
                        async def give():
                            return reply
                        return give().__await__()
                    __aenter__ = lambda self: reply.__aenter__()
                    __aexit__ = lambda self, *args: reply.__aexit__(*args)
                return Context()

        http = discord_http.HTTPClient(loop=asyncio.get_running_loop())
        http._started = True
        http._global_over = asyncio.Event()
        http._global_over.set()
        http.token = "made-up"
        http.headers = mock.MagicMock()
        http.headers.client_hints, http.headers.user_agent, http.headers.encoded_super_properties = {}, "test", "e30="
        if hasattr(discord_http.HTTPClient, "browser_version"):  # the version the phone app has
            http.super_properties = {"browser_version": "1.0", "browser_user_agent": "test"}
            http.encoded_super_properties = "e30="
        for name in ("_HTTPClient__session", "_HTTPClient__asession"):
            setattr(http, name, Session())
        user = NS(id=OWN_ID)
        client = NS(http=http, user=user, loop=asyncio.get_running_loop(), ws=NS(session_id="session"), dispatch=lambda *a: None)
        client._connection = NS(_interaction_cache={}, http=http, session_id="session", user=user, client=client)
        return client, posts

    async def press(self, answers, **more):
        client, posts = self.client(list(answers))
        channel = NS(id=555, guild=NS(id=777), _state=client._connection)
        button = RawButtonPress(client, channel, card(LEVELS, **more), "shop-5-6")
        with mock.patch.object(asyncio, "sleep", mock.AsyncMock()):
            try:
                await asyncio.wait_for(button.click(), 0.3)
                result = None
            except Exception as exc:
                result = exc
        return [post for post in posts if post[0] == "POST"], result

    async def test_the_payload(self):
        posts, _result = await self.press([204])
        self.assertEqual(len(posts), 1)
        body = posts[0][2].get("json") or discord_utils._from_json(posts[0][2]["data"])
        self.assertEqual(body["data"], {"component_type": 2, "custom_id": "shop-5-6"})
        self.assertEqual((body["message_id"], body["channel_id"], body["guild_id"], body["message_flags"]),
                         ("9000", "555", "777", 1 << 15))
        self.assertEqual((body["type"], body["application_id"]), (3, str(BOT_ID)))

    async def test_never_a_second_request(self):
        for first in (500, 502, 503, 524, 429, OSError(54, "reset"), OSError(104, "reset"), aiohttp.ServerDisconnectedError()):
            with self.subTest(first=str(first)):
                posts, result = await self.press([first, 204])
                self.assertEqual(len(posts), 1)
                self.assertIsNotNone(result)


if __name__ == "__main__":
    unittest.main()
