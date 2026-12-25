"""Record button presses: the player's own presses, from the raw gateway data to the log lines.

The payloads follow the shape of a components v2 card with ten sections; every
name, id and wording in them is made up.
"""

import copy
import json
import re
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import discord
from discord.ext import commands

from mudae_core import button_record as record
from mudae_core import bot_config, config
from mudae_core.message_parts import MAIL_REMOVED, TOKEN_REMOVED, guess_button, parts_of, quote, redact_keep_ids
from tests.test_kakera_snipe_ownership import _create_test_client

GAME = "555000000000000001"
MAIN = "555000000000000002"
ALT = "555000000000000003"
STRANGER = "555000000000000004"
GUILD = "777000000000000001"
ROOM = "888000000000000001"
SHOP = "1330000000000000101"
# Not a real token: the id of the made-up account above in base64, then filler.
TOKEN = ".".join(("NTU1MDAwMDAwMDAwMDAwMDAy", "GfAkEx", "aaaaBBBBccccDDDDeeeeFFFFgggg1111"))  # made up; in pieces, or it is taken for a real one
MAIL = "somebody@example.org"
LEVELS = {1: 3, 2: 10, 3: 0, 4: 6, 5: 2, 6: 3, 7: 10, 8: 1, 9: 5, 10: 4}


def sphere(name, number):
    return {"id": str(1437140700604137000 + number), "name": name, "animated": False}


def section(number, level, first):
    if level >= 10:
        button = {"type": 2, "id": 90 + number, "style": 2, "label": "MAX", "disabled": True,
                  "custom_id": "oushop|buy|{}|max|0".format(number)}
        tag, effect = "[MAX]", "**60%**"
    else:
        price = (level + 1) * 4000
        button = {"type": 2, "id": 90 + number, "style": 2, "label": "{}K".format(price // 1000),
                  "emoji": sphere("sp{}".format(number), number),
                  "custom_id": "oushop|buy|{}|{}|{}".format(number, level, price)}
        tag, effect = "[LVL {}]".format(level), "{}% > **{}%**".format(level * 5, level * 5 + 5)
    return {"type": 9, "id": 10 + number, "accessory": button, "components": [
        {"type": 10, "id": 50 + number, "content": "**{}** Garden perk {}\n{} chance of {}".format(
            tag, number, effect, first[number % len(first)])}]}


def shop(levels=None, page=1, balance=61000):
    levels = levels or LEVELS
    words = ("a second flower", "early rain", "a longer night") if page == 1 else ("loud bells", "warm stones", "paper boats")
    offset = 0 if page == 1 else 10
    parts = [{"type": 10, "id": 2, "content": "# Garden shop\nYou have **{}** petals".format(balance)}, {"type": 14, "id": 3, "divider": True, "spacing": 1}]
    parts += [section(offset + number, level, words) for number, level in levels.items()]
    parts += [{"type": 14, "id": 4}, {"type": 10, "id": 5, "content": "-# Page {}/2".format(page)},
              {"type": 1, "id": 6, "components": [
                  {"type": 2, "id": 7, "style": 1, "label": "Perks 1-10", "custom_id": "oushop|page|1", "disabled": page == 1},
                  {"type": 2, "id": 8, "style": 1, "emoji": {"id": None, "name": "➡️"}, "custom_id": "oushop|page|2", "disabled": page == 2}]}]
    return [{"type": 17, "id": 1, "accent_color": 0x57F287, "spoiler": False, "components": parts}]


def game_message(key=SHOP, **more):
    data = {"id": key, "channel_id": ROOM, "guild_id": GUILD, "type": 0, "flags": 0, "content": "", "embeds": [], "components": [],
            "attachments": [], "timestamp": "2026-01-02T03:04:05.000000+00:00", "edited_timestamp": None,
            "author": {"id": GAME, "username": "gamebot", "bot": True}}
    data.update(more)
    return data


def shop_card(**more):
    return game_message(flags=1 << 15, components=shop(**more))


def shop_update(second, **more):
    return dict(shop_card(**more), edited_timestamp="2026-01-02T03:05:{:02d}.000000+00:00".format(second))


def typed(content, key="1330000000000000100", author=MAIN, nonce="111", channel=ROOM, **more):
    return dict({"id": key, "channel_id": channel, "guild_id": GUILD, "type": 0, "flags": 0, "content": content, "nonce": nonce,
                 "author": {"id": author, "username": "player" + author[-1]}, "member": {"nick": "Player"}}, **more)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# The words of a real shop card (ids and numbers are invented).
RECORDED = {
    1: "A part of the spawn chance bonus applied by **perk 1** is also applied to the character upgraded. Part: {} > **{}**\n\u200b",
    2: "A megasphere has 1/50 to appear when you roll any of your claimed characters. 1 megasphere per day (increased with "
       "**perk 2**, see $s megasphere). Number of rewards per megasphere: {} > **{}**\n\u200b",
    3: "The additional kakera button spawned by **perk 3** has a chance to never include blue kakera (or yellow if Sapphire "
       "IV): {} > **{}**\n\u200b",
    4: "When you get a key thanks to **perk 4**, there is a chance to get an Omega key. These keys can be added to any "
       "character of your collection (see $ok). Chance: {} > **{}**\n\u200b",
    5: "When a kakera button gives spheres thanks to **perk 5**, there is a slight chance to get +1 $ot. Chance for each sphere "
       "earned (multiplied by the number of spheres given by the perk 5 level, the value displayed with $op): {} > **{}**",
    6: "The wish spawned from **perk 6** has a chance to be an unclaimed wish from your wishlist if there is any. This claim is "
       "**free** and indicated with a green background (limited to one time per day). Chance: {} > **{}**\nClaimed wishes that "
       "you own spawned from perk 6 have a chance to give +1 Omega key: **500%**\n\u200b",
    7: "All chaos kakera spawned by **perk 7** have a chance to give double rewards (except for special character spawns and "
       "discount), indicated with a blue background: {} > **{}**\n\u200b",
    8: "On characters fully upgraded, the kakera buttons of **perk 8** give more kakera. Boost (additive with $bk): {} > **{}**\n"
       "When clicking on kakera buttons spawned by **perk 8** on a wished and fully upgraded character you didn't starwish, a "
       "part of the starwish kakera bonus (see $swx) is applied: 20% > **30%**\n\u200b",
    9: "More sphere buttons spawned by **perk 9** can be clicked per day: +{} > **+{}**\nSpheres clicked from **perk 9** give "
       "more spheres: 30% > **40% **\n\u200b",
    10: "The first $oh of the day has a chance to give 1 $ot for each character you have fully upgraded (120 characters max): "
        "{} > **{}**",
}
RECORDED_STEPS = {1: "{}0%", 2: "{}", 3: "{}0%", 4: "{}%", 5: "0.{}%", 6: "{}%", 7: "{}%", 8: "{}%", 9: "{}", 10: "{}%"}
COMMAND_ID = 900000000000000100
GUILD_ID = 900000000000000777


def recorded_card(levels, stock, message_id=9000, command=COMMAND_ID):
    """The shop as it really looks: the stock at the top, the price in the emoji's name, every button of
    a card named after the command that opened it, and grey where the spheres do not reach."""
    head = ("Upgrade bonuses given by ouroperks. These bonuses are applied to ALL characters. Use $shoprefund to refund spheres. "
            "Type **$oo** for fragments.\nEach bonus has 10 levels (cost increased by **+4,000** per level).\n"
            "You have **{:,}** <:sp:900000000000000001>".format(stock))
    parts = [{"type": 9, "components": [{"type": 10, "content": head}],
              "accessory": {"type": 11, "description": "avatar", "media": {"url": "https://example.com/avatar.webp"}}},
             {"type": 14, "divider": True, "spacing": 1}]
    for perk, level in sorted(levels.items()):
        price, step = (level + 1) * 4, RECORDED_STEPS[perk]
        text = RECORDED[perk].format(step.format(level * 2), step.format(level * 2 + 2))
        parts.append({"type": 9, "components": [{"type": 10, "content": "[**{}**]  {}".format(
            "MAX" if level == 10 else "LVL {}".format(level), text)}],
            "accessory": {"type": 2, "style": 2, "custom_id": "{}p{}p{}".format(command, GUILD_ID, perk - 1),
                          "emoji": {"id": "900000000000000002", "name": "spMax" if level == 10 else "sp{}k".format(price)},
                          "disabled": level == 10 or stock < price * 1000}})
        if perk == 5:
            parts.append({"type": 14, "divider": True, "spacing": 2})
    return {"id": str(message_id), "channel_id": ROOM, "author": {"id": GAME}, "flags": 1 << 15,
            "content": "", "embeds": [], "mentions": [],
            "components": [{"type": 17, "accent_color": 8032344, "components": parts}]}


class Player:
    """A discord.py-self client without a network: only its gateway table and its request function are used."""

    def __init__(self, recorder, user=MAIN, name="Garden", label=""):
        self.seen = []
        parsers = {event: self._parser(event) for event in record.EVENTS if event != "INTERACTION_FAILURE"}
        self.client = commands.Bot(command_prefix="!", self_bot=True)
        self.client._connection.parsers.update(parsers)
        self.client._connection.user = SimpleNamespace(id=int(user), name="player", mutual_guilds=[])
        self.client.mudae_prefix = "$"
        self.client.roll_command = "wa"
        self.sent = []

        async def request(route, **options):
            self.sent.append((route.path, options))
        self.client.http.request = request
        self.lines = []
        self.name = name
        self.seat = record.Seat(self.client, GAME, lambda line: self.lines.append(label + line), recorder)
        self.client.button_record = self.seat

    def _parser(self, event):
        return lambda data: self.seen.append((event, copy.deepcopy(data)))

    def get(self, event, data):
        """What the library does with one gateway event."""
        func = self.client._connection.parsers.get(event)
        if func is not None:
            func(copy.deepcopy(data))


class Case(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.recorder = record.Recorder(clock=self.clock, threaded=False)
        self.main = Player(self.recorder)
        self.main.seat.switch(True)
        self.main.lines.clear()

    def later(self, seconds):
        self.clock.now += seconds

    def open_shop(self):
        self.main.get("MESSAGE_CREATE", typed("$shop"))
        self.later(0.9)
        self.main.get("MESSAGE_CREATE", shop_card())

    def take(self):
        lines, self.main.lines[:] = list(self.main.lines), []
        return lines


def body(lines):
    """The lines of an entry without «buttons card 1 new (3/40)»."""
    return [re.sub(r"^buttons (?:[a-zA-Z_ ]+? \d*[a-z ,]*|[a-z ]+)(?: ?\(\d+/\d+\))? ", "", line) for line in lines]


BUTTON_RE = re.compile(r"\[(?P<place>[^\]]+)\] button (?P<number>\d+) (?P<rest>.*)$")


def fields_in(rest):
    """``key=value`` pairs of a line, read back as a program would."""
    found, index, decoder = {}, 0, json.JSONDecoder()
    while index < len(rest):
        key, _, tail = rest[index:].partition("=")
        start = index + len(key) + 1
        if tail.startswith('"'):
            value, index = decoder.raw_decode(rest, start)
        else:
            value = tail.split(" ", 1)[0]
            index = start + len(value)
        key, piece, _ = (key.strip().rpartition(".") if re.search(r"\.\d+/\d+$", key) else (key.strip(), "", ""))
        found[key] = found.get(key, "") + value if piece else value
        while index < len(rest) and rest[index] == " ":
            index += 1
    return found


def buttons_in(text):
    """Every button of the first new card in the log lines."""
    out = []
    for line in text.splitlines():
        match = BUTTON_RE.search(line)
        if match and " card 1 new (" in line:
            out.append(dict(fields_in(match.group("rest")), place=match.group("place")))
    return out


def raw_buttons(components, place=""):
    for index, item in enumerate(components):
        here = place + str(index)
        for child, inner in ([(item, here)] + ([(item["accessory"], here + ".a")] if "accessory" in item else [])):
            if child.get("type") == 2:
                yield inner, child
        yield from raw_buttons(item.get("components") or [], here + ".")


class ShopTests(Case):
    def test_the_command_and_the_whole_card_are_written(self):
        self.open_shop()
        lines = self.take()
        self.assertEqual(lines[0], 'buttons command 1 typed by hand: text="$shop" message=1330000000000000100 '
                                   'channel={} guild={}'.format(ROOM, GUILD))
        self.assertRegex(lines[1], r"^buttons card 1 new \(1/\d+\) answers command 1, 0\.9 s after it: message={} .*"
                                   r"flags=32768 \(components v2\)".format(SHOP))
        text = "\n".join(lines)
        self.assertIn("[0] container type=17 accent=#57f287 spoiler=no", text)
        self.assertIn('  [0.2] section type=9', text)
        self.assertIn('    [0.2.0] text type=10 text="**[LVL 3]** Garden perk 1\\n15% > **20%** chance of early rain"', text)
        self.assertIn('    [0.2.a] button 1 type=2 style=2(grey) label="16K" emoji="sp1" emoji_id=1437140700604137001 '
                      'custom_id="oushop|buy|1|3|16000" disabled=no', text)
        total = len(lines) - 1
        self.assertIn("({0}/{0})".format(total), lines[-1])

    def test_a_level_raised(self):
        self.open_shop()
        self.take()
        self.later(6.5)
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{1: 4}}, balance=45000))
        lines = self.take()
        text = "\n".join(lines)
        self.assertIn("card 1 change (1/5) 6.5 s after the change before: message={}".format(SHOP), lines[0])
        self.assertIn('text: "**[LVL 3]** Garden perk 1\\n15% > **20%** chance of early rain" → "**[LVL 4]**', text)
        self.assertIn('label: "16K" → "20K"', text)
        self.assertNotIn("perk 2", text)
        self.assertRegex(lines[-1], r'likely: button 1 \[0\.2\.a\] label="16K" .* — the text beside it went LVL 3 → LVL 4$')
        self.assertLess(len(lines), 9)

    def test_the_last_level_greys_the_button(self):
        self.open_shop()
        self.take()
        self.later(2)
        levels = {**LEVELS, **{4: 10}}
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels=levels))
        lines = self.take()
        self.assertIn("disabled: no → yes", "\n".join(lines))
        self.assertRegex(lines[-1], r"likely: button 4 .*LVL 6 → MAX$")

    def test_the_page_is_switched(self):
        self.open_shop()
        self.take()
        self.later(3)
        self.main.get("MESSAGE_UPDATE", shop_update(1, page=2))
        text = "\n".join(self.take())
        self.assertIn('[0.13] text: "-# Page 1/2" → "-# Page 2/2"', text)
        self.assertRegex(text, r'likely: button 12 \[0\.14\.1\] emoji="➡\ufe0f" custom_id="oushop\|page\|2" — the page changed')
        self.later(3)
        self.main.get("MESSAGE_UPDATE", shop_update(2, page=1))
        self.assertRegex(self.take()[-1], r'likely: button 11 .*page\|1"')

    def test_a_question_its_answer_and_the_tick(self):
        self.open_shop()
        self.take()
        self.later(4)
        self.main.get("MESSAGE_CREATE", game_message("1330000000000000102", content="Raise **perk 5** for 12,000? (y/n/yes/no)"))
        lines = self.take()
        self.assertIn('text="Raise **perk 5** for 12,000? (y/n/yes/no)"', "\n".join(lines))
        self.later(2)
        self.main.get("MESSAGE_CREATE", typed("y", key="1330000000000000103"))
        self.assertIn('buttons command 1 answered by hand: text="y"', self.take()[0])
        self.later(1)
        tick = {"message_id": "1330000000000000103", "channel_id": ROOM, "guild_id": GUILD, "user_id": GAME, "emoji": {"id": None, "name": "✅"}}
        self.main.get("MESSAGE_REACTION_ADD", tick)
        self.assertRegex(self.take()[0], r'^buttons command 1 the game bot added a reaction, 1\.0 s after it: emoji="✅"')
        self.main.get("MESSAGE_REACTION_ADD", tick)
        self.assertEqual(self.take(), [])

    def test_a_private_reply_and_a_refusal(self):
        self.open_shop()
        self.take()
        self.later(5)
        self.main.get("MESSAGE_CREATE", game_message(
            "1330000000000000104", flags=64, content="You need 3,000 more petals.",
            message_reference={"message_id": SHOP, "channel_id": ROOM},
            interaction_metadata={"id": "1330000000000000900", "type": 3, "user": {"id": MAIN, "username": "player2"},
                                  "interacted_message_id": SHOP}))
        text = "\n".join(self.take())
        self.assertIn("card 2 new (1/2) answers a press on card 1, 5.0 s after its last change:", text)
        self.assertIn("flags=64 (only you can see it)", text)
        self.assertIn("interaction=1330000000000000900 pressed_on={}".format(SHOP), text)
        self.assertIn('text="You need 3,000 more petals."', text)

    def test_the_card_is_deleted_and_the_deletion_is_told_once(self):
        self.open_shop()
        self.take()
        self.later(100)
        self.main.get("MESSAGE_DELETE", {"id": SHOP, "channel_id": ROOM, "guild_id": GUILD})
        lines = self.take()
        self.assertIn("card 1 deleted (1/2) 1 min 40 s after the change before: message={}".format(SHOP), lines[0])
        self.main.get("MESSAGE_DELETE", {"id": SHOP, "channel_id": ROOM, "guild_id": GUILD})
        self.assertEqual(self.take(), [])

    def test_every_button_going_grey_is_no_press(self):
        self.open_shop()
        self.take()
        closed = shop()
        for _place, button in raw_buttons(closed):
            button["disabled"] = True
        self.main.get("MESSAGE_UPDATE", dict(shop_update(1), components=closed))
        self.assertIn("likely: not a button, or its last one", self.take()[-1])

    def test_interaction_events_by_hand_and_a_name_the_library_does_not_know(self):
        self.open_shop()
        self.take()
        self.main.get("INTERACTION_CREATE", {"id": "1330000000000000901", "nonce": "42", "token": TOKEN})
        self.later(0.4)
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{5: 3}}))
        self.main.get("INTERACTION_FAILURE", {"id": "1330000000000000901", "nonce": "42", "reason_code": 3})
        lines = self.take()
        self.assertEqual(lines[0], "buttons event INTERACTION_CREATE for something pressed or sent by hand: id=1330000000000000901 nonce=42")
        self.assertIn("likely: button 5", "\n".join(lines))
        self.assertIn("INTERACTION_CREATE (id 1330000000000000901) came 0.4 s before", "\n".join(lines))
        self.assertIn("reason_code=3", lines[-1])
        self.assertNotIn(TOKEN[:20], "\n".join(lines))

    def test_a_window_to_fill_in(self):
        self.main.get("INTERACTION_MODAL_CREATE", {
            "id": "1330000000000000905", "nonce": "43", "custom_id": "oushop|amount", "title": "How many levels?",
            "components": [{"type": 18, "label": "Levels", "component": {"type": 4, "custom_id": "n", "style": 1, "required": True}}]})
        text = "\n".join(self.take())
        self.assertIn('window 1 opened (1/3) with these fields to fill in: id=1330000000000000905 nonce=43 title="How many levels?"', text)
        self.assertIn('  [0.c] text input type=4 style=1 custom_id="n" required=yes', text)

    def test_menus_and_embeds(self):
        self.main.get("MESSAGE_CREATE", typed("$op"))
        self.main.get("MESSAGE_CREATE", game_message(embeds=[{
            "type": "rich", "title": "Perks", "description": "One of\nthese", "color": 255, "fields": [{"name": "A", "value": "B", "inline": True}],
            "footer": {"text": "1 / 4"}, "image": {"url": "https://cdn.discordapp.com/a/b.png?ex=1&hm=2", "proxy_url": "x"}}],
            components=[{"type": 1, "components": [{"type": 3, "custom_id": "pick", "placeholder": "Choose", "min_values": 1, "max_values": 1, "options": [
                {"label": "First", "value": "1", "description": "d", "default": True}, {"label": "Second", "value": "2"}]}]}]))
        text = "\n".join(self.take())
        self.assertIn('[e0] embed title="Perks" description="One of\\nthese" color=#0000ff', text)
        self.assertIn('footer="1 / 4" image="https://cdn.discordapp.com/a/b.png"', text)
        self.assertIn('  [e0.f0] field name="A" value="B" inline=yes', text)
        self.assertIn('  [0.0] menu type=3 custom_id="pick" placeholder="Choose" min_values=1 max_values=1', text)
        self.assertIn('    [0.0.o1] option label="Second" value="2"', text)


class WhoseCardTests(Case):
    def roll(self, key, **more):
        return game_message(key, embeds=[{"author": {"name": "Somebody"}, "image": {"url": "https://example.org/x.png"}}], **more)

    def test_rolls_and_other_players_are_left_out(self):
        self.main.get("MESSAGE_CREATE", typed("$wa", key="1"))
        self.main.get("MESSAGE_CREATE", self.roll("2"))
        self.main.get("MESSAGE_CREATE", typed("$shop", key="3", author=STRANGER))
        self.main.get("MESSAGE_CREATE", shop_card())
        self.main.get("MESSAGE_UPDATE", shop_update(1, page=2))
        self.main.get("MESSAGE_CREATE", game_message("4", interaction_metadata={"id": "9", "user": {"id": STRANGER}}, content="hi"))
        self.assertEqual(self.take(), [])

    def test_a_roll_between_the_command_and_its_answer(self):
        self.main.get("MESSAGE_CREATE", typed("$shop"))
        self.main.get("MESSAGE_CREATE", typed("$wa", key="5", author=STRANGER, member={"nick": "Stranger"}))
        self.main.get("MESSAGE_CREATE", self.roll("6"))
        self.main.get("MESSAGE_CREATE", game_message("7", content="**Stranger**, wait 3 min"))
        self.main.get("MESSAGE_CREATE", shop_card())
        text = "\n".join(self.take())
        self.assertRegex(text, r"card 1 new \(1/\d+\) answers command 1, 0\.0 s after it: message={} ".format(SHOP))
        self.assertNotIn("card 2", text)
        self.assertNotIn("Stranger", text)

    def test_a_card_that_may_be_the_answer_to_somebody_else(self):
        self.main.get("MESSAGE_CREATE", typed("$shop"))
        self.main.get("MESSAGE_CREATE", typed("$mm", key="5", author=STRANGER))
        self.main.get("MESSAGE_CREATE", shop_card())
        self.assertIn('answers command 1, 0.0 s after it (not sure: "$mm" was asked here 0.0 s before)', self.take()[1])
        self.later(3)
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{1: 4}}))
        text = "\n".join(self.take())
        self.assertIn("not sure that this card is yours; if it is: button 1 ", text)
        self.assertNotIn("likely", text)

    def test_a_command_answered_before_explains_nothing_more(self):
        self.main.get("MESSAGE_CREATE", typed("$mm", key="5", author=STRANGER))
        self.main.get("MESSAGE_CREATE", self.pages("6", 1))
        self.open_shop()
        self.assertIn("card 1 new (1/39) answers command 1, 0.9 s after it: message={} ".format(SHOP), self.take()[1])

    def test_what_the_app_types_and_presses_is_not_by_hand(self):
        client = self.main.client
        route = discord.http.Route("POST", "/channels/{channel_id}/messages", channel_id=int(ROOM))
        press = discord.http.Route("POST", "/interactions")

        def send(nonce, text):
            client.http.request(route, json={"nonce": nonce, "content": text}).close()
        send("500", "$tu")
        self.main.get("MESSAGE_CREATE", typed("$tu", key="10", nonce="500"))
        self.main.get("MESSAGE_CREATE", game_message("11", content="you __can__ claim"))
        client.http.request(press, json={"nonce": "501", "message_id": "2", "data": {"custom_id": "claim"}}).close()
        self.main.get("INTERACTION_CREATE", {"id": "600", "nonce": "501"})
        self.main.get("MESSAGE_CREATE", game_message("12", flags=64, content="Too late", interaction_metadata={
            "id": "600", "user": {"id": MAIN}, "interacted_message_id": "2"}))
        self.assertEqual(self.take(), [])   # the press has its own line, once it is over (tests/test_button_presses.py)

        self.open_shop()
        self.take()
        client.http.request(press, json={"nonce": "502", "message_id": SHOP, "data": {"custom_id": "oushop|buy|5|2|12000"}}).close()
        self.main.get("INTERACTION_CREATE", {"id": "601", "nonce": "502"})
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{5: 3}}))
        lines = self.take()
        self.assertTrue(all("buttons card 1 change" in line for line in lines))
        self.assertIn("pressed by the bot, not by hand: button 5", lines[-1])

    def test_two_accounts_see_one_message_once(self):
        alt = Player(self.recorder, user=ALT, label="alt 1: ")
        alt.seat.switch(True)
        self.assertEqual(alt.lines, [])   # «recording is on» was said already
        for step in (("MESSAGE_CREATE", typed("$shop", author=ALT)), ("MESSAGE_CREATE", shop_card()),
                     ("MESSAGE_UPDATE", shop_update(1, page=2)), ("MESSAGE_UPDATE", shop_update(2, page=1))):
            self.main.get(*step)
            alt.get(*step)
        self.main.get("MESSAGE_UPDATE", shop_update(1, page=2))   # this one is late
        self.assertEqual(self.main.lines, [])                     # the account that typed writes
        text = "\n".join(alt.lines)
        self.assertEqual(text.count("typed by hand"), 1)
        self.assertEqual(text.count("likely:"), 2)
        self.assertEqual(text.count("new (1/"), 1)

    def test_a_card_that_was_open_before_the_switch(self):
        self.main.get("MESSAGE_UPDATE", shop_update(1))
        lines = self.take()
        self.assertIn("seen for the first time when it changed; not sure that it is yours", lines[0])
        self.assertIn("the state before is unknown", lines[1])
        self.assertIn("type the command again", lines[1])
        self.main.get("MESSAGE_UPDATE", shop_update(2, levels={**LEVELS, **{1: 4}}))
        self.assertIn("not sure that this card is yours; if it is: button 1 ", self.take()[-1])

        # Once a command shows where the player is, unknown cards of other channels are nobody's business.
        self.main.get("MESSAGE_CREATE", typed("$op", channel="888000000000000002"))
        self.take()
        self.main.get("MESSAGE_UPDATE", shop_update(3))
        self.main.get("MESSAGE_UPDATE", dict(shop_update(4), id="1330000000000000199"))
        self.assertEqual(self.take(), [])
        mine = dict(shop_update(5), id="1330000000000000198")
        mine["components"][0]["components"][2]["accessory"]["custom_id"] = "oushop|{}|1".format(MAIN)
        self.main.get("MESSAGE_UPDATE", mine)
        self.assertIn("seen for the first time when it changed; it names you", self.take()[0])

    def test_a_press_by_hand_does_not_make_other_cards_the_players(self):
        self.open_shop()
        self.main.get("MESSAGE_CREATE", typed("$wa", key="39", author=STRANGER))
        self.main.get("MESSAGE_CREATE", self.roll("40"))
        self.main.get("MESSAGE_CREATE", typed("$mm", key="41", author=STRANGER))
        self.main.get("MESSAGE_CREATE", self.pages("42", 1))
        self.main.get("INTERACTION_CREATE", {"id": "1330000000000000901", "nonce": "42"})
        self.take()
        self.later(2)
        for data in (self.roll("43", channel_id="888000000000000002"), self.pages("44", 2, channel_id="888000000000000002"),
                     self.roll("40", content="x"), self.pages("42", 2)):
            self.main.get("MESSAGE_UPDATE", dict({"components": shop()}, **data))
        self.assertEqual(self.take(), [])

    def pages(self, key, page, **more):
        arrows = [{"type": 2, "style": 2, "custom_id": name, "emoji": {"id": None, "name": name}} for name in ("left", "right")]
        return game_message(key, embeds=[{"author": {"name": "The harem of somebody"}, "footer": {"text": "{} / 9".format(page)}}],
                            components=[{"type": 1, "components": arrows}], **more)

    def test_the_card_of_a_stranger_is_left_out_and_not_followed(self):
        self.open_shop()
        self.later(20)
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{1: 4}}))
        self.take()
        self.later(2)
        self.main.get("MESSAGE_CREATE", typed("$mm", key="50", author=STRANGER))
        self.later(0.6)
        self.main.get("MESSAGE_CREATE", self.pages("51", 1))
        self.assertEqual(self.take(), [
            'buttons left out one message of the game bot, 0.6 s after "$mm" by another player: message=51'])
        for page in range(2, 5):
            self.main.get("MESSAGE_UPDATE", self.pages("51", page))
        self.assertEqual(self.take(), [])
        # The command has its answer: the next card is the player's again.
        self.main.get("MESSAGE_CREATE", self.pages("52", 1))
        self.assertIn("came 2.6 s after the last change of card 1:", self.take()[0])

    def test_a_stranger_pressing_on_the_players_card(self):
        self.open_shop()
        self.take()
        self.main.get("MESSAGE_CREATE", game_message("60", content="This is not your card", interaction_metadata={
            "id": "9", "user": {"id": STRANGER}, "interacted_message_id": SHOP}))
        self.assertEqual(self.take(), [])


class UnlinkedTests(Case):
    """A plain message in the channel: no link to the press, no interaction event, long after the last change."""

    def say(self, key, content, **more):
        self.main.get("MESSAGE_CREATE", game_message(key, content=content, **more))
        return self.take()

    def setUp(self):
        super().setUp()
        self.open_shop()
        self.take()
        self.later(20)

    def test_a_refusal_and_a_question_that_name_the_player(self):
        lines = self.say("70", "**Player**, you need 3,000 more petals.")
        self.assertIn("card 2 new (1/2) came 20.0 s after the last change of card 1 and names you: message=70 ", lines[0])
        self.assertIn('text="**Player**, you need 3,000 more petals."', lines[1])
        self.later(20)
        self.main.get("MESSAGE_CREATE", typed("$wa", key="71", author=STRANGER))
        lines = self.say("72", "<@{}> raise **perk 5** for 12,000? (y/n)".format(MAIN))
        self.assertIn("came 40.0 s after the last change of card 1 and names you: message=72 ", lines[0])
        self.assertEqual(self.say("75", "", embeds=[{"image": {"url": "https://example.org/x.png"}}]), [])
        self.later(3)
        self.main.get("MESSAGE_CREATE", typed("y", key="73"))
        self.later(1)
        self.assertIn("answers command 1, 1.0 s after it: message=74 ", self.say("74", "Perk 5 raised!")[-2])

    def test_one_that_names_nobody(self):
        lines = self.say("70", "You need 3,000 more petals.")
        self.assertIn("came 20.0 s after the last change of card 1 (not sure: it names nobody): message=70 ", lines[0])
        lines = self.say("71", "**Perk 5**: 3,000 petals are missing")
        self.assertIn("(not sure: it begins with a name that is not yours): message=71 ", lines[0])
        self.main.get("MESSAGE_CREATE", typed("$tu", key="72", author=STRANGER))
        self.assertEqual(self.say("73", "you __can__ claim"), [
            'buttons left out one message of the game bot, 0.0 s after "$tu" by another player: message=73'])

    def test_the_answer_to_the_app_is_marked(self):
        self.main.client.http.request(discord.http.Route("POST", "/channels/{channel_id}/messages", channel_id=int(ROOM)),
                                      json={"nonce": "500", "content": "$tu"}).close()
        self.main.get("MESSAGE_CREATE", typed("$tu", key="70", nonce="500"))
        self.later(1)
        self.assertIn('(not sure: "$tu" was asked here 1.0 s before)', self.say("71", "**Player**, you __can__ claim")[0])
        self.assertIn("and names you: ", self.say("72", "**Player**, you need 3,000 more petals.")[0])

    def test_what_is_somebody_elses(self):
        self.main.get("MESSAGE_CREATE", typed("$rank", key="69", author=STRANGER, member={"nick": "Neighbour"}))
        self.later(11)
        for index, content in enumerate(("<@{}> has enough".format(STRANGER), "**Neighbour**, wait 3 min", "🌸 **Somebody +150** ($k)",
                                         "💖 **Somebody** and **A Flower** are now married! 💖")):
            self.assertEqual(self.say("7{}".format(index), content), [], content)
        self.assertEqual(self.say("80", "", embeds=[{"image": {"url": "https://example.org/x.png"}, "footer": {"text": "Belongs to Player"}}]), [])
        self.assertEqual(self.say("81", "**Player**, wait", channel_id="888000000000000002"), [])
        self.assertEqual(self.say("82", "Done", message_reference={"message_id": "69"}), [])

    def test_after_the_card_was_deleted(self):
        self.main.get("MESSAGE_DELETE", {"id": SHOP, "channel_id": ROOM, "guild_id": GUILD})
        self.take()
        self.later(2)
        self.assertIn("came 2.0 s after the last change of card 1: message=70 ", self.say("70", "Raised!")[0])

    def test_they_do_not_make_the_watch_longer(self):
        for minute in range(14):
            self.later(60)
            self.assertTrue(self.say("7{:02d}".format(minute), "You need 3,000 more petals."))
        self.later(60)
        self.assertEqual(self.say("799", "**Player**, you need 3,000 more petals."), [])


class LimitTests(Case):
    def test_watched_for_15_minutes_after_the_last_change(self):
        self.open_shop()
        self.later(14 * 60)
        self.main.get("MESSAGE_UPDATE", shop_update(1, page=2))
        self.later(14 * 60)
        self.main.get("MESSAGE_UPDATE", shop_update(2, page=1))
        self.assertIn("card 1 change", self.take()[-1])
        self.later(15 * 60 + 1)
        self.main.get("MESSAGE_UPDATE", shop_update(3, page=2))
        self.assertEqual(self.take(), [])

    def test_twenty_cards_at_once(self):
        for index in range(25):
            self.main.get("MESSAGE_CREATE", typed("$im {}".format(index), key="a{}".format(index)))
            self.main.get("MESSAGE_CREATE", game_message("b{}".format(index), content="card"))
        self.assertEqual(len(self.recorder.cards), record.MAX_CARDS)

    def test_unsure_cards_make_room_first(self):
        self.open_shop()
        self.later(20)
        for index in range(25):
            self.main.get("MESSAGE_CREATE", game_message("b{}".format(index), content="something"))
        self.assertEqual(len(self.recorder.cards), record.MAX_CARDS)
        self.assertIn(SHOP, self.recorder.cards)

    def test_texts_that_name_the_player_never_push_out_the_open_card(self):
        self.open_shop()
        for index in range(60):
            self.later(10)
            self.main.get("MESSAGE_CREATE", game_message("b{}".format(index), content="**Player**, you can't react to kakera for **45** min."))
        self.take()
        self.main.get("MESSAGE_UPDATE", shop_update(1, levels={**LEVELS, **{1: 4}}))
        self.assertRegex(self.take()[-1], r"likely: button 1 .* — the text beside it went LVL 3 → LVL 4$")

    def test_the_newest_answer_to_a_command_stays_among_other_cards(self):
        self.open_shop()
        self.later(20)
        for index in range(record.MAX_CARDS + 5):
            card = dict(shop_card(), id="b{}".format(index))
            card["components"][0]["components"][2]["accessory"]["custom_id"] = "oushop|{}|1".format(MAIN)
            self.main.get("MESSAGE_CREATE", card)
        self.assertTrue(all(card.sure for card in self.recorder.cards.values()))
        self.assertEqual(len(self.recorder.cards), record.MAX_CARDS)
        self.assertIn(SHOP, self.recorder.cards)

    def test_the_hourly_limit_is_said_once_and_the_card_is_whole_again_later(self):
        self.open_shop()
        second = 0
        with mock.patch.object(record, "LINES_PER_HOUR", 60):
            for second in range(1, 8):
                self.main.get("MESSAGE_UPDATE", shop_update(second, page=second % 2 + 1))
            lines = self.take()
            self.assertEqual(len([line for line in lines if "in one hour are the limit" in line]), 1)
            self.later(700)
            self.main.get("MESSAGE_UPDATE", shop_update(second + 1, page=1))
            self.later(600)
            self.main.get("MESSAGE_UPDATE", shop_update(second + 2, page=2))
            self.later(600)
            self.main.get("MESSAGE_UPDATE", shop_update(second + 3, page=1))
            self.assertEqual(self.take(), [])
            self.later(890)
            self.main.get("MESSAGE_UPDATE", shop_update(second + 4, page=2))
            self.later(890)
            self.main.get("MESSAGE_UPDATE", shop_update(second + 5, page=1))
        lines = self.take()
        self.assertIn("recording goes on", lines[0])
        self.assertIn("the whole card now:", lines[1])
        self.assertEqual(len([line for line in lines if " button " in line]), 12)

    def test_broken_payloads_never_reach_the_bot(self):
        self.open_shop()
        self.take()
        deep = {"type": 17}
        for _ in range(60):
            deep = {"type": 17, "components": [deep]}
        odd = [None, [], "x", {}, {"id": None}, {"id": SHOP, "components": "no"}, {"id": SHOP, "components": [None, 3, {"type": "?"}, deep]},
               {"id": SHOP, "embeds": [None, {"fields": "x"}, {"fields": [1]}], "flags": "x", "author": 5},
               {"id": SHOP, "components": [{"type": 2, "emoji": "e", "label": 7, "disabled": None}, {"type": 99, "novel": {"a": [1]}}]},
               {"id": "77", "author": {"id": GAME}, "flags": 64, "message_reference": 4, "interaction_metadata": [], "content": 5},
               {"message_id": SHOP, "user_id": GAME, "emoji": None}, {"ids": 4}, {"ids": [None, SHOP]}]
        self.main.seen.clear()
        for event in record.EVENTS:
            for data in odd:
                self.main.get(event, data)
        handled = [event for event in record.EVENTS if event != "INTERACTION_FAILURE"]
        self.assertEqual(len(self.main.seen), len(handled) * len(odd))
        self.assertIn('part type=99 novel="{\\"a\\": [1]}"', "\n".join(self.main.lines))

    def test_a_failing_log_or_recorder_does_not_stop_the_library(self):
        self.main.seat.log = mock.Mock(side_effect=OSError("disk full"))
        self.open_shop()
        with mock.patch.object(self.recorder, "put", side_effect=RuntimeError):
            self.main.get("MESSAGE_CREATE", shop_card())
        self.assertEqual(len(self.main.seen), 3)


class SwitchTests(unittest.TestCase):
    def test_off_attaches_nothing(self):
        recorder = record.Recorder(threaded=False)
        player = Player(recorder)
        parsers, request = dict(player.client._connection.parsers), player.client.http.request
        player.seat.switch(False)
        self.assertEqual(player.client._connection.parsers, parsers)
        with mock.patch.object(recorder, "put") as put:
            player.get("MESSAGE_CREATE", typed("$shop"))
        put.assert_not_called()

        player.seat.switch(True)
        self.assertNotEqual(player.client._connection.parsers, parsers)
        self.assertIn("INTERACTION_FAILURE", player.client._connection.parsers)
        player.seat.switch(False)
        self.assertEqual(player.client._connection.parsers, parsers)
        self.assertNotIn("INTERACTION_FAILURE", player.client._connection.parsers)
        self.assertIs(player.client.http.request, request)
        self.assertIn("recording is on", player.lines[0])
        self.assertEqual(player.lines[-1], "buttons: recording is off")

    def test_the_table_is_the_one_the_gateway_reads(self):
        client = commands.Bot(command_prefix="!", self_bot=True)
        table = client._connection.parsers
        self.assertTrue({"MESSAGE_CREATE", "MESSAGE_UPDATE", "MESSAGE_DELETE", "INTERACTION_CREATE"} <= set(table))
        socket = mock.Mock(spec=[])
        socket._discord_parsers = table
        seat = record.install(client, GAME, lambda line: None, {record.SETTING: True})
        self.assertTrue(seat.on)
        self.assertIsNot(socket._discord_parsers["MESSAGE_CREATE"], None)
        self.assertIn("request", client.http.__dict__)
        seat.switch(False)
        self.assertNotIn("request", client.http.__dict__)

    def test_an_unknown_library_leaves_the_bot_alone(self):
        class Bare:
            pass
        client, lines = Bare(), []
        seat = record.install(client, GAME, lines.append, {record.SETTING: True})
        self.assertFalse(seat.on)
        self.assertIn("recording is not possible here", lines[0])

    def test_wanted(self):
        self.assertFalse(record.wanted(None))
        self.assertFalse(record.wanted({record.SETTING: "yes"}))
        self.assertTrue(record.wanted({record.SETTING: True}))

    def test_a_saved_setting_switches_it_on_and_off_in_a_running_account(self):
        bot, _rolls = _create_test_client()
        bot._connection = SimpleNamespace(parsers={})
        bot.http = SimpleNamespace(request=mock.AsyncMock(), interact=mock.AsyncMock())
        self.assertFalse(bot.button_record.on)
        for wanted in (True, False):
            bot._preset_reload.apply({**bot._preset_reload.active_preset, record.SETTING: wanted})
            self.assertEqual((bot.button_record.on, bot.record_button_presses), (wanted, wanted))

    def test_the_setting(self):
        self.assertIn(record.SETTING, bot_config.LIVE_CONFIG_ATTRIBUTES)
        errors = config.validate_preset({record.SETTING: "yes"}, require_runtime=False)
        self.assertTrue(any("Record button presses" in error for error in errors))
        self.assertFalse(any("Record button presses" in error for error in config.validate_preset({record.SETTING: True}, require_runtime=False)))

    def test_the_background_thread_writes_in_order_and_ends(self):
        recorder = record.Recorder()
        player = Player(recorder)
        with mock.patch.object(record, "IDLE_SECONDS", 0.05):
            player.seat.switch(True)
            player.get("MESSAGE_CREATE", typed("$shop"))
            player.get("MESSAGE_CREATE", shop_card())
            player.get("MESSAGE_UPDATE", shop_update(1, page=2))
            deadline = time.monotonic() + 10
            while recorder._thread is not None and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertIsNone(recorder._thread)
        order = [re.search(r"typed by hand:|card 1 new \(1/|card 1 change \(1/", line) for line in player.lines]
        self.assertEqual([match.group(0) for match in order if match], ["typed by hand:", "card 1 new (1/", "card 1 change (1/"])


class WholeWayTests(Case):
    """The buttons read back from the log lines of a full-size card."""

    def full_card(self):
        card = shop_card()
        for number, (_place, button) in enumerate(raw_buttons(card["components"])):
            # The longest id Discord allows, one with two dots, one like a mention.
            button["custom_id"] = "{:02d}|{}".format(number, "aA0_-." * 16)[:100] if number % 2 else "shop_upgrade_perk_{:02d}.abcd.{}".format(number, "x" * 60)
        card["components"][0]["components"][0]["content"] = "Rules: " + "every | word \u200b\u202e counts “ ” \\ 🌸 <@{}> ".format(MAIN) * 60
        return card

    def test_the_buttons_can_be_rebuilt_from_the_log(self):
        player = Player(self.recorder, user=ALT)
        player.seat.switch(True)
        card = self.full_card()
        player.get("MESSAGE_CREATE", typed("$shop", author=ALT))
        player.get("MESSAGE_CREATE", card)
        text = "\n".join(player.lines)
        self.assertTrue(all(line.startswith("buttons") for line in player.lines))
        self.assertNotIn("…", text)

        found = buttons_in(text)
        wanted = list(raw_buttons(card["components"]))
        self.assertEqual(len(found), 12)
        for (place, button), read in zip(wanted, found):
            self.assertEqual(read["place"], place)
            self.assertEqual(read["custom_id"], button["custom_id"])
            self.assertEqual(read["disabled"], "yes" if button.get("disabled") else "no")
            self.assertTrue(read["style"].startswith("{}(".format(button["style"])))
            self.assertEqual(read.get("label"), button.get("label"))
            emoji = button.get("emoji") or {}
            self.assertEqual((read.get("emoji"), read.get("emoji_id")), (emoji.get("name"), emoji.get("id")))
        pieces = [re.search(r"\[0\.0\] text (.*)$", line).group(1) for line in player.lines if "[0.0] text " in line]
        self.assertGreater(len(pieces), 2)
        self.assertEqual(fields_in(" ".join(pieces))["text"], card["components"][0]["components"][0]["content"])
        self.assertIn(SHOP, text)

    def test_no_token_and_no_mail_leaves(self):
        self.main.get("MESSAGE_CREATE", typed("$shop " + TOKEN))
        card = shop_card()
        card["components"][0]["components"][0]["content"] = "a" * 850 + " " + TOKEN + " mfa." + "b" * 40 + " " + MAIL
        card["components"][0]["components"][14]["components"][0]["custom_id"] = TOKEN
        card["components"][0]["token"] = TOKEN
        self.main.get("MESSAGE_CREATE", card)
        text = "\n".join(self.main.lines)
        for secret in (TOKEN, TOKEN.split(".")[2], "b" * 30, MAIL, "somebody"):
            self.assertNotIn(secret, text)
        self.assertIn(MAIL_REMOVED, text)
        line = "{{}} {{}} https://discord.com/api/webhooks/{0}/{{}} {0}".format(SHOP)
        self.assertEqual(redact_keep_ids(line.format(TOKEN, MAIL, "k" * 60)), line.format(TOKEN_REMOVED, MAIL_REMOVED, TOKEN_REMOVED))

    def test_lines_fit_the_logger(self):
        self.main.get("MESSAGE_CREATE", typed("$shop"))
        self.main.get("MESSAGE_CREATE", self.full_card())
        self.main.get("MESSAGE_UPDATE", shop_update(1, page=2))
        self.assertLess(max(map(len, self.main.lines)), 1100)


class GuessTests(unittest.TestCase):
    def test_nothing_to_go_on_lists_what_could_be_pressed(self):
        rows = [{"type": 1, "components": [{"type": 2, "style": 1, "custom_id": "a"}, {"type": 2, "style": 1, "custom_id": "b"}]}]
        before, after = parts_of({"components": rows, "content": "x"}), parts_of({"components": rows, "content": "y"})
        self.assertEqual(guess_button(before, after), "not clear; these could be pressed: 1, 2")

    @staticmethod
    def page(first, count=10, names=("wleft", "wright")):
        sections = [{"type": 9, "components": [{"type": 10, "content": "[**LVL 1**]  {} thanks to **perk {}**, see perk 1".format(chr(96 + number) * 5, number)}],
                     "accessory": {"type": 2, "style": 2, "custom_id": "x{}".format(number)}} for number in range(first, first + count)]
        arrows = [{"type": 2, "style": 2, "custom_id": "opaque{}".format(index), "emoji": {"id": "1", "name": name}} for index, name in enumerate(names)]
        return parts_of({"components": [{"type": 17, "components": sections + [{"type": 1, "components": arrows}]}]})

    def test_the_way_of_a_page_without_a_page_number(self):
        for old, new, way, name in ((self.page(1), self.page(11), "forward (perks 1-10 → 11-20)", "opaque1"),
                                    (self.page(11), self.page(1), "back (perks 11-20 → 1-10)", "opaque0"),
                                    (self.page(11), self.page(21, 1), "forward (perks 11-20 → 21)", "opaque1"),
                                    (self.page(21, 5), self.page(1), "forward (perks 21-25 → 1-10)", "opaque1"),
                                    (self.page(1), self.page(21, 5), "back (perks 1-10 → 21-25)", "opaque0")):
            guess = guess_button(old, new)
            self.assertIn("the page changed {} and this button says ".format(way), guess)
            self.assertIn('custom_id="{}" — '.format(name), guess)

    def test_a_page_switch_names_its_button_and_the_number_in_the_footer(self):
        def shown(footer):
            arrows = [{"type": 2, "style": 2, "custom_id": "c{}".format(index), "emoji": {"id": "1", "name": name}}
                      for index, name in enumerate(("wleft", "wright"))]
            return parts_of({"embeds": [{"author": {"name": footer}, "description": "1 / 2 of it", "footer": {"text": footer}}],
                             "components": [{"type": 1, "components": arrows}]})
        for old, new, says in (("1 / 3190", "2 / 3190", 'button 2 [0.1] emoji="wright" custom_id="c1" — the page changed forward (page 1/3190 → 2/3190)'),
                               ("3 / 3190", "2 / 3190", 'button 1 [0.0] emoji="wleft" custom_id="c0" — the page changed back (page 3/3190 → 2/3190)'),
                               ("1,002 / 3,190", "1,003 / 3,190", "(page 1002/3190 → 1003/3190)")):
            self.assertIn(says, guess_button(shown("Belongs to TestUser ~~ " + old), shown("Belongs to TestUser ~~ " + new)))

    def test_the_last_spheres_turn_every_button_grey(self):
        levels = {perk: 1 for perk in range(1, 11)}
        guess = guess_button(parts_of(recorded_card(levels, 13_050)), parts_of(recorded_card({**levels, 2: 2}, 5_050)))
        self.assertRegex(guess, r'^button 2 .*emoji="sp8k".* — the text beside it went LVL 1 → LVL 2$')

    def test_buttons_that_do_not_say_their_way_are_listed_with_it(self):
        lines = guess_button(self.page(1, names="ab"), self.page(11, names="ab")).split("\n")
        self.assertEqual(lines, ["one of buttons 11, 12 — the page changed forward (perks 1-10 → 11-20)",
                                 'may be: button 11 [0.10.0] emoji="a" custom_id="opaque0"',
                                 'may be: button 12 [0.10.1] emoji="b" custom_id="opaque1"'])

    def test_quote_is_json(self):
        for text in ("a\"b\\c", "line\nnext\ttab", "| \u200b \ud83d \U000e0041 ‮", "🌸"):
            self.assertEqual(json.loads(quote(text)), text)
            self.assertNotIn("\n", quote(text))
        self.assertNotIn(" | ", quote("a | | b | c"))


if __name__ == "__main__":
    unittest.main()
