"""One line per button press, from discord.py-self's own ``button.click()`` to the line; nothing is sent anywhere.

The client is the library's with its own gateway handlers; only ``http.request``
is a stand-in. Every name, id and wording is made up.
"""

import asyncio
import copy
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import discord
from discord.ext import commands

from mudae_core import button_presses as presses
from mudae_core import button_record as record
from tests.test_button_record import (
    ALT, GAME, GUILD, LEVELS, MAIN, MAIL, ROOM, SHOP, TOKEN, Clock, game_message, shop_card, shop_update, typed)

ROLL = "1330000000000000201"
KAKERA = "<:kakera{}:1437140700604137001>"


def button(custom_id, emoji=None, label=None, disabled=False):
    data = {"type": 2, "style": 2, "custom_id": custom_id, "disabled": disabled}
    if emoji:
        data["emoji"] = {"id": "1437140700604137001", "name": emoji}
    if label:
        data["label"] = label
    return data


def from_game(key, content="", **more):
    """A message with everything the library itself wants to find in one."""
    data = game_message(key, content=content, pinned=False, mention_everyone=False, tts=False, mentions=[], mention_roles=[])
    data["author"] = {"id": GAME, "username": "gamebot", "discriminator": "0", "avatar": None, "bot": True}
    data.update(more)
    return data


def roll(key=ROLL, name="A Flower", buttons=(), footer="1 / 5", **more):
    return from_game(key, embeds=[{"type": "rich", "author": {"name": name}, "description": "Some Garden\n**120** ka", "color": 0xFF9C2C,
                                   "image": {"url": "https://example.org/x.png"}, "footer": {"text": footer}}],
                     components=[{"type": 1, "components": list(buttons)}] if buttons else [], **more)


class Account:
    def __init__(self, recorder, user=MAIN, name="Player"):
        self.client = commands.Bot(command_prefix="!", self_bot=True)
        self.client.mudae_prefix, self.client.roll_command = "$", "wa"
        self.requests = []
        self.answers = []      # what the next requests end with: an exception, or a future to wait for
        self.lines = []
        self.user, self.name, self.recorder = user, name, recorder

        async def request(route, **options):
            self.requests.append((route.method, route.path, options))
            end = self.answers.pop(0) if self.answers else None
            if isinstance(end, BaseException):
                raise end
            return await end if end is not None else None
        self.request = self.client.http.request = request

    async def start(self, on=True):
        await self.client._async_setup_hook()
        state = self.client._connection
        state.user = discord.ClientUser(state=state, data={
            "id": self.user, "username": self.name.lower(), "global_name": self.name, "discriminator": "0", "avatar": None})
        self.seat = record.Seat(self.client, GAME, self.lines.append, self.recorder)
        self.seat.switch(on)
        self.lines.clear()
        return self

    def get(self, event, data):
        handler = self.client._connection.parsers.get(event)
        if handler is not None:
            handler(copy.deepcopy(data))

    def button(self, number, key=ROLL):
        rows = self.client._connection._get_message(int(key)).components
        return [item for row in rows for item in row.children][number - 1]

    async def press(self, number, key=ROLL):
        """Starts the library's own click and lets the request leave. Returns ``(task, nonce)``."""
        time.sleep(0.002)   # the library numbers a press by the millisecond: two in one would be the same press
        task = asyncio.get_running_loop().create_task(self.button(number, key).click())
        for _ in range(4):
            await asyncio.sleep(0)
        return task, self.requests[-1][2]["json"]["nonce"]

    def take(self):
        lines, self.lines[:] = list(self.lines), []
        return lines


class PressCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.recorder = record.Recorder(clock=self.clock, wall=lambda: 1767323045.25, threaded=False)
        self.main = await Account(self.recorder).start()

    def later(self, seconds):
        self.clock.now += seconds
        self.recorder.tick()

    def answer(self, account, nonce, event="INTERACTION_SUCCESS", **more):
        key = str(int(nonce) + 1)
        account.get("INTERACTION_CREATE", {"id": key, "nonce": nonce})
        account.get(event, dict({"id": key, "nonce": nonce}, **more))
        return key

    async def accepted(self, number, key=ROLL, account=None, after=0.183):
        account = account or self.main
        task, nonce = await account.press(number, key)
        self.clock.now += after
        interaction = self.answer(account, nonce)
        self.assertTrue((await task).successful)
        return interaction


class OutcomeTests(PressCase):
    async def test_accepted_with_what_came_of_it(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP"), button("k|y", "kakeraY")]))
        await self.accepted(1)
        self.later(0.2)
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000202", KAKERA.format("P") + "**Player +402** ($k)"))
        self.main.get("MESSAGE_UPDATE", roll(buttons=[button("k|p", "kakeraP", disabled=True), button("k|y", "kakeraY")]))
        self.assertEqual(self.main.take(), [])   # one line, once all of it is there
        self.later(1)
        when = time.strftime("%H:%M:%S", time.localtime(1767323045))
        self.assertEqual(self.main.take(), [
            'buttons press 1 by the bot at {}.250 on "A Flower": button 1 [0.0] emoji="kakeraP" custom_id="k|p" message={} → '
            'accepted after 183 ms; the message: button 1 is greyed out; Mudae: ":kakeraP: Player +402 ($k)"'.format(when, ROLL)])
        self.assertEqual(self.recorder.presses.open, [])

    async def test_a_claim(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("c|1", label="Marry")]))
        await self.accepted(1)
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000202", "💖 **Player** and **A Flower** are now married! 💖"))
        self.main.get("MESSAGE_UPDATE", roll(footer="Belongs to Player"))
        self.later(1)
        line, = self.main.take()
        self.assertIn('button 1 [0.0] label="Marry" custom_id="c|1"', line)
        self.assertIn('the message: its buttons are gone, footer "1 / 5" → "Belongs to Player"; Mudae: "💖 Player and A Flower are now married! 💖"', line)

    async def test_refused_with_the_words(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        for words, linked in (("**Player**, you can't react to kakera for **45** min.", False), ("Você **não pode** reagir!", True),
                              ("Tu n’as pas assez de sphères", True)):
            interaction = await self.accepted(1)
            self.later(0.1)
            more = {"interaction_metadata": {"id": interaction, "type": 3, "user": {"id": MAIN, "username": "player"}}, "flags": 64} if linked else {}
            self.recorder.presses.message_came(self.main.seat, game_message("13300{}".format(len(words)), content=words, **more), self.clock())
            self.later(1)
            line, = self.main.take()
            self.assertIn('→ refused after 283 ms: "{}"; Discord accepted after 183 ms'.format(words.replace("*", "")), line)

    async def test_accepted_and_nothing_seen(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        await self.accepted(1)
        self.later(1.9)
        self.assertEqual(self.main.take(), [])
        self.later(0.2)
        self.assertRegex(self.main.take()[0], r"→ accepted after 183 ms; nothing seen after it$")
        # What still comes then is told in a line of its own.
        self.later(3)
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000202", KAKERA.format("P") + "**Player +402** ($k)"))
        self.assertEqual(self.main.take(), ['buttons press 1 by the bot: 5.3 s after it Mudae said: ":kakeraP: Player +402 ($k)"'])

    async def test_a_card_that_is_deleted(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        flower = self.main.button(1)
        self.main.get("MESSAGE_DELETE", {"id": ROLL, "channel_id": ROOM, "guild_id": GUILD})
        gone = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), {"code": 10008, "message": "Unknown Message"})
        self.main.answers = [gone]
        with self.assertRaises(discord.NotFound) as caught:
            await flower.click()
        self.assertIs(caught.exception, gone)
        line, = self.main.take()
        self.assertIn('on "A Flower": button 1 [0.0] emoji="kakeraP"', line)   # the library has forgotten it, the button has not
        self.assertRegex(line, r"→ failed after 0 ms: NotFound: 404 Not Found \(error code: 10008\): Unknown Message$")

        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        await self.accepted(1)
        self.later(0.3)
        self.main.get("MESSAGE_DELETE", {"id": ROLL, "channel_id": ROOM, "guild_id": GUILD})
        self.later(1)
        self.assertRegex(self.main.take()[0], r"→ accepted after 183 ms; the message was deleted 483 ms after it$")

    async def test_discord_says_it_failed(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        task, nonce = await self.main.press(1)
        self.clock.now += 3.1
        self.answer(self.main, nonce, "INTERACTION_FAILURE", reason_code=2, token=TOKEN)
        self.later(3)
        self.assertRegex(self.main.take()[0], r"→ failed after 3\.1 s: Discord says so reason_code=2$")
        task.cancel()

    async def test_no_answer_from_discord(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        door = asyncio.get_running_loop().create_future()
        self.main.answers = [door]
        task, nonce = await self.main.press(1)
        self.clock.now += 5        # behind a rate limit
        door.set_result(None)
        for _ in range(4):
            await asyncio.sleep(0)
        self.later(12)
        self.assertEqual(self.main.take(), [])
        self.later(0.5)
        self.assertRegex(self.main.take()[0], r"→ no answer from Discord in 17\.5 s; it took the request after 5\.0 s$")
        self.later(2)
        self.answer(self.main, nonce)
        self.assertEqual(self.main.take(), ["buttons press 1 by the bot: Discord answered after all: accepted after 19.5 s"])
        task.cancel()

    async def test_given_up_while_the_request_is_out(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        self.main.answers = [asyncio.get_running_loop().create_future()]
        task, _nonce = await self.main.press(1)
        task.cancel()
        with self.assertRaises(discord.InvalidData):   # what the library makes of it, with or without the recording
            await task
        self.assertRegex(self.main.take()[0], r"→ failed after 0 ms: it was given up before Discord took it$")

    async def test_a_window_to_fill_in(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("w", label="Rename")]))
        task, nonce = await self.main.press(1)
        self.clock.now += 0.25
        self.main.get("INTERACTION_CREATE", {"id": "7", "nonce": nonce})
        self.recorder.put(self.main.seat, "INTERACTION_MODAL_CREATE", {"id": "7", "nonce": nonce, "title": "New *name*"})
        self.later(3)
        self.assertRegex(self.main.take()[0], r'→ opened a window to fill in after 250 ms: "New name"$')
        task.cancel()


class ManyPressesTests(PressCase):
    async def test_two_accounts_on_one_card(self):
        alt = await Account(self.recorder, user=ALT, name="Helper").start()
        both = (self.main, alt)

        def get(event, data):
            for account in both:
                account.get(event, data)
        get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP"), button("k|p2", "kakeraP"), button("k|y", "kakeraY")]))
        await self.accepted(1)
        await self.accepted(2, account=alt)
        get("MESSAGE_CREATE", from_game("1330000000000000203", KAKERA.format("P") + "**Helper +51** ($k)"))
        get("MESSAGE_CREATE", from_game("1330000000000000202", KAKERA.format("P") + "**Player +402** ($k)"))
        self.later(1)
        mine, helpers = self.main.take(), alt.take()
        self.assertEqual((len(mine), len(helpers)), (1, 1))
        self.assertRegex(mine[0], r'button 1 .*"k\|p" .*accepted after 183 ms; Mudae: ":kakeraP: Player \+402 \(\$k\)"$')
        self.assertRegex(helpers[0], r'button 2 .*"k\|p2" .*accepted after 183 ms; Mudae: ":kakeraP: Helper \+51 \(\$k\)"$')

    async def test_whose_win_it_is(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP"), button("k|y", "kakeraY")]))

        def win(key, color):
            self.main.get("MESSAGE_CREATE", from_game("13300000000000003{}".format(key), KAKERA.format(color) + "**Player +402** ($k)"))
        await self.accepted(1)
        win(10, "P")
        win(11, "P")            # one press, two messages
        self.later(0.1)
        win(12, "Y")            # and one by hand meanwhile
        self.later(3)
        bots, hands = self.main.take()
        self.assertRegex(bots, r'press 1 by the bot .*button 1 .*; Mudae: ":kakeraP: Player \+402 \(\$k\)"; Mudae: ":kakeraP: Player')
        self.assertRegex(hands, r"press 2 by hand .*button 2 ")
        await self.accepted(2)
        win(13, "R")            # the colour changed on the way
        self.later(3)
        self.assertRegex(self.main.take()[0], r'press 3 by the bot .*button 2 .*; Mudae: ":kakeraR: Player')

    async def test_a_board_pressed_step_by_step(self):
        def board(*found):
            fields = [button("s|{}".format(index), found[index] if index < len(found) else "spU") for index in range(5)]
            return from_game(ROLL, "Find the **spheres**", components=[{"type": 1, "components": fields}])
        self.main.get("MESSAGE_CREATE", board())
        for step, sphere in enumerate(("spG", "spP"), 1):
            await self.accepted(step)
            self.main.get("MESSAGE_UPDATE", board(*("spG", "spP")[:step]))
            self.clock.now += 0.3   # the next press comes before the first line is due
        first, = self.main.take()
        self.assertRegex(first, r'press 1 by the bot at \S+ on "Find the spheres": button 1 .*accepted after 183 ms; the message: button 1 emoji "spU" → "spG"$')
        self.later(1)
        self.assertRegex(self.main.take()[0], r'press 2 .*the message: button 2 emoji "spU" → "spP"$')

    async def test_a_page_of_a_list(self):
        def page(number):
            text = "\n".join("Name {} · 9{} ka".format(number, index) for index in range(15))
            return from_game(ROLL, embeds=[{"type": "rich", "author": {"name": "Player's harem"}, "description": text, "footer": {"text": "Page {} / 9".format(number)}}],
                             components=[{"type": 1, "components": [button("left", "wleft"), button("right", "wright")]}])
        self.main.get("MESSAGE_CREATE", page(1))
        await self.accepted(2)
        self.main.get("MESSAGE_UPDATE", page(2))
        self.later(1)
        line, = self.main.take()
        self.assertIn('on "Player\'s harem": button 2 [0.1] emoji="wright"', line)
        self.assertIn('footer "Page 1 / 9" → "Page 2 / 9"', line)
        self.assertLess(len(line), 500)

    async def test_a_components_v2_card_pressed_by_its_raw_id(self):
        """As a feature does it that reads such a card raw: the library's Message has none of its parts."""
        def card(**more):
            return dict(from_game(SHOP), **{key: value for key, value in shop_card(**more).items() if key in ("flags", "components")})
        self.main.get("MESSAGE_CREATE", card())
        self.assertEqual(self.main.client._connection._get_message(int(SHOP)).content, "")
        http = self.main.client.http
        channel = SimpleNamespace(_state=self.main.client._connection, id=int(ROOM), guild=None)
        message = SimpleNamespace(_state=self.main.client._connection, id=int(SHOP), flags=SimpleNamespace(value=1 << 15), application_id=int(GAME), guild=None)
        custom_id = "oushop|buy|1|3|16000"
        await type(http).interact(http, discord.InteractionType.component, {"component_type": 2, "custom_id": custom_id}, channel, message, nonce="55")
        self.clock.now += 0.2
        self.answer(self.main, "55")
        self.main.get("MESSAGE_UPDATE", card(levels={**LEVELS, **{1: 4}}, balance=45000))
        self.later(1)
        line, = self.main.take()   # and no card: only what answers a hand-typed command is written out whole
        self.assertIn('on "Garden shop": button 1 [0.2.a] label="16K" emoji="sp1" custom_id="{}"'.format(custom_id), line)
        self.assertIn('the message: button 1 label "16K" → "20K", ', line)
        self.assertIn("LVL 3", line)
        self.assertIn("LVL 4", line)

    async def test_a_press_of_the_bot_on_a_card_that_is_followed(self):
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", typed("$shop"))
        self.main.get("MESSAGE_CREATE", dict(from_game(SHOP), flags=1 << 15, components=shop_card()["components"]))
        self.main.take()
        self.main.client.http.request(discord.http.Route("POST", "/interactions"), json={
            "type": 3, "nonce": "502", "message_id": SHOP, "channel_id": ROOM, "data": {"custom_id": "oushop|buy|5|2|12000"}}).close()
        self.answer(self.main, "502")
        self.main.get("MESSAGE_UPDATE", dict(from_game(SHOP), **{key: value for key, value in shop_update(1, levels={**LEVELS, **{5: 3}}).items() if key != "author"}))
        self.later(1)
        lines = self.main.take()
        self.assertIn("pressed by the bot, not by hand: button 5", lines[-2])
        self.assertRegex(lines[-1], r'press 1 by the bot at \S+ on card 1 "Garden shop": button 5 .*; the changes are written at card 1$')
        self.assertNotIn("likely", "\n".join(lines))


class WhoseWordsTests(PressCase):
    """The game bot's texts name the account, not the press: which one is it, and is it one at all?"""
    TREE = "1330000000000000301"
    NO_KAKERA = "**Player**, you can't react to kakera for **45** min."

    def say(self, number, words, **more):
        self.main.get("MESSAGE_CREATE", from_game("13300000000000010{:02d}".format(number), words, **more))

    def win(self, number, color="P"):
        self.say(number, KAKERA.format(color) + "**Player +402** ($k)")

    def two_rolls(self, first, second):
        self.main.get("MESSAGE_CREATE", roll(buttons=[first]))
        self.main.get("MESSAGE_CREATE", roll(self.TREE, "A Tree", [second]))

    def app_types(self, text, key):
        """The bot's own command, seen again by the account that sent it."""
        self.main.client.http.request(discord.http.Route("POST", "/channels/{channel_id}/messages", channel_id=int(ROOM)),
                                      json={"nonce": key, "content": text}).close()
        self.main.get("MESSAGE_CREATE", from_game(key, text, nonce=key, author={"id": MAIN, "username": "player", "discriminator": "0", "avatar": None}))

    async def open_shop(self):
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", typed("$shop"))
        self.main.get("MESSAGE_CREATE", dict(from_game(SHOP), flags=1 << 15, components=shop_card()["components"]))
        self.later(20)
        self.main.take()

    async def test_a_refusal_goes_to_the_press_it_is_about(self):
        for key, (first, second, words) in enumerate(((button("s|g", "spG"), button("k|y", "kakeraY"), self.NO_KAKERA),
                                     (button("k|y", "kakeraY"), button("c|1", label="Marry"), "**Player**, you can't claim for another **1h 5** min."))):
            self.two_rolls(first, second)
            await self.accepted(1)
            self.later(0.3)
            await self.accepted(1, self.TREE)
            self.later(0.1)
            self.say(key, words)
            self.later(5)
            other, meant = self.main.take()
            self.assertRegex(other, r'on "A Flower": .*→ accepted after 183 ms; nothing seen after it$')
            self.assertRegex(meant, r'on "A Tree": .*→ refused after 283 ms: "Player, you can\'t .*"; Discord accepted after 183 ms$')
            self.later(30)

    async def test_an_answer_with_its_link_leaves_the_next_words_to_the_other(self):
        self.two_rolls(button("k|p", "kakeraP"), button("k|y", "kakeraY"))
        interaction = await self.accepted(1)
        await self.accepted(1, self.TREE)
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", game_message("1330000000000000211", content=KAKERA.format("P") + "**Player +402** ($k)",
                                                                        interaction_metadata={"id": interaction, "type": 3, "user": {"id": MAIN}}))
        self.say(1, self.NO_KAKERA)
        self.later(5)
        won, refused = self.main.take()
        self.assertRegex(won, r'"A Flower": .*→ accepted after 183 ms; Mudae: ":kakeraP: Player \+402 \(\$k\)"$')
        self.assertRegex(refused, r'"A Tree": .*→ refused after 183 ms: "Player, you can\'t react')

    async def test_two_that_may_be_meant(self):
        self.two_rolls(button("k|p", "kakeraP"), button("k|y", "kakeraY"))
        await self.accepted(1)
        await self.accepted(1, self.TREE)
        self.say(1, self.NO_KAKERA)
        self.win(2, "Y")
        self.later(5)
        lines = self.main.take()
        for line in lines:
            self.assertIn('Mudae (not sure which press: 1 or 2): "Player, you can\'t react to kakera for 45 min."', line)
            self.assertNotIn("refused", line)
        self.assertRegex(lines[1], r'on "A Tree": .*accepted after 183 ms; .*Mudae: ":kakeraY: Player')

    async def test_the_players_own_refusal_on_the_shop_card(self):
        await self.open_shop()
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("s|g", "spG")]))
        await self.accepted(1)
        self.later(0.5)
        self.say(1, "**Player**, you don't have enough spheres (missing 12,000).")
        self.later(5)
        lines = self.main.take()
        self.assertIn("card 2 new (1/2) came 20.7 s after the last change of card 1 and names you", lines[0])
        self.assertRegex(lines[-1], r'press 1 by the bot .*→ accepted after 183 ms; nothing seen after it$')
        self.assertEqual(len(lines), 3)
        # With no card of the player's open it can only be the bot's.
        self.later(16 * 60)
        await self.accepted(1)
        self.say(2, "**Player**, you don't have enough spheres (missing 12,000).")
        self.later(5)
        self.assertRegex(self.main.take()[0], r"press 2 by the bot .*→ refused after 183 ms: ")

    async def test_the_answer_to_a_command_of_the_bot(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        answer = "**Player**, you have already used **$dk**. Next in **12h**"
        self.later(16 * 60)   # nobody has typed for long: most messages are not looked at then
        await self.accepted(1)
        self.app_types("$dk", "501")
        self.say(1, answer)
        self.later(5)
        self.assertRegex(self.main.take()[0], r"→ accepted after 183 ms; nothing seen after it$")
        # Not known what was asked: the words stay, the verdict does not.
        await self.accepted(1)
        self.say(2, answer)
        self.later(5)
        self.assertRegex(self.main.take()[0], r'→ accepted after 183 ms; Mudae \(not sure which press\): "Player, you have already used \$dk\. ')

    async def test_a_command_that_tells_the_times(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        for key, (command, verdict) in enumerate((("$dk", "refused after"), ("$ku", "accepted after"))):
            self.app_types(command, "50{}".format(key))
            await self.accepted(1)
            self.say(key, self.NO_KAKERA)
            self.later(12)
            line, = self.main.take()
            self.assertIn("→ " + verdict, line, command)
            self.assertEqual("(not sure which press)" in line, command == "$ku")

    async def test_no_rolls_left_is_no_answer_to_a_press(self):
        await self.open_shop()
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        for wait in (1.5, 2.3):
            await self.accepted(1)
            self.later(0.2)
            self.say(int(wait * 10), "**Player**, the roulette is limited to 10 uses per hour. **27** min left.")
            self.later(wait)
            self.win(int(wait * 10) + 1)
            self.later(30)
        lines = self.main.take()
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[0], r'press 1 by the bot .*→ accepted after 183 ms; Mudae: ":kakeraP: Player')
        self.assertRegex(lines[1], r"press 2 by the bot .*→ accepted after 183 ms; nothing seen after it$")
        self.assertRegex(lines[2], r'press 2 by the bot: 2\.7 s after it Mudae said: ":kakeraP: Player')

    async def test_a_late_win_is_never_a_press_by_hand(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        for index, words in enumerate(("**Player**, something else", self.NO_KAKERA)):
            await self.accepted(1)
            self.later(0.2)
            self.say(index * 2, words)
            self.later(6)
            self.win(index * 2 + 1)
            self.later(30)
            lines = self.main.take()
            self.assertEqual(len(lines), 2, lines)
            self.assertRegex(lines[1], r'press {} by the bot: 6\.4 s after it Mudae said: ":kakeraP: Player'.format(index + 1))

    async def test_a_late_refusal(self):
        await self.open_shop()
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        await self.accepted(1)
        self.later(5)
        self.say(1, self.NO_KAKERA)
        self.assertEqual([line.split(" by the bot")[1] for line in self.main.take()][1:],
                         [': 5.2 s after it Mudae said: "Player, you can\'t react to kakera for 45 min."'])   # and no card of the player's
        self.later(1)
        self.say(2, self.NO_KAKERA)   # one press is refused once: this one is somebody's own
        self.assertIn("card 2 new", self.main.take()[0])

    async def test_an_earlier_press_still_without_an_answer(self):
        self.two_rolls(button("k|p", "kakeraP"), button("k|y", "kakeraY"))
        await self.accepted(1)
        self.later(2.5)
        await self.accepted(1, self.TREE)
        self.main.take()
        self.say(1, self.NO_KAKERA)
        self.later(5)
        self.assertRegex(self.main.take()[0], r'"A Tree": .*→ accepted after 183 ms; Mudae \(not sure which press: 1 or 2\): "Player, ')

    async def test_another_account_is_quicker_with_the_reply(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        task, nonce = await self.main.press(1)
        self.clock.now += 0.2
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", game_message("1330000000000000211", content="Too late!", interaction_metadata={
            "id": "900", "type": 3, "user": {"id": MAIN}, "interacted_message_id": ROLL}))
        self.answer(self.main, nonce)
        self.assertTrue((await task).successful)
        self.later(3)
        line, = self.main.take()
        self.assertRegex(line, r'press 1 by the bot .*→ refused after 200 ms: "Too late!"')

    async def test_an_older_edit_that_comes_late(self):
        def board(*found):
            fields = [button("s|{}".format(index), found[index] if index < len(found) else "spU") for index in range(4)]
            return from_game(ROLL, "Find them", components=[{"type": 1, "components": fields}],
                             edited_timestamp="2026-01-02T03:05:0{}.000000+00:00".format(len(found)) if found else None)
        alt = await Account(self.recorder, user=ALT, name="Helper").start()
        for account in (self.main, alt):
            account.get("MESSAGE_CREATE", board())
        await self.accepted(1)
        for account in (self.main, alt):
            for found in (("spG",), ("spG", "spP")):
                account.get("MESSAGE_UPDATE", board(*found))
        self.later(5)
        self.assertRegex(self.main.take()[0], r'the message: button 1 emoji "spU" → "spG", button 2 emoji "spU" → "spP"$')
        await self.accepted(3)   # and one that was on its way before the press
        alt.get("MESSAGE_UPDATE", board("spG"))
        self.later(5)
        self.assertRegex(self.main.take()[0], r"→ accepted after 183 ms; nothing seen after it$")


class ByHandTests(PressCase):
    async def test_a_win_and_a_marriage_the_bot_pressed_nothing_for(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP"), button("k|y", "kakeraY")]))
        self.main.get("MESSAGE_CREATE", roll("1330000000000000210", "A Tree", [button("c|1", label="Marry")]))
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000211", KAKERA.format("Y") + "**Player +402** ($k)"))
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000212", "💖 **Player** and **A Tree** are now married! 💖"))
        self.main.get("MESSAGE_UPDATE", roll("1330000000000000210", "A Tree", footer="Belongs to Player"))
        self.later(1)
        win, claim = self.main.take()
        self.assertRegex(win, r'press 1 by hand \(likely: the bot pressed nothing for this\) at \S+ on "A Flower": button 2 \[0\.1\] emoji="kakeraY" '
                              r'custom_id="k\|y" message={} → Mudae: ":kakeraY: Player \+402 \(\$k\)"$'.format(ROLL))
        self.assertRegex(claim, r'press 2 by hand .* on "A Tree": button 1 .*→ the message: its buttons are gone, footer .*; Mudae: "💖 Player and')

    async def test_a_reply_that_names_the_press(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP"), button("k|y", "kakeraY")]))
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", game_message("1330000000000000211", content="Too late!", flags=64, interaction_metadata={
            "id": "900", "type": 3, "user": {"id": MAIN}, "interacted_message_id": ROLL}))
        self.later(1)
        self.assertRegex(self.main.take()[0], r'press 1 by hand at \S+ on "A Flower": a button message={} → refused: "Too late!"$'.format(ROLL))

    async def test_what_is_no_press_by_hand(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        for index, words in enumerate((KAKERA.format("P") + "**Neighbour +402** ($k)", "💖 **Neighbour** and **A Flower** are now married! 💖",
                                       "**Player**, you __can__ claim right now!")):
            self.main.get("MESSAGE_CREATE", from_game("133000000000000022{}".format(index), words))
        # The bot claims with a reaction where a card has no buttons.
        await self.main.client.http.request(discord.http.Route(
            "PUT", "/channels/{channel_id}/messages/{message_id}/reactions/{emoji}/@me", channel_id=int(ROOM), message_id=int(ROLL), emoji="x"))
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000230", "💖 **Player** and **A Flower** are now married! 💖"))
        self.later(3)
        self.assertEqual(self.main.take(), [])
        self.later(60)
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000231", "💖 **Player** and **A Stone** are now married! 💖"))
        self.later(3)
        self.assertRegex(self.main.take()[0], r'by hand .* on "A Stone": a button → Mudae: ')


class CostTests(PressCase):
    async def press_once(self, account):
        account.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        with mock.patch("discord.components._generate_nonce", return_value="1330000000000000999"):
            task, nonce = await account.press(1)
        task.cancel()
        return account.requests

    async def test_the_same_single_request_at_the_same_moment(self):
        off = await Account(self.recorder, user=ALT).start(on=False)
        with_it, without = await self.press_once(self.main), await self.press_once(off)
        self.assertEqual(len(with_it), 1)
        self.assertEqual([(method, path, dict(options, json=dict(options["json"], session_id=""))) for method, path, options in with_it],
                         [(method, path, dict(options, json=dict(options["json"], session_id=""))) for method, path, options in without])
        for account in (self.main, off):
            account.requests.clear()
            click = account.button(1).click()
            click.send(None)   # the first step of the click alone: the request has left
            self.assertEqual(len(account.requests), 1)
            click.close()

    async def test_off_does_nothing_at_all(self):
        off = await Account(self.recorder, user=ALT).start(on=False)
        http, parsers = off.client.http, off.client._connection.parsers
        self.assertIs(http.request, off.request)
        self.assertNotIn("interact", http.__dict__)
        self.assertFalse([event for event, handler in parsers.items() if getattr(handler, "__module__", "") == record.__name__])
        with mock.patch.object(self.recorder, "put") as put, mock.patch.object(self.recorder, "expect") as expect:
            await self.press_once(off)
            off.get("MESSAGE_CREATE", from_game("1330000000000000202", KAKERA.format("P") + "**Player +402** ($k)"))
        put.assert_not_called()
        expect.assert_not_called()

        # Switched off while a press is out: its line comes at once and nothing stays behind.
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        task, _nonce = await self.main.press(1)
        self.main.seat.switch(False)
        lines = self.main.take()
        self.assertRegex(lines[0], r"press 1 by the bot .* → the recording ended before the answer$")
        self.assertEqual(lines[1:], ["buttons: recording is off"])
        self.assertIs(self.main.client.http.request, self.main.request)
        self.assertNotIn("interact", self.main.client.http.__dict__)
        task.cancel()

    async def test_a_busy_hour_of_presses_leaves_the_cards_their_lines(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        with mock.patch.object(record, "PRESSES_PER_HOUR", 3):
            for _ in range(8):
                await self.accepted(1)
                self.later(3)
            lines = self.main.take()
            self.assertEqual(len([line for line in lines if " → " in line]), 3)
            self.assertRegex(lines[3], r"^buttons presses by the bot: 3 lines in one hour are the limit; the next ones are left out until \d\d:\d\d$")
            self.assertEqual(len(lines), 4)
            for data in (typed("$shop"), shop_card()):
                self.recorder.put(self.main.seat, "MESSAGE_CREATE", data)
            self.recorder.put(self.main.seat, "MESSAGE_UPDATE", shop_update(1, page=2))
            self.assertIn("likely: button 12", self.main.take()[-1])
            self.main.get("MESSAGE_CREATE", from_game("1330000000000000299", KAKERA.format("Y") + "**Player +1** ($k)"))
            self.later(60)
            self.assertIn("by hand", self.main.take()[0])
            self.later(3600)
            await self.accepted(1)
            self.later(3)
        self.assertEqual(self.main.take()[0], "buttons presses by the bot are written again; 5 were left out")
        with mock.patch.object(record, "LINES_PER_HOUR", 1):
            await self.accepted(1)
            self.later(3)
        self.assertIn("press 11 by the bot", self.main.take()[0])   # and the other way round

    async def test_odd_answers_and_a_broken_recorder_never_reach_the_press(self):
        self.main.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
        with mock.patch.object(self.recorder, "put", side_effect=RuntimeError):
            await self.accepted(1)
        task, nonce = await self.main.press(1)
        for data in ({"id": ROLL, "components": "x", "embeds": [None], "content": 5, "author": {"id": GAME}}, {"id": ROLL}, {"id": ROLL, "components": [None]}):
            self.recorder.put(self.main.seat, "MESSAGE_UPDATE", data)
        self.recorder.put(self.main.seat, "MESSAGE_CREATE", {"id": "9", "author": {"id": GAME}, "content": 7, "interaction": [], "flags": "x"})
        self.answer(self.main, nonce)
        self.assertTrue((await task).successful)
        self.later(3)
        self.assertEqual(len([line for line in self.main.take() if "press 1 by the bot" in line]), 1)

    async def test_no_token_and_no_mail_in_a_line(self):
        self.main.get("MESSAGE_CREATE", roll(name="Mail " + MAIL, buttons=[button(TOKEN, label="Go")]))
        await self.accepted(1)
        self.main.get("MESSAGE_CREATE", from_game("1330000000000000202", "**Player**, {} {} cannot".format(TOKEN, MAIL)))
        self.later(2)
        line, = self.main.take()
        for secret in (TOKEN, MAIL):
            self.assertNotIn(secret, line)
        self.assertIn('Mudae (not sure which press): "Player, ', line)


class ThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_line_comes_by_itself_and_the_thread_ends(self):
        recorder = record.Recorder()
        with mock.patch.object(record, "IDLE_SECONDS", 0.05), mock.patch.object(presses, "SETTLE_SECONDS", 0.05):
            account = await Account(recorder).start()
            account.get("MESSAGE_CREATE", roll(buttons=[button("k|p", "kakeraP")]))
            task, nonce = await account.press(1)
            account.get("INTERACTION_CREATE", {"id": "7", "nonce": nonce})
            account.get("INTERACTION_SUCCESS", {"id": "7", "nonce": nonce})
            await task
            deadline = time.monotonic() + 10
            while recorder._thread is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
        self.assertIsNone(recorder._thread)
        self.assertRegex(account.lines[-1], r"press 1 by the bot .*accepted after \d+ ms; nothing seen after it$")


if __name__ == "__main__":
    unittest.main()
