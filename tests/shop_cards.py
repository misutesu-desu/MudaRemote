"""A made-up shop for the tests: raw messages of the kind Discord sends, and a bot that sells levels.

The texts follow the build of the real card (a container of sections, each a
text with its own button, a separator after the fifth). As there, the level is
bold inside its brackets, and the price is drawn into the button's picture: no
label, and nothing in the emoji's name. Every name, id and number is invented.
"""

import asyncio
import copy
from types import SimpleNamespace as NS

from mudae_core.component_cards import RawButtonPress

BOT_ID = 100000000000000001
OWN_ID = 200000000000000002
OTHER_ID = 200000000000000003
CHANNEL = NS(id=555, guild=NS(id=777))
SPHERE = {"id": "900000000000000001", "name": "spR"}
PRICED = "price"  # a label with the price in words: «16K», «MAX»

TEXTS = {
    1: "{part} of the spawn bonus of **perk 1** goes to the character itself. {old} > **{new}**",
    2: "A megasphere holds more rewards. {old} > **{new}**",
    3: "The additional kakera button spawned by **perk 3** can't be blue. Chance: {old} > **{new}**",
    4: "When you get a key thanks to **perk 4**, it can be an omega key. Chance: **{new}**",
    5: "When a kakera button gives spheres thanks to **perk 5**, it can give +1 $ot. Chance: {old} > **{new}**",
    6: "The wish spawned from **perk 6** can be claimed for free if nobody does. Claimed wishes from perk 6 have "
       "**{new}** chance for an omega key",
    7: "All chaos kakera spawned by **perk 7** can count double. Chance: {old} > **{new}**",
    8: "**Perk 8** gives more kakera. {old} > **{new}**",
    9: "You can click more sphere buttons per day. {old} > **{new}**",
    10: "The first $oh of the day thanks to **perk 10** can give +1 $ot. Chance: {old} > **{new}**",
}
FOREIGN_TEXTS = {perk: "Mejora número {} de la tienda. {{old}} > **{{new}}**".format("uno dos tres cuatro cinco seis siete "
                 "ocho nueve diez".split()[perk - 1]) for perk in TEXTS}


def section(perk, level, *, texts=TEXTS, tag="[**LVL {}**]  ", max_tag="[**MAX**]  ", zero_tag="[**LVL 0**]  ", label="",
            emoji=SPHERE, disabled=None):
    top = level >= 10
    lead = max_tag if top else zero_tag if level == 0 else tag.format(level)
    if label == PRICED:
        label = "MAX" if top else "{}K".format((level + 1) * 4)
    text = lead + texts[perk].format(part="A part", old="{}%".format(level * 7), new="{}%".format((level + 1) * 7))
    return {"type": 9, "components": [{"type": 10, "content": text}],
            "accessory": {"type": 2, "style": 2, "custom_id": "shop-{}-{}".format(perk, level), "emoji": dict(emoji),
                          "label": label,
                          "disabled": top if disabled is None else disabled}}


def card(levels, message_id=9000, *, header="# Shop", order=None, reference=None, extra=None, sections=None, **row):
    """The raw message of a shop card for ``{perk: level}``."""
    parts = [{"type": 10, "content": header}] if header else []
    for place, perk in enumerate(order or sorted(levels), 1):
        parts.append(section(perk, levels[perk], **{**row, **(sections or {}).get(perk, {})}))
        if place == 5:
            parts.append({"type": 14, "divider": True, "spacing": 1})
    data = {"id": str(message_id), "channel_id": str(CHANNEL.id), "author": {"id": str(BOT_ID)}, "flags": 1 << 15,
            "application_id": str(BOT_ID), "content": "", "embeds": [], "mentions": [],
            "components": [{"type": 17, "accent_color": 5763719, "components": parts}]}
    if reference:
        data["message_reference"] = {"message_id": str(reference)}
    data.update(extra or {})
    return data


# The words of the real card, as recorded (ids and numbers are invented).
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
    return {"id": str(message_id), "channel_id": str(CHANNEL.id), "author": {"id": str(BOT_ID)}, "flags": 1 << 15,
            "content": "", "embeds": [], "mentions": [],
            "components": [{"type": 17, "accent_color": 8032344, "components": parts}]}


def embed_card(levels, message_id=9000):
    """The same shop as an ordinary embed with rows of buttons."""
    rows = [section(perk, level, label=PRICED) for perk, level in sorted(levels.items())]
    buttons = [row["accessory"] for row in rows]
    return {"id": str(message_id), "channel_id": str(CHANNEL.id), "author": {"id": str(BOT_ID)}, "flags": 0, "content": "",
            "embeds": [{"title": "Shop", "description": "\n\n".join(row["components"][0]["content"] for row in rows)}],
            "components": [{"type": 1, "components": buttons[at:at + 5]} for at in range(0, len(buttons), 5)]}


def text_message(text, message_id, *, ephemeral=False, reference=None, buttons=()):
    data = {"id": str(message_id), "channel_id": str(CHANNEL.id), "author": {"id": str(BOT_ID)},
            "flags": 64 if ephemeral else 0, "content": text, "embeds": [], "components": [], "mentions": []}
    if buttons:
        data["components"] = [{"type": 1, "components": [{"type": 2, "style": 3, "custom_id": label.lower(), "label": label}
                                                         for label in buttons]}]
    if reference:
        data["message_reference"] = {"message_id": str(reference)}
    return data


class FakeShop:
    """Sells levels as the game bot might. ``answers``: how each press is answered (the last one repeats)."""

    def __init__(self, levels, stock, answers=("edit",), *, reference=True, twice=False):
        self.levels = dict(levels)
        self.stock = stock
        self.answers = list(answers)
        self.reference = reference
        self.twice = twice
        self.upgrader = None
        self.totals = None
        self.sent = []
        self.presses = []
        self.stale = []  # presses of a button that the card did not have any more
        self.bought = []
        self.next_id = 1000
        self.card_id = None
        self.pending = None
        self.before_press = None
        self.card_changes = {}

    # -- what the account does ------------------------------------------------
    async def send(self, _channel, text):
        self.sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        if text.endswith("shop"):
            self.on_shop(my_id)
        elif text in ("Y", "n") and self.pending is not None:
            perk, how, self.pending = *self.pending, None
            if text == "Y":
                self.buy(perk)
                if how == "tick":
                    self.soon(self.upgrader.on_ack, my_id)
                else:
                    self.edit()
        return NS(id=my_id)

    def on_shop(self, command_id):
        self.next_id += 1
        self.card_id = self.next_id
        self.message(self.card(command_id))

    async def press(self, _channel, data, custom_id):
        if self.before_press:
            self.before_press()
        _word, perk, level = custom_id.split("-")
        perk = int(perk)
        self.presses.append((int(data["id"]), custom_id))
        if int(level) != self.levels[perk]:
            self.stale.append(custom_id)
        how = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if how == "paused":
            return False
        if how == "too few" or self.stock < self.price(perk):
            self.text("You don't have enough spheres for this.", ephemeral=True)
        elif how.startswith("question"):
            self.pending = (perk, "tick" if how == "question, tick" else "edit")
            asked = 99000 if how == "question about more" else self.price(perk)
            self.text("Do you really want to spend **{:,}** <:spR:900000000000000001> on perk {} (level {})? (y/n/yes/no)".format(
                asked, perk, self.levels[perk] + 1), ephemeral=how == "question about more")
        elif how == "lost":
            pass
        elif how == "strange words":
            self.buy(perk)
            self.text("Hocus pocus, the shop smiles.", ephemeral=True)
        elif how == "refused":
            self.soon(self.upgrader.on_refused, self.card_id)
        elif how.startswith("says: "):
            self.text(how[6:], ephemeral=True)
        elif how == "asks with buttons":
            self.text("Perk {} to **level {}**".format(perk, self.levels[perk] + 1), ephemeral=True, buttons=("Confirm", "Cancel"))
        else:
            self.buy(perk)
            if how == "edit":
                self.edit()
            elif how.startswith("private"):
                self.text("Perk {} is now **level {}**!".format(perk, self.levels[perk]), ephemeral=True)
                if how == "private, edit":
                    asyncio.get_running_loop().call_later(0.01, self.edit)
            elif how == "tick":
                self.soon(self.upgrader.on_ack, self.card_id)
            elif how == "lost, bought":
                raise RuntimeError("Did not receive a response from Discord")
        return True

    # -- what the shop does -----------------------------------------------------
    def price(self, perk):
        return (self.levels[perk] + 1) * 4000

    def buy(self, perk):
        price = self.price(perk)
        assert self.levels[perk] < 10 and price <= self.stock, "the shop sold something impossible"
        self.stock -= price
        self.levels[perk] += 1
        self.bought.append((perk, self.levels[perk]))

    def card(self, reference=None):
        return card(self.levels, self.card_id, reference=reference if self.reference else None, **self.card_changes)

    def soon(self, call, *args):
        for _ in range(2 if self.twice else 1):
            asyncio.get_running_loop().call_soon(call, *args)

    def message(self, data):
        message = NS(id=int(data["id"]), channel=CHANNEL, raw=data, author=NS(id=BOT_ID), content=data["content"])
        for _ in range(2 if self.twice else 1):
            asyncio.get_running_loop().create_task(self.upgrader.on_message(message))

    def edit(self, **changes):
        # As the gateway sends it: the parts that did not change may be missing.
        data = {name: copy.deepcopy(value) for name, value in self.card().items() if name in ("id", "channel_id", "components")}
        self.soon(self.upgrader.on_edit, self.card_id, {**data, **changes}, self.totals)

    def text(self, text, **more):
        self.next_id += 1
        self.message(text_message(text, self.next_id, **more))


__all__ = ["BOT_ID", "CHANNEL", "FOREIGN_TEXTS", "FakeShop", "OTHER_ID", "OWN_ID", "PRICED", "RawButtonPress", "card",
           "embed_card", "section", "text_message"]


class RecordedShop(FakeShop):
    """The shop as recorded: a press edits the card, the stock at the top included, and says nothing else."""

    def __init__(self, levels, stock, **more):
        super().__init__(levels, stock, **more)
        self.next_id = COMMAND_ID
        self.command = None

    def on_shop(self, command_id):
        self.command = command_id
        super().on_shop(command_id)

    async def press(self, channel, data, custom_id):
        command, _guild, place = custom_id.split("p")
        assert int(command) == self.command, "a button of somebody else's card"
        perk = int(place) + 1
        assert self.levels[perk] < 10 and self.stock >= self.price(perk), "a grey button"
        return await super().press(channel, data, "shop-{}-{}".format(perk, self.levels[perk]))

    def card(self, reference=None):
        return recorded_card(self.levels, self.stock, self.card_id, self.command)
