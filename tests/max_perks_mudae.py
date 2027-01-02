"""A made-up Mudae for max perks: characters with real perks and prices, ``$mmz=``, ``$mmz-`` and ``$oiall``."""

import asyncio
from types import SimpleNamespace as NS

from mudae_core.max_perks import LEVEL_PRICES, MAX_PAID, ONE_LEVEL_PRICE
from tests.test_harem_list import list_message

CHANNEL = NS(id=555)
SPHERE = "<:spR:1>"
FULL = [len(LEVEL_PRICES)] * 5 + [1] * 5


def price_of(perk, level):
    """The price of the level after ``level`` (None: there is none)."""
    prices = LEVEL_PRICES if perk < 5 else (ONE_LEVEL_PRICE,)
    return prices[level] if level < len(prices) else None


def paid_for(levels):
    return sum(price_of(perk, step) for perk, level in enumerate(levels) for step in range(level))


def levels_for(paid):
    """Some levels that cost exactly ``paid``."""
    def fill(perk, left):
        if perk == 10:
            return None if left else []
        for level in range(FULL[perk], -1, -1):
            cost = sum(price_of(perk, step) for step in range(level))
            rest = fill(perk + 1, left - cost) if cost <= left else None
            if rest is not None:
                return [level, *rest]
        return None
    return fill(0, paid)


class MaxPerksMudae:
    """``buys``: number, skip, cheapest, whole. ``turns``: one after the other or round. ``says``: auto, names, count.

    ``script``: what comes instead of the question ("ask") or after the yes ("yes"), one entry per use.
    """

    def __init__(self, harem, stock, *, buys="number", turns="one", says="auto", unknown=(), script=None,
                 per_page=15, owner="TestUser", numbers=True, strict=False):
        self.harem = {name: levels_for(value) if isinstance(value, int) else list(value) for name, value in harem.items()}
        self.stock = stock
        self.buys, self.turns, self.says = buys, turns, says
        self.unknown = set(unknown)
        self.script = script or {}
        self.per_page, self.owner, self.numbers = per_page, owner, numbers
        self.strict = strict  # the lists as the real ones: $mmz%-z= without the finished ones, a first line, «(No results)»
        self.upgrader = None
        self.sent, self.spent, self.answers = [], [], []
        self.clicks = 0
        self.next_id = 1000
        self.pages, self.page, self.list_id = [], 1, None
        self.open = None
        self.command_id = None

    # -- the lists -------------------------------------------------------------
    def paid(self, name):
        return paid_for(self.harem[name])

    def _open_list(self, kind):
        names = sorted(self.harem, key=self.paid, reverse=True)
        if kind == "$mmz%-z=" and self.strict:
            names = [name for name in names if self.paid(name) < 30_000]
        if kind == "$mmz-":
            names = [name for name in names if not self.paid(name)]
        if kind == "$mmz-10":
            names = [name for name in self.harem if not self.harem[name][9]]  # in no order of spheres
        if kind == "$mmz%-z":
            names = [name for name in self.harem if 0 < self.paid(name) < 30_000]
        lines = ["**#{}** - {} **{:,}** ka **{:,}** sp".format(number, name, 5_000 - number, self.paid(name))
                 for number, name in enumerate(names, 1)] if kind == "$mmrz" else [name if kind == "$mmz-" and not self.numbers else "{} **{:,}** sp".format(name, self.paid(name))
                 for name in names]
        self.pages = [lines[start:start + self.per_page] for start in range(0, len(lines), self.per_page)] or [[]]
        if self.strict:
            total = "Total invested: **{:,}** <:sp:1>".format(sum(map(self.paid, self.harem)))
            self.pages[0] = ["\u200b", total, "", *self.pages[0]] if lines else ["\u200b", "(No results)"]
        self.page = 1

    def _list(self):
        return list_message(self.list_id, owner=self.owner, page=self.page, pages=len(self.pages),
                            description="\n".join(self.pages[self.page - 1]), buttons=("wleft", "wright"))

    async def click(self, button):
        self.clicks += 1
        self.page = (self.page - 1 + (1 if button.emoji.name == "wright" else -1)) % len(self.pages) + 1
        asyncio.get_running_loop().call_soon(self.upgrader.on_edit, self._list())
        return True

    # -- what it buys ------------------------------------------------------------
    def _next(self, levels, stock):
        """The levels bought next: [(perk, price)], empty when nothing is bought any more."""
        steps = [(perk, price_of(perk, level)) for perk, level in enumerate(levels) if price_of(perk, level)]
        if self.buys == "whole":
            for perk, _price in steps:
                rest = []
                while price_of(perk, levels[perk] + len(rest)):
                    rest.append((perk, price_of(perk, levels[perk] + len(rest))))
                if sum(price for _perk, price in rest) <= stock:
                    return rest
            return []
        if self.buys == "cheapest":
            steps.sort(key=lambda step: step[1])
        elif self.buys == "skip":
            steps = [step for step in steps if step[1] <= stock]
        return [step for step in steps[:1] if step[1] <= stock]

    def plan(self, names):
        """[(name, perk, price)] the stock covers."""
        levels = {name: list(self.harem[name]) for name in names}
        stock, bought, waiting = self.stock, [], list(names)
        while waiting:
            name = waiting[0]
            steps = self._next(levels[name], stock)
            for perk, price in steps:
                levels[name][perk] += 1
                stock -= price
                bought.append((name, perk, price))
            if not steps:
                waiting.pop(0)
            elif self.turns == "round":
                waiting.append(waiting.pop(0))
        return bought

    def question(self, bought, missing=()):
        names = list(dict.fromkeys(name for name, _perk, _price in bought))
        whom = "**{}** characters".format(len(names))
        if self.says == "names" or self.says == "auto" and len(names) == 1:
            whom = ", ".join("**{}**".format(name) for name in names)
        perks = {}
        for _name, perk, _price in bought:
            perks[perk + 1] = perks.get(perk + 1, 0) + 1
        text = "Do you really want to spend **{:,}** {} for {}?\n(y/n/yes/no)\nPerks upgraded:\n\n{}".format(
            sum(price for _name, _perk, price in bought), SPHERE, whom,
            "\n".join("[**{}**] (x{})  Something gets better".format(perk, times) for perk, times in sorted(perks.items())))
        return text + ("\nCharacters not found: " + ", ".join(name.lower() for name in missing) if missing else "")

    # -- the conversation ----------------------------------------------------------
    def emit(self, text, reference=None):
        self.next_id += 1
        message = NS(id=self.next_id, channel=CHANNEL, embeds=[], components=[], content=text,
                     reference=NS(message_id=reference) if reference else None)
        asyncio.get_running_loop().call_soon(self.upgrader.on_message, message, text)

    def _scripted(self, key):
        steps = self.script.get(key) or []
        return steps.pop(0) if steps else "as usual"

    async def send(self, channel, text):
        self.sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        soon = asyncio.get_running_loop().call_soon
        if text.startswith("$mm"):
            self.next_id += 1
            self.list_id = self.next_id
            self._open_list(text)
            soon(self.upgrader.on_message, self._list(), "")
        elif text.startswith("$oiall "):
            self.command_id, self.open = my_id, None
            names = [part.strip() for part in text[len("$oiall "):].split(" $ ")]
            missing = [name for name in names if name in self.unknown]
            bought = self.plan([name for name in names if name not in missing])
            step = self._scripted("ask")
            if step == "refuse":
                soon(self.upgrader.on_refused, my_id)
            elif step == "tick":
                soon(self.upgrader.on_ack, my_id)
            elif step != "as usual":
                for line in [step] if isinstance(step, str) else step or ():
                    self.emit(line if line != "the question" else self.question(bought))
                self.open = bought
            elif bought:
                self.open = bought
                self.emit(self.question(bought, missing))
            elif missing:
                self.emit("Characters not found: " + ", ".join(name.lower() for name in missing))
            else:
                self.emit("You don't have enough spheres.")
        elif text in ("yes", "n"):
            self.answers.append(text)
            bought, self.open = self.open, None
            if text == "n" or not bought:
                return NS(id=my_id)
            step = self._scripted("yes")
            if step == "refuse":
                soon(self.upgrader.on_refused, my_id)
            elif step == "not bought":
                pass
            elif step.startswith("says "):
                self.emit(step[5:])
            else:
                self.stock -= sum(price for _name, _perk, price in bought)
                self.spent.append(sum(price for _name, _perk, price in bought))
                for name, perk, _price in bought:
                    self.harem[name][perk] += 1
                if step == "bought in words":
                    self.emit("✅ Perks upgraded!")
                elif step == "tick on the command":
                    soon(self.upgrader.on_ack, self.command_id)
                elif step == "tick after a stranger's line":
                    self.emit("You don't have enough kakera!")
                    soon(self.upgrader.on_ack, my_id)
                elif step != "bought in silence":
                    soon(self.upgrader.on_ack, my_id)
        return NS(id=my_id)

    @property
    def commands(self):
        return [text for text in self.sent if text.startswith("$oiall")]


def finished(mudae):
    return [name for name in mudae.harem if mudae.paid(name) == MAX_PAID]
