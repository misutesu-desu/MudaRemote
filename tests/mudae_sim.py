"""A small Mudae and a small Discord in virtual time, driving the real bot.

``run_bot`` is started for each account with a fake client whose channel leads to
``Server``: rolls, limits, resets, ``$us``, ``$rolls``, claims, kakera power, lost
pictures and ticks, silence, maintenance, reconnects, admin commands and a second
person's ``$tu``. An hour passes in seconds. All names are made up.

``MUDAE_SIM_ROOT`` runs another checkout of the app in the same simulator, which
is how a released version is compared:

    MUDAE_SIM_ROOT=/path/to/checkout python tests/mudae_sim.py night
"""

import asyncio
import collections
import contextlib
import datetime as _datetime
import math
import os
import random
import re
import selectors
import sys
import tempfile
import time as _time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(os.environ.get("MUDAE_SIM_ROOT") or Path(__file__).resolve().parents[1])
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import discord  # noqa: E402
import mudae_bot  # noqa: E402
from mudae_core.account_state import AccountStateStore  # noqa: E402

UTC = _datetime.timezone.utc
_real_datetime = _datetime.datetime
START = _real_datetime(2030, 3, 4, 20, 0, tzinfo=UTC).timestamp()
MUDAE_ID = mudae_bot.TARGET_BOT_ID
HOUR = 3600.0
_monotonic_base = 10_000.0


class Clock:
    """True time (``now``) and the phone's idea of it (``now + skew``)."""

    def __init__(self, start=START):
        global _monotonic_base
        self.now = start
        self.start = start
        self.skew = 0.0
        self.base = _monotonic_base
        _monotonic_base += 5_000_000.0

    def monotonic(self):
        return self.base + self.now - self.start

    def wall(self):
        return self.now + self.skew

    def patches(self):
        clock = self

        class VirtualDatetime(_real_datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(clock.wall(), tz)

            @classmethod
            def utcnow(cls):
                return cls.fromtimestamp(clock.wall(), UTC).replace(tzinfo=None)

        self.datetime = VirtualDatetime
        patches = [
            mock.patch.object(_time, "monotonic", self.monotonic),
            mock.patch.object(_time, "time", self.wall),
            mock.patch.object(_datetime, "datetime", VirtualDatetime),
        ]
        return patches


async def _nothing(*_args, **_kwargs):
    return None


class _Selector(selectors.DefaultSelector):
    clock = None

    def select(self, timeout=None):
        ready = super().select(0)
        if not ready:
            if timeout is None:
                raise RuntimeError("the simulation has nothing left to wait for")
            # At least a millisecond: a smaller step is lost in the rounding of a date.
            self.clock.now += max(0.001, timeout)
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self, clock):
        selector = _Selector()
        selector.clock = clock
        self._virtual_clock = clock
        super().__init__(selector)
        self._clock_resolution = 1e-4

    def time(self):
        return self._virtual_clock.monotonic()


class Player:
    """One account's private state on a server, as Mudae holds it."""

    def __init__(self, user_id, name, *, us_stock=0, rolls_items=0, power=100.0, dk=0, rt_ready=True, no_rt=False,
                 p_ready_at=1e18):
        self.id = user_id
        self.name = name
        self.cycle = None
        self.left = 0
        self.bonus = 0
        self.us_stock = us_stock
        self.rolls_items = rolls_items
        self.claimed_until = 0.0
        self.power = power
        self.power_at = 0.0
        self.dk = dk
        self.dk_ready_at = 0.0
        self.rt_ready_at = 0.0 if rt_ready else 1e18
        self.no_rt = no_rt
        self.p_ready_at = p_ready_at
        self.daily_ready_at = 1e18
        self.stats = collections.Counter()
        self.lost_rolls = 0
        self.lost_bonus = 0             # rolls of $us and the like that nobody rolled
        self.tu_times = []
        self.tu_windows = []            # the hour each of them fell in
        self.tu_answered = []           # whether Mudae answered it
        self.by_hand = 0
        self.rolled_this_hour = 0
        self.window_start = 0.0
        self.claims = []


class Server:
    """The rules and faults of one Discord server's Mudae."""

    def __init__(self, clock, guild_id=1, channel_id=123, *, minute=9, rolls=10, claim_interval=180, claim_hour=2, seed=1):
        self.clock = clock
        self.id = guild_id
        self.channel_id = channel_id
        self.minute = minute
        self.rolls = rolls
        self.claim_interval = claim_interval
        self.claim_hour = claim_hour
        self.players = {}
        self.clients = []
        self.random = random.Random(seed)
        self.latency = (0.5, 1.4)
        self.down = []                  # (from, to): Mudae answers nothing at all
        self.mute_tu = []               # (from, to): only $tu goes unanswered
        self.slow_tu = []               # (from, to, seconds)
        self.maintenance = []           # (from, to): «under maintenance»
        self.slash_fails = []           # (from, to, status): from 500 on it arrived all the same
        self.lose_picture = 0.0         # Mudae took the roll, its picture never came
        self.lose_roll = 0.0            # Mudae never saw the command
        self.lose_tick = 0.0
        self.tu_without = set()         # categories hidden by $tuarrange
        self.claimable_every = 0        # every n-th roll is worth claiming
        self.kakera_every = 0
        self.kakera_cost = 36
        self.round = math.ceil
        self.skew = 0.0                 # Discord's clock minus the phone's
        self.messages = []
        self.by_id = {}
        self.sent = []                  # (time, name, text)
        self.next_id = 1000
        self.rolled = 0
        self.guild = SimpleNamespace(id=guild_id, name=f"Server {guild_id}", me=SimpleNamespace(id=0))
        self.guild.get_member = lambda uid: (
            SimpleNamespace(id=uid, display_name=self.players[uid].name) if uid in self.players else None)
        self.guild.members = []

    # -- the clock ------------------------------------------------------
    def next_roll_reset(self, now=None):
        now = (self.clock.now if now is None else now) + self.skew
        base = math.floor(now / HOUR) * HOUR + self.minute * 60
        while base <= now:
            base += HOUR
        return base - self.skew

    def next_claim_reset(self, now=None):
        now = (self.clock.now if now is None else now) + self.skew
        step = self.claim_interval * 60.0
        base = START - 20 * HOUR + self.claim_hour * HOUR + self.minute * 60
        return base + (math.floor((now - base) / step) + 1) * step - self.skew

    def change(self, command=None, *, minute=None, claim_hour=None, claim_interval=None, rolls=None):
        """An admin changes the timers; with ``command`` in a channel the accounts see."""
        for player in self.players.values():
            self.settle(player)
        for name, value in (("minute", minute), ("claim_hour", claim_hour), ("claim_interval", claim_interval),
                            ("rolls", rolls)):
            if value is not None:
                setattr(self, name, value)
        for player in self.players.values():
            fresh = self.next_roll_reset() - HOUR > player.window_start + 1
            player.cycle = self.clock.now if fresh else self.next_roll_reset()
            if player.claims:
                player.claimed_until = self.next_claim_reset(player.claims[-1][0])
        if command is not None:
            entry = self.post(999, "Boss", command)
            self.later(0.8, lambda: [bot.reaction(self.tick_of(entry.id)) for bot in self.clients if bot.online])

    def minutes(self, until):
        return max(0, self.round((until - self.clock.now) / 60.0 - 1e-9))

    @staticmethod
    def text_time(minutes):
        return f"**{minutes // 60}h {minutes % 60:02d}**" if minutes >= 60 and minutes % 60 is not None and minutes > 60 else f"**{minutes}**"

    def settle(self, player):
        reset = self.next_roll_reset()
        if player.cycle is None or self.clock.now >= player.cycle:
            if player.cycle is not None:
                asleep = int((self.clock.now - player.cycle) // HOUR)
                player.lost_rolls += player.left + self.rolls * asleep
                player.lost_bonus += player.bonus
                player.stats["empty hours"] += asleep + (player.rolled_this_hour == 0)
            player.rolled_this_hour = 0
            player.left, player.bonus = self.rolls, 0
            player.window_start = reset - HOUR
            player.stats["hours"] += 1
            player.cycle = reset
        else:
            player.cycle = reset
        if player.dk_ready_at and player.dk == 0 and self.clock.now >= player.dk_ready_at:
            player.dk = 1

    def power(self, player):
        return min(100.0, player.power + max(0.0, self.clock.now - player.power_at) / 180.0)

    def set_power(self, player, value):
        player.power, player.power_at = value, self.clock.now

    def in_window(self, windows):
        return next((window for window in windows if window[0] <= self.clock.now < window[1]), None)

    # -- messages -------------------------------------------------------
    def new_id(self):
        # Like Discord's: later messages have larger numbers, and the time can be read from them.
        self.next_id = max(self.next_id + 1, (int((self.clock.now + self.skew) * 1000) - 1420070400000) << 22)
        return self.next_id

    def stamp(self):
        return self.clock.datetime.fromtimestamp(self.clock.now + self.skew, UTC)

    def post(self, author_id, author_name, content="", *, embeds=(), build=None, only_id=None, slash=None):
        """Put a message in the channel and hand it to every connected account.

        ``slash``: ``(player, command)`` whose slash command it answers.
        """
        message_id = only_id or self.new_id()
        base = dict(id=message_id, content=content, created_at=self.stamp(), edited_at=None, reference=None,
                    interaction=None, interaction_metadata=None, attachments=[], mentions=[], flags=None,
                    webhook_id=None, type=None, stickers=[], reactions=[], application_id=None, nonce=None, jump_url="")
        if slash is not None:
            base["interaction_metadata"] = base["interaction"] = SimpleNamespace(
                id=1, name=slash[1], user=SimpleNamespace(id=slash[0].id, name=slash[0].name, display_name=slash[0].name))
        author = SimpleNamespace(id=author_id, name=author_name, display_name=author_name, bot=author_id == MUDAE_ID)
        entry = SimpleNamespace(id=message_id, at=self.clock.now, author=author, copies={}, base=base, build=build,
                                embeds=list(embeds))
        self.messages.append(entry)
        self.by_id[message_id] = entry
        del self.messages[:-400]
        for bot in list(self.clients):
            if bot.online:
                bot.deliver(self.copy(entry, bot))
        return entry

    def copy(self, entry, bot):
        if bot in entry.copies:
            return entry.copies[bot]
        message = SimpleNamespace(**entry.base, author=entry.author, channel=bot.channel, guild=self.guild,
                                  embeds=list(entry.embeds), components=[])
        if entry.build is not None:
            message.components = entry.build(bot, message)
        message.add_reaction = _nothing
        entry.copies[bot] = message
        return message

    def later(self, seconds, function, *args):
        self.clock_loop.call_later(seconds, function, *args)

    def reply(self, content, delay=None, slash=None):
        self.later(self.random.uniform(*self.latency) if delay is None else delay,
                   lambda: self.post(MUDAE_ID, "Mudae", content, slash=slash))

    def tick(self, player, message_id, ok=True):
        if ok and self.random.random() < self.lose_tick:
            player.stats["lost ticks"] += 1
            return
        payload = self.tick_of(message_id, ok)
        for bot in self.clients:
            if bot.online:
                self.later(self.random.uniform(*self.latency), bot.reaction, payload)

    def tick_of(self, message_id, ok=True):
        return SimpleNamespace(message_id=message_id, user_id=MUDAE_ID, member=None, channel_id=self.channel_id,
                               emoji=SimpleNamespace(name="✅" if ok else "🛑", id=None), guild_id=self.id)

    # -- commands -------------------------------------------------------
    def command(self, player, text, message_id, by_hand=False):
        """``message_id`` is None for a slash command: nothing of it is seen but the answer."""
        self.sent.append((self.clock.now, player.name, text))
        word, _, rest = text.strip().lower().partition(" ")
        if by_hand:
            player.by_hand += 1
        elif word == "$tu":
            player.tu_times.append(self.clock.now)
            player.tu_windows.append(self.next_roll_reset() - HOUR)
            player.tu_answered.append(not any(map(self.in_window, (self.down, self.maintenance, self.mute_tu))))
        if self.in_window(self.down):
            player.stats["unheard"] += 1
            return
        if self.in_window(self.maintenance):
            if self.random.random() < 0.34:
                self.reply("Mudae is under maintenance! For 10 minutes")
            return
        self.settle(player)
        handler = getattr(self, "on_" + word.lstrip("$"), None)
        if handler is not None:
            handler(player, rest, message_id)

    def on_tu(self, player, _rest, message_id):
        if self.in_window(self.mute_tu):
            player.stats["tu unanswered"] += 1
            return
        slow = self.in_window(self.slow_tu)
        if slow:
            # Mudae writes what is true when it answers.
            self.later(slow[2], lambda: (self.settle(player), self.post(MUDAE_ID, "Mudae", self.status_text(player))))
            return
        self.reply(self.status_text(player), slash=(player, "tu") if message_id is None else None)

    def status_text(self, player):
        now = self.clock.now
        lines = [f"**{player.name}**"]
        claim = self.minutes(self.next_claim_reset())
        if "claim" not in self.tu_without:
            if now >= player.claimed_until:
                lines[0] += ", you __can__ claim right now!"
                lines.append(f"The next claim reset is in {self.text_time(claim)} min.".replace("The next claim", "Next claim"))
            else:
                lines[0] += f", you can't claim for another {self.text_time(claim)} min."
        bonus = f" (+**{player.bonus}** $us)" if player.bonus else ""
        lines.append(f"You have **{player.left}** rolls{bonus} left. "
                     f"Next rolls reset in {self.text_time(self.minutes(player.cycle))} min.")
        if "rt" not in self.tu_without and not player.no_rt:
            left = self.minutes(player.rt_ready_at) if player.rt_ready_at < 1e17 else 600
            lines.append("$rt is available!" if now >= player.rt_ready_at else f"The cooldown of $rt is not over. Time left: {self.text_time(left)} min. ($rtu)")
        power = int(self.power(player))
        if "power" not in self.tu_without:
            lines.append("You __can__ react to kakera right now!" if power >= self.kakera_cost else
                         f"You can't react to kakera for {self.text_time(int((self.kakera_cost - power) * 3))} min.")
            lines.append(f"Power: **{power}%**")
            lines.append(f"Each kakera button consumes {self.kakera_cost}% of its reaction power.")
        lines.append("Stock: **1,234**<:kakera:469835869059153940>")
        if player.dk:
            lines.append(f"**{player.dk}** $dk available")
        else:
            left = self.minutes(player.dk_ready_at) if player.dk_ready_at else 900
            lines.append(f"Next $dk in {self.text_time(left)} min.")
        lines.append("$daily is available!" if now >= player.daily_ready_at else "Next $daily reset in **10h 00** min.")
        if "p" not in self.tu_without:
            lines.append("$p is available!" if now >= player.p_ready_at else
                         f"Next $p in {self.text_time(self.minutes(player.p_ready_at) if player.p_ready_at < 1e17 else 90)} min.")
        return "\n".join(lines)

    def on_wa(self, player, _rest, message_id):
        slash = (player, "wa") if message_id is None else None
        if self.random.random() < self.lose_roll:
            player.stats["rolls unseen"] += 1
            return
        if player.left + player.bonus <= 0:
            player.stats["limit"] += 1
            self.reply(f"**{player.name}**, the roulette is limited to {self.rolls} uses per hour. "
                       f"**{self.minutes(player.cycle)}** min left.\nUpvote Mudae to reset the timer: **$vote**", slash=slash)
            return
        if player.left > 0:
            player.left -= 1
        else:
            player.bonus -= 1
        player.stats["rolls"] += 1
        player.rolled_this_hour += 1
        self.rolled += 1
        number = self.rolled
        if self.random.random() < self.lose_picture:
            player.stats["pictures lost"] += 1
            return
        value = 900 if self.claimable_every and number % self.claimable_every == 0 else 40
        kakera = bool(self.kakera_every and number % self.kakera_every == 0)
        name = f"Card {number}"
        embed = SimpleNamespace(
            author=SimpleNamespace(name=name, icon_url=None), image=SimpleNamespace(url=f"https://example.invalid/{number}.png"),
            thumbnail=None, footer=None, color=SimpleNamespace(value=16751916), colour=SimpleNamespace(value=16751916),
            description=f"A made-up series\n**{value}**<:kakera:469835869059153940>", title=None, fields=[], url=None)
        entry_box = {}

        def build(bot, message):
            buttons = []
            for emoji, action in ((("kakeraY", self.kakera_clicked),) if kakera else (("💖", self.claim_clicked),)):
                async def click(action=action, emoji=emoji):
                    self.later(self.random.uniform(*self.latency), action, bot.player, entry_box["entry"], name, emoji)
                    return SimpleNamespace(id=1, successful=True)
                buttons.append(SimpleNamespace(emoji=SimpleNamespace(name=emoji, id=None), disabled=False, label=None,
                                               custom_id=f"{number}p{number}", style=None, click=click, url=None))
            return [SimpleNamespace(children=buttons)]

        def show():
            entry_box["entry"] = self.post(MUDAE_ID, "Mudae", embeds=[embed], build=build, slash=slash)

        self.later(self.random.uniform(*self.latency), show)

    def claim_clicked(self, player, entry, name, _emoji):
        if self.in_window(self.down):
            return
        owner = getattr(entry, "owner", None)
        if owner is not None:
            return
        if self.clock.now < player.claimed_until:
            player.stats["claims refused"] += 1
            self.reply(f"**{player.name}**, you can't claim for another "
                       f"{self.text_time(self.minutes(self.next_claim_reset()))} min.", 0.3)
            return
        entry.owner = player.name
        player.claimed_until = self.next_claim_reset()
        player.claims.append((self.clock.now, name))
        player.stats["claims"] += 1
        self.reply(f"💖 **{player.name}** and **{name}** are now married! 💖", 0.3)

    def kakera_clicked(self, player, entry, _name, emoji):
        taken = getattr(entry, "taken", None)
        if taken is not None or self.in_window(self.down):
            return
        power = self.power(player)
        if power < self.kakera_cost:
            player.stats["power overspent"] += 1
            self.reply(f"**{player.name}**, you can't react to a kakera before "
                       f"{self.text_time(int((self.kakera_cost - power) * 3))} min.", 0.3)
            return
        entry.taken = player.name
        self.set_power(player, power - self.kakera_cost)
        player.stats["kakera"] += 1
        self.reply(f"<:{emoji}:605112931168026629>**{player.name} +421** ($k)", 0.3)

    def on_us(self, player, rest, message_id):
        amount = int(rest or 0)
        if amount <= 0 or player.us_stock < amount:
            player.stats["us refused"] += 1
            self.reply(f"**{player.name}**, you don't have enough stacked rolls.")
            return
        player.us_stock -= amount
        player.bonus += amount
        player.stats["us taken"] += amount
        self.tick(player, message_id)

    def on_rolls(self, player, _rest, message_id):
        if player.rolls_items <= 0:
            player.stats["item refused"] += 1
            self.reply(f"**{player.name}**, you don't have any $rolls. Use $daily.")
            return
        player.rolls_items -= 1
        player.left = self.rolls
        player.stats["item taken"] += 1
        self.tick(player, message_id)

    def on_rt(self, player, _rest, message_id):
        if self.clock.now >= player.rt_ready_at and self.clock.now < player.claimed_until:
            player.claimed_until = 0.0
            player.rt_ready_at = self.clock.now + 20 * HOUR
            player.stats["rt"] += 1
            self.tick(player, message_id)
        elif self.clock.now < player.rt_ready_at:
            self.reply(f"**{player.name}**, the cooldown of $rt is not over. "
                       f"Time left: {self.text_time(self.minutes(player.rt_ready_at))} min. ($rtu)")

    def on_dk(self, player, _rest, message_id):
        if player.dk <= 0:
            self.tick(player, message_id, ok=False)
            return
        player.dk -= 1
        player.dk_ready_at = self.clock.now + 20 * HOUR
        player.stats["dk"] += 1
        player.stats["dk at"] = int(self.clock.now)
        self.set_power(player, 100.0)
        self.tick(player, message_id)

    def on_daily(self, player, _rest, message_id):
        player.daily_ready_at = self.clock.now + 20 * HOUR
        player.stats["daily"] += 1
        self.tick(player, message_id)

    def on_p(self, player, _rest, message_id):
        if self.clock.now >= player.p_ready_at:
            player.stats["p"] += 1
            player.p_ready_at = self.clock.now + 2 * HOUR
        else:
            player.stats["p refused"] += 1

    # -- an admin's hand --------------------------------------------------
    def admin(self, text, change):
        """An admin types a command in the channel; Mudae ticks it and the rules change."""
        entry = self.post(9_000_001, "Admin", text)
        change(self)
        for player in self.players.values():
            if player.cycle is not None and player.cycle > self.clock.now:
                player.cycle = self.next_roll_reset()
        payload = SimpleNamespace(message_id=entry.id, user_id=MUDAE_ID, member=None, channel_id=self.channel_id,
                                  emoji=SimpleNamespace(name="✅", id=None), guild_id=self.id)
        for bot in self.clients:
            if bot.online:
                self.later(0.7, bot.reaction, payload)

    def move_rolls(self, minute):
        """The reset minute changes without anybody saying so where the bot can see it."""
        self.minute = minute
        for player in self.players.values():
            if player.cycle is not None and player.cycle > self.clock.now:
                player.cycle = self.next_roll_reset()


class Channel(discord.TextChannel):
    """The channel as one account sees it."""

    def __init__(self, bot, server):  # noqa: super().__init__ needs a live connection
        self._bot, self._server = bot, server
        self.id = server.channel_id
        self.name = "rolls"
        self.guild = server.guild

    def __repr__(self):
        return f"<Channel {self.id}>"

    def permissions_for(self, _member):
        return SimpleNamespace(send_messages=True, read_message_history=True, read_messages=True)

    async def send(self, content=None, **_kwargs):
        server, bot = self._server, self._bot
        await asyncio.sleep(server.random.uniform(0.08, 0.25))
        if not bot.online:
            raise RuntimeError("not connected")
        entry = server.post(bot.player.id, bot.player.name, content)
        server.command(bot.player, content, entry.id)
        return server.copy(entry, bot)

    def history(self, limit=100, after=None, before=None, oldest_first=None, around=None):
        server, bot = self._server, self._bot

        async def walk():
            count = 0
            entries = list(server.messages)
            for entry in entries if oldest_first else reversed(entries):
                stamp = entry.base["created_at"]
                if isinstance(after, _real_datetime) and stamp <= after:
                    continue
                yield server.copy(entry, bot)
                count += 1
                if limit is not None and count >= limit:
                    return
        return walk()

    async def fetch_message(self, message_id):
        entry = self._server.by_id.get(message_id)
        if entry is None:
            raise RuntimeError("Unknown Message")
        return self._server.copy(entry, self._bot)


class Bot:
    """Stands in for ``commands.Bot``."""

    def __init__(self, sim, server, player):
        self.sim, self.server, self.player = sim, server, player
        self.loop = sim.loop
        self.user = SimpleNamespace(id=player.id, name=player.name, display_name=player.name, bot=False)
        self.events = {}
        self.online = True
        self.closed = False
        self.ws = SimpleNamespace(session_id="s", socket=None)
        self.http = SimpleNamespace(request=self.request)
        self.latency = 0.05
        self.guilds = [server.guild]
        self.channel = Channel(self, server)

    async def request(self, route, json=None, **_options):
        """Discord's web address: the list of slash commands, and one being given."""
        if json is None:
            return {"application_commands": [
                {"id": str(number), "name": name, "type": 1, "version": "1", "application_id": str(MUDAE_ID)}
                for number, name in enumerate(("tu", "wa"), 1)]}
        server = self.server
        failing = server.in_window(server.slash_fails)
        self.player.stats["slash"] += 1
        await asyncio.sleep(server.random.uniform(0.1, 0.3))
        if failing is None or failing[2] >= 500:
            server.command(self.player, "$" + json["data"]["name"], None)
        if failing is not None:
            raise discord.HTTPException(SimpleNamespace(status=failing[2], reason="made up"), "made up")
        return None

    def event(self, function):
        self.events[function.__name__] = function
        return function

    def run(self, *_args, **_kwargs):
        return None

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True

    def get_channel(self, channel_id):
        return self.channel if int(channel_id) == self.channel.id else None

    async def fetch_channel(self, channel_id):
        return self.get_channel(channel_id)

    def get_guild(self, guild_id):
        return self.server.guild if guild_id == self.server.guild.id else None

    async def process_commands(self, _message):
        return None

    async def wait_until_ready(self):
        return None

    def deliver(self, message):
        if not self.closed:
            self.sim.spawn(self.events["on_message"](message), self)

    def reaction(self, payload):
        if self.online and not self.closed:
            self.sim.spawn(self.events["on_raw_reaction_add"](payload), self)


PRESET = {
    "token": "x", "prefix": "/////", "mudae_prefix": "$", "roll_command": "wa", "min_kakera": 200, "delay_seconds": 0,
    "start_delay": 0, "key_mode": False, "snipe_mode": False, "snipe_delay": 0, "snipe_ignore_min_kakera_reset": False,
    "wishlist": [], "series_snipe_mode": False, "series_snipe_delay": 0, "series_wishlist": [], "roll_speed": 2.0,
    "kakera_snipe_mode": False, "kakera_snipe_threshold": 0, "reactive_snipe_on_own_rolls": True, "rolling": True,
    "kakera_reaction_snipe_mode": False, "kakera_reaction_snipe_delay": 0, "kakera_reaction_snipe_targets": [],
    "dk_power_management": False, "auto_dk_enabled": False, "reactive_snipe_delay": 0.5, "auto_us_enabled": False,
    "auto_us_limit": 0, "auto_mk_enabled": False, "auto_rolls_enabled": False, "auto_rolls_limit": 0,
    "claim_interval": 180, "roll_interval": 60, "auto_p_enabled": False, "save_logs_txt": False,
}


class Sim:
    """One run: the clock, the servers, the accounts."""

    def __init__(self, seed=1, start=START):
        self.clock = Clock(start)
        self.loop = VirtualLoop(self.clock)
        self.random = random.Random(seed)
        self.seed = seed
        self.servers = {}
        self.accounts = []       # (bot name, server, player, preset)
        self.bots = []
        self.logs = []
        self.debug = False
        self.errors = []
        self.tasks = set()
        self.folder = tempfile.TemporaryDirectory()
        self.store_path = os.path.join(self.folder.name, "state.json")
        self._patches = []

    def __enter__(self):
        random.seed(self.seed)
        self._patches = self.clock.patches()
        self._patches += [
            mock.patch.object(mudae_bot, "_account_state_store", AccountStateStore(self.store_path)),
            mock.patch.object(mudae_bot, "_active_clients", type(mudae_bot._active_clients)()),
        ]
        for patch in self._patches:
            patch.start()
        for name in ("_tu_interval_coordinator", "_server_reset_coordinator"):
            fresh = mock.patch.object(mudae_bot, name, type(getattr(mudae_bot, name))())
            fresh.start()
            self._patches.append(fresh)
        for name in ("_server_clocks",):
            if hasattr(mudae_bot, name):
                fresh = mock.patch.object(mudae_bot, name, type(getattr(mudae_bot, name))())
                fresh.start()
                self._patches.append(fresh)

        def note(message, preset_name="", log_type="INFO", client=None):
            if str(log_type).upper() != "DEBUG" or self.debug:
                self.logs.append((self.clock.now, preset_name, str(message)))
        quiet = mock.patch.object(mudae_bot.BotLogger, "log", staticmethod(note))
        quiet.start()
        self._patches.append(quiet)
        mudae_bot._mobile_runtime_stop_event.clear()
        asyncio.set_event_loop(self.loop)
        return self

    def __exit__(self, *_exc):
        self.stop_accounts()
        for patch in reversed(self._patches):
            patch.stop()
        asyncio.set_event_loop(None)
        self.loop.close()
        self.folder.cleanup()

    def server(self, guild_id=1, channel_id=123, **options):
        server = Server(self.clock, guild_id, channel_id, seed=self.seed + guild_id, **options)
        server.clock_loop = self.loop
        self.servers[guild_id] = server
        return server

    def account(self, server, name, *, profile=None, index=1, stock=None, **preset):
        player = Player(2000 + len(self.accounts), name, **(stock or {}))
        player.power_at = self.clock.now
        server.players[player.id] = player
        profile = profile or name
        data = {**PRESET, "channel_id": server.channel_id, "_source_preset_name": profile, "_account_index": index,
                **preset}
        self.accounts.append((name, server, player, data))
        return player

    def spawn(self, coroutine, bot):
        task = self.loop.create_task(coroutine)
        self.tasks.add(task)

        def done(finished):
            self.tasks.discard(finished)
            if not finished.cancelled() and finished.exception() is not None:
                self.errors.append((bot.player.name, finished.exception()))
        task.add_done_callback(done)
        return task

    def start_accounts(self):
        """Open the app: build every account and let Discord say it is ready."""
        for name, server, player, data in self.accounts:
            bot = Bot(self, server, player)

            with mock.patch.object(mudae_bot.commands, "Bot", return_value=bot):
                mudae_bot.run_bot(preset_name=name, preset_data=dict(data), log_function=lambda *_a, **_k: None)
            with mudae_bot._active_clients_lock:
                if bot not in mudae_bot._active_clients:
                    (mudae_bot._active_clients.append if hasattr(mudae_bot._active_clients, "append")
                     else mudae_bot._active_clients.add)(bot)
            # The settings file is read in a thread, and a thread needs real time.
            bot._preset_reload.path = None
            self.bots.append(bot)
            server.clients.append(bot)
            self.spawn(bot.events["on_ready"](), bot)

    def stop_accounts(self):
        """Close the app; what it wrote to its files stays."""
        for bot in self.bots:
            bot.closed, bot.online = True, False
            bot._runtime_stopping = True
            if bot in bot.server.clients:
                bot.server.clients.remove(bot)
        self.bots.clear()
        pending = asyncio.all_tasks(self.loop)
        for task in pending:
            task.cancel()
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        mudae_bot._active_clients.clear()

    def restart_app(self, closed_for=30.0):
        self.stop_accounts()
        self.run(closed_for)
        mudae_bot._account_state_store = AccountStateStore(self.store_path)
        self.start_accounts()

    def reconnect(self, bot, away=20.0):
        bot.online = False

        def back():
            bot.online = True
            self.spawn(bot.events["on_ready"](), bot)
        self.loop.call_later(away, back)

    def by_hand(self, bot, text):
        """The person types something with an account."""
        entry = bot.server.post(bot.player.id, bot.player.name, text)
        bot.server.command(bot.player, text, entry.id, by_hand=True)

    def at(self, seconds, function, *args):
        """Do something ``seconds`` after now."""
        self.loop.call_later(seconds, function, *args)

    def run(self, seconds):
        async def sleep():
            await asyncio.sleep(seconds)
        self.loop.run_until_complete(sleep())

    def hours(self, count):
        self.run(count * HOUR)

    # -- what happened ----------------------------------------------------
    def windows(self, player, server):
        """``$tu`` of a player for each reset window: {window start: count}."""
        return collections.Counter(round(start) for start in player.tu_windows)

    def worst(self, server):
        return max([max(self.windows(player, server).values(), default=0) for player in server.players.values()] or [0])

    def needless(self):
        """``$tu`` beyond one an hour that no unanswered one excuses, over all accounts."""
        count = 0
        for _name, _server, player, _data in self.accounts:
            hours = {}
            for start, answered in zip(player.tu_windows, player.tu_answered):
                hours.setdefault(round(start), []).append(answered)
            count += sum(max(0, len(tries) - 1 - (not tries[0])) for tries in hours.values())
        return count

    def lines(self, text, name=None):
        return [line for _, who, line in self.logs if text in line and (name is None or who == name)]

    def report(self):
        rows = []
        for name, server, player, _data in self.accounts:
            server.settle(player)
            hours = max(1e-9, (self.clock.now - self.clock.start) / HOUR)
            windows = self.windows(player, server)
            rows.append((name, len(player.tu_times), round(len(player.tu_times) / hours, 2), max(windows.values(), default=0),
                         player.stats["rolls"], player.lost_rolls, player.stats["claims"], player.stats["limit"],
                         player.stats["us taken"], player.stats["item taken"], player.stats["kakera"],
                         player.stats["power overspent"]))
        return rows


HEAD = ("account", "$tu", "$tu/h", "worst h", "rolls", "unused", "claims", "limit", "us", "item", "kakera", "overspent")


def show(sim):
    print("  ".join(f"{title:>9}" for title in HEAD))
    for row in sim.report():
        print("  ".join(f"{str(cell):>9}" for cell in row))
    for error in sim.errors[:5]:
        print("ERROR", error)


def night(hours=10.0, seed=3):
    """A night like one from a real log: seven accounts, refused $us and $rolls, lost ticks
    and pictures, two silent hours, reconnects, and only the main paused part of the time."""
    sim = Sim(seed)
    sim.__enter__()
    server = sim.server(minute=9, rolls=10, claim_hour=2)
    server.lose_picture, server.lose_roll, server.lose_tick = 0.01, 0.02, 0.8
    server.claimable_every, server.kakera_every = 23, 9
    for number in range(7):
        sim.account(server, f"Alt{number}", profile=f"Profile{number // 4}", index=number % 4 + 1,
                    stock=dict(us_stock=0, rolls_items=3 if number < 5 else 0),
                    auto_us_enabled=number in (0, 1, 2, 4), auto_rolls_enabled=True, auto_dk_enabled=True)
    sim.start_accounts()
    server.down = [(START + 3.4 * HOUR, START + 5.6 * HOUR)]
    for number in range(12):
        sim.at(sim.random.uniform(0.2, hours - 0.2) * HOUR,
               lambda: sim.bots and sim.reconnect(sim.random.choice(sim.bots), sim.random.uniform(3, 60)))
    sim.hours(hours)
    return sim


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "night"
    with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
        result = {"night": night}[which](*(float(value) for value in sys.argv[2:3]))
    show(result)
    if "--log" in sys.argv:
        for at, who, line in result.logs:
            print(f"{(at - START) / 60:7.1f} {who} {line}")
    result.__exit__(None, None, None)
