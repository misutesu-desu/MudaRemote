"""Write down button presses and what they do, so they can be read and built from the log.

While "Record button presses" is on, the game bot's answers to a command that
one of the running accounts typed by hand ($shop, $op, $mm, …) are written to
the log with their whole build, and every later change of them with what was
different and which button it must have been. Beside that every press, the
bot's own included, is one line (``button_presses``). Every
line starts with ``buttons``.

A press made in Discord's own app is not announced to this program for sure,
so three things are kept: the interaction events when they arrive, every
answer (edit, new or private message, reaction, deletion) with its time, and
the likely button worked out from the difference before → after. A new message
that carries no link to a press is kept as well when nothing else explains it,
and says «not sure»: a refusal must not be missing just because no event came.

How it listens: ``Seat`` puts itself in front of the gateway handlers of one
client (``client._connection.parsers``, the table discord.py looks every event
up in) and in front of ``client.http.request`` and ``interact`` to know what
the app itself sent: every press of the bot goes through there, whichever
feature it is for. It only reads, hands a copy to one background thread and
always calls what is behind it. Switched off, all is as if it had never been there.
"""

import copy
import json
import re
import threading
import time
import weakref
from collections import OrderedDict, deque, namedtuple

from .button_presses import ROLLS, Presses, about, clean_text, parse_marriage, raw_state
from .manual_commands import ANSWER, ANSWERS, ROLL, classify_command
from .message_parts import changes, describe, flag_text, guess_button, parts_of, quote, redact_keep_ids, rows, text_field, tree
from .message_parts import Field, as_dict as _dict, as_list as _list, id_text as _id, seconds_text as _seconds

SETTING = "record_button_presses"

LINE_CHARS = 900
WATCH_SECONDS = 15 * 60
MAX_CARDS = 20
LINES_PER_HOUR = 2000
# The bot's own presses have a share of their own, so that a busy hour cannot push out what the player does.
PRESSES_PER_HOUR = 1000
# A reply without any link to the command counts as its answer for this long, and for this many messages.
COMMAND_SECONDS = 15.0
COMMAND_REPLIES = 4
# After a press or a change the game bot may answer with a new message that has no link either.
ACT_SECONDS = 8.0
# Somebody else's command explains an unlinked message for this long.
OTHERS_SECONDS = 10.0
QUEUE_LIMIT = 500
# The messages around a press are looked at for this long.
PRESS_SECONDS = 16.0
RAW_CARDS = 30
IDLE_SECONDS = 20.0
PRIVATE_FLAG = 1 << 6
CARD_FLAG = 1 << 15   # components v2

# Discord sends INTERACTION_FAILURE, the library waits for INTERACTION_FAILED.
INTERACTIONS = ("INTERACTION_CREATE", "INTERACTION_SUCCESS", "INTERACTION_FAILURE", "INTERACTION_FAILED", "INTERACTION_MODAL_CREATE")
EVENTS = ("MESSAGE_CREATE", "MESSAGE_UPDATE", "MESSAGE_DELETE", "MESSAGE_DELETE_BULK",
          "MESSAGE_REACTION_ADD", "MESSAGE_REACTION_REMOVE") + INTERACTIONS
_MESSAGE_KEYS = ("id", "channel_id", "guild_id", "author", "content", "timestamp", "edited_timestamp", "flags", "type",
                 "nonce", "message_reference", "interaction", "interaction_metadata", "embeds", "components",
                 "attachments")
_STATE_KEYS = ("content", "embeds", "components", "attachments", "flags")
_ANSWER_RE = re.compile(r"^(?:{}|ok|stop|\$exit|\d[\d.,]{{0,11}})$".format("|".join(ANSWERS)), re.IGNORECASE)
_OTHER_NAME_RE = re.compile(r"^\W{0,3}\*\*([^*\n]{1,40})\*\*\s*[,:]")
_MENTION_RE = re.compile(r"<@!?(\d+)>")
_KAKERA_WON_RE = re.compile(r"\+\s*\d[\d.,]*\W*\(\s*\$k\s*\)", re.IGNORECASE)
_SECRET_KEY_RE = re.compile(r"token|secret|session|auth", re.IGNORECASE)
# $tu, $ku, $mu, $rtu …: the commands that tell how long it is until the next claim or reaction.
_TIMER_COMMAND_RE = re.compile(r"\W*[a-z]{1,2}u$")


def wanted(data):
    """Whether a profile's saved settings ask for the recording."""
    return (data or {}).get(SETTING) is True


def _has_picture(data):
    return any(isinstance(embed, dict) and embed.get("image") for embed in _list(data.get("embeds")))


# Why a message of the game bot is recorded. ``sure``: it is the player's; ``holds``: messages that come after it
# without a link may belong to it; ``note``: one more line for the entry.
Found = namedtuple("Found", "seat command why sure holds note", defaults=(True, True, ""))
# Another command asked in the same channel. ``own``: by one of our accounts (the app itself, or a roll).
Asked = namedtuple("Asked", "at channel text own roll user")


class Command:
    """A command typed by hand. ``seat`` is a weak reference here and below: a closed client must not live on."""

    def __init__(self, number, seat, channel, word, at):
        self.number = number
        self.seat = weakref.ref(seat)
        self.user = seat.user_id()
        self.channel = channel
        self.word = word
        self.asked = at
        self.left = COMMAND_REPLIES
        self.met = False      # it has its answer: what comes now belongs to the card


class Card:
    def __init__(self, number, seat, channel, command, sure, at):
        self.number = number
        self.seat = weakref.ref(seat)
        self.channel = channel
        self.command = command
        self.sure = sure      # it is the player's; else its changes name no «likely» press
        self.holds = False    # as in ``Found``
        self.at = at          # its last change
        self.alive = at       # the last thing that had to do with it
        self.state = {}
        self.parts = []
        self.edited = ""
        self.press = None     # (at, custom_id) of the app's own last press
        self.unseen = False   # lines about it were left out: the next ones print it whole

    @property
    def pressable(self):
        return any(part.name == "button" or part.name.endswith("menu") for part in self.parts)


class Share:
    """An hour's allowance of lines."""

    def __init__(self):
        self.end = 0.0
        self.lines = self.missed = 0
        self.full = False


class Recorder:
    """What all accounts of this process record together, so a message two of them see is written once."""

    def __init__(self, *, clock=time.monotonic, wall=time.time, threaded=True):
        self.clock = clock
        self.wall = wall
        self.threaded = threaded
        self._ready = threading.Condition()
        self._queue = deque()
        self._thread = None
        self._missed = 0
        self.roster = ()                   # weak references to the seats that are on; replaced, never changed
        self.own_ids = set()
        self.hot_until = 0.0
        self.sent_nonces = OrderedDict()   # what the app sent itself: nonce -> message id a press was for, or ""
        self.sent_texts = deque(maxlen=60)
        self.expected = {}                 # message or channel id with a press on it -> until when it is looked at
        self.app_reactions = deque(maxlen=40)   # (account, channel, at)
        self.raw_cards = OrderedDict()     # components v2 messages as they came: the library keeps none of their parts
        # From here on only the background thread touches anything.
        self.presses = Presses(self)
        self.names = set()
        self.nicks = {}                    # account id -> names it was seen with
        self.commands = deque(maxlen=20)
        self.command_ids = OrderedDict()
        self.cards = OrderedDict()
        self.followed = []                 # the player's cards, the one changed last at the end; a deleted one stays its time
        self.settled = OrderedDict()       # message ids already looked at and not recorded
        self.others = deque(maxlen=20)     # what else was asked and may explain a reply as well
        self.strangers = OrderedDict()     # names of other players who asked something
        self.typed_since_on = False
        self.reacted = OrderedDict()
        self.app_interactions = OrderedDict()
        self.hand = None                   # (at, event, id) of the last interaction that was not the app's
        self.numbers = {"command": 0, "card": 0, "window": 0}
        self.shares = {False: Share(), True: Share()}   # is it a press of the bot?

    # ---- called on the accounts' event loops: short, and safe to call from several of them

    def heat(self, at=None):
        self.hot_until = max(self.hot_until, (self.clock() if at is None else at) + WATCH_SECONDS)

    def warm(self):
        return self.clock() < self.hot_until

    def seat_on(self, seat, on):
        with self._ready:
            kept = [ref for ref in self.roster if ref() is not None and ref() is not seat]
            self.roster = tuple(kept + [weakref.ref(seat)] if on else kept)

    def seats(self):
        return [seat for seat in (ref() for ref in self.roster) if seat is not None]

    def is_own(self, author):
        if author and author not in self.own_ids:
            self.own_ids.update(seat.user_id() for seat in self.seats())
        return bool(author) and author in self.own_ids

    def note_sent(self, nonce, message_id=""):
        self.sent_nonces[str(nonce)] = str(message_id or "")
        while len(self.sent_nonces) > 300:
            self.sent_nonces.popitem(last=False)

    def expect(self, message, channel, at=None):
        self.expected[message] = self.expected[channel] = (self.clock() if at is None else at) + PRESS_SECONDS

    def expects(self, key):
        return self.expected.get(key, 0.0) > self.clock()

    def reacted_by_app(self, user, channel, since):
        return any(entry[:2] == (user, channel) and entry[2] >= since for entry in list(self.app_reactions))

    def keep_raw(self, data):
        known = self.raw_cards.get(_id(data))
        if known and "edited_timestamp" in data and str(data["edited_timestamp"] or "") < str(known["edited_timestamp"] or ""):
            return   # another account is late with an older state
        self.raw_cards[_id(data)] = {key: data.get(key) for key in ("content", "embeds", "components", "edited_timestamp")}
        while len(self.raw_cards) > RAW_CARDS:
            self.raw_cards.popitem(last=False)

    def put(self, seat, event, data):
        item = (seat, event, data, self.clock())
        if not self.threaded:
            self._work(item)
            return
        with self._ready:
            if len(self._queue) >= QUEUE_LIMIT:
                self._missed += 1
                return
            self._queue.append(item)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="MudaRemote-ButtonRecord", daemon=True)
                self._thread.start()
            self._ready.notify()

    def _run(self):
        while True:
            with self._ready:
                due = self.presses.next_due()
                if not self._queue and not self._ready.wait_for(
                        lambda: self._queue, IDLE_SECONDS if due is None else max(0.0, due - self.clock())):
                    if due is None:
                        self._thread = None
                        return
                    item = None
                else:
                    item = self._queue.popleft()
                missed, self._missed = self._missed, 0
            if item is None:
                self.tick()
                continue
            if missed:
                self.say(item[0], ["buttons: {} events came too fast and are missing here".format(missed)])
            self._work(item)

    def tick(self):
        """Write the presses nothing more is expected for."""
        self.presses.due(self.clock())

    def _work(self, item):
        seat, event, data, at = item
        try:
            self._forget_old(at)
            self.presses.due(at)
            handler = getattr(self, "_on_" + event.lower(), None)
            if handler is not None:
                handler(seat, data, at)
        except Exception as error:   # an odd payload must not end the recording
            self.say(seat, ["buttons: could not read one {} ({}: {})".format(
                event, error.__class__.__name__, redact_keep_ids(quote(str(error)[:200])))])

    # ---- writing

    @staticmethod
    def _log(seat, line):
        try:
            seat.log(line)
        except Exception:
            pass   # a full disk ends the line, not the recording

    def say(self, seat, lines, card=None, bot=False):
        """Log ``lines`` unless this hour's share is used up (said once). False when they were left out."""
        now, share, limit = self.clock(), self.shares[bot], PRESSES_PER_HOUR if bot else LINES_PER_HOUR
        if now >= share.end:
            full, missed = share.full, share.missed
            share.end, share.lines, share.missed, share.full = now + 3600.0, 0, 0, False
            if full:
                self._log(seat, "buttons presses by the bot are written again; {} were left out".format(missed) if bot else
                          "buttons: recording goes on; a card that changed meanwhile is written out whole at its next change")
        if share.full or share.lines + len(lines) > limit:
            if not share.full:
                share.full = True
                self._log(seat, "buttons{}: {} lines in one hour are the limit; the next ones are left out until {}".format(
                    " presses by the bot" if bot else "", limit, time.strftime("%H:%M", time.localtime(self.wall() + share.end - now))))
            share.missed += len(lines)
            if card is not None:
                card.unseen = True
            return False
        share.lines += len(lines)
        for line in lines:
            self._log(seat, line)
        return True

    def entry(self, seat, what, lines, card=None):
        """One entry; its lines are numbered (1/6) when it takes more than one."""
        total = len(lines)
        return self.say(seat, ["buttons {}{} {}".format(what, " ({}/{})".format(index + 1, total) if total > 1 else "", line)
                               for index, line in enumerate(lines)], card)

    def _forget_old(self, at):
        for key in [key for key, card in self.cards.items() if at - card.alive > WATCH_SECONDS]:
            del self.cards[key]
        self.followed = [card for card in self.followed if at - card.alive <= WATCH_SECONDS]
        for key in [key for key, until in list(self.expected.items()) if until <= at]:
            self.expected.pop(key, None)

    def _follow(self, card):
        if card in self.followed:
            self.followed.remove(card)
        self.followed.append(card)

    # What may explain a text beside the presses of the bot (asked by ``presses``).

    def follows(self, channel):
        return any(card.channel == channel for card in self.followed)

    def pressed_by_hand(self, at):
        return self.hand is not None and at - self.hand[0] <= ACT_SECONDS

    def awaits(self, user, channel, text, at, timers):
        """Has this account asked something here that these words may answer?

        ``timers``: they tell how long it is until the next claim or reaction, so most commands are not meant."""
        words = [entry.word for entry in self.commands if entry.channel == channel and entry.user == user and not entry.met
                 and entry.left > 0 and at - entry.asked <= COMMAND_SECONDS]
        words += [entry.text for entry in self.others if entry.channel == channel and entry.user == user and not entry.roll
                  and at - entry.at <= OTHERS_SECONDS]
        return any(not timers or _TIMER_COMMAND_RE.match(word) or word in text.casefold() for word in words)

    @staticmethod
    def _keep(table, key, value=True, limit=300):
        table[key] = value
        while len(table) > limit:
            table.popitem(last=False)

    # ---- switched on and off

    def _on_switch(self, seat, on, at):
        if on:
            self.heat(at)   # a card that is open already counts too
            self.typed_since_on = False
        else:
            self.presses.end_all(at, seat)
        if any(other is not seat and not other.closed() for other in self.seats()):
            return
        if not on:
            self.say(seat, ["buttons: recording is off"])
            return
        self.say(seat, [
            "buttons: recording is on until the switch is turned off. It writes down what the game bot answers to commands "
            "typed by hand, and one line for every button press; a card is followed for {} min after its last change, {} at once".format(
                WATCH_SECONDS // 60, MAX_CARDS),
            "buttons: how to read it: [0.2.a] is a place: part 0, in it part 2, its accessory (the button beside a text); "
            "c = plain text, e = embed, f = field, o = menu option, m = picture, x = attached file. Texts are JSON strings"])

    # ---- messages

    def _on_message_create(self, seat, data, at):
        key = _id(data)
        if not key or key in self.cards or key in self.settled or key in self.command_ids:
            return
        author = _id(data.get("author"))
        if author == seat.game_id:
            found = None if self.presses.message_came(seat, data, at) else self._answer_to(seat, data, at)
            if found is None:
                self._keep(self.settled, key)
            else:
                self._new_card(seat, data, at, found)
            return
        self._typed(seat, key, author, data, at)

    def _typed(self, seat, key, author, data, at):
        content = str(data.get("content") or "")
        channel = _id(data.get("channel_id"))
        kind, word = classify_command(content, seat.prefix(), seat.roll_command())
        own = self.is_own(author)
        for name in (_dict(data.get("author")).get(key) for key in ("username", "global_name")):
            self._learn(name, own)
        nick = _dict(data.get("member")).get("nick")
        self._learn(nick, own)
        if own and nick:
            self.nicks.setdefault(author, set()).add(str(nick))
        if not own or kind == ROLL or self._sent_by_app(author, channel, content, data.get("nonce")):
            self._keep(self.settled, key)
            if word:
                self.others.append(Asked(at, channel, seat.prefix() + word if kind != ANSWER else word, own, kind == ROLL, author))
            return
        typist = next((other for other in self.seats() if other.user_id() == author), seat)
        if content.startswith(seat.prefix()) and kind != ANSWER:
            self.typed_since_on = True
            for other in [other for other, card in self.cards.items() if not card.sure and card.channel != channel]:
                del self.cards[other]   # taken while nothing told where the player is
            self.numbers["command"] += 1
            command = Command(self.numbers["command"], typist, channel, seat.prefix() + word, at)
            self.commands.append(command)
            title = "typed by hand:"
        else:
            command = next((entry for entry in reversed(self.commands) if entry.channel == channel), None)
            if command is None:
                return
            command.asked, command.left, command.met = at, COMMAND_REPLIES, False
            title = "answered by hand:"
        self._keep(self.command_ids, key, command)
        self.heat(at)
        self.entry(command.seat() or seat, "command {}".format(command.number), rows(title, [
            text_field("text", content), Field("message", key), Field("channel", channel),
            Field("guild", _id(data.get("guild_id")) or "none (private chat)")], LINE_CHARS))

    def _learn(self, name, own):
        if name and own:
            self.names.add(str(name).casefold())
        elif name:
            self._keep(self.strangers, str(name).casefold())

    def _sent_by_app(self, author, channel, content, nonce):
        known = nonce is not None and str(nonce) in self.sent_nonces
        for entry in list(self.sent_texts):
            if entry[:3] == (author, channel, content) and self.clock() - entry[3] < 30.0:
                # Another account sees the same message without its nonce.
                self.sent_texts.remove(entry)
                return True
        return known

    def _names_player(self, data):
        """Does the message name one of our accounts: its id anywhere (also in a button's id), or its name in a text?"""
        text = " ".join(part.text(key) for part in parts_of(data) for key in part.fields).replace("\\", "").casefold()
        ids, names = set(self.own_ids), set(self.names)
        for seat in self.seats():
            ids.add(seat.user_id())
            names.update(name.casefold() for name in seat.user_names())
        if any(own and own in text for own in ids):
            return True
        # A very short name is also a word: only as the game bot writes names, in bold.
        return any(re.search((r"(?<!\w)" if len(name) > 3 else r"\*\*") + re.escape(name) + r"(?!\w)", text) for name in names if name)

    def _answer_to(self, seat, data, at):
        """How this message of the game bot belongs to the player, or None."""
        channel = _id(data.get("channel_id"))
        used = _dict(data.get("interaction_metadata")) or _dict(data.get("interaction"))
        user = _id(used.get("user")) or _id(used.get("user_id"))
        if user and not self.is_own(user):
            return None
        by_app = _id(used) in self.app_interactions
        reply_to = _id(_dict(data.get("message_reference")).get("message_id"))
        for target in (_id(used.get("interacted_message_id")), reply_to):
            if target in self.cards:
                card = self.cards[target]
                card.alive = at
                card.sure = card.sure or bool(user)
                return Found(card.seat(), card.command, "answers a press{} on card {}, {} after its last change".format(
                    " of the bot" if by_app else "", card.number, _seconds(at - card.at)))
            if target in self.command_ids:
                command = self.command_ids[target]
                return Found(command.seat(), command, "replies to command {}, {} after it".format(command.number, _seconds(at - command.asked)))
            if target and (target in list(self.sent_nonces.values()) or target == reply_to and not user and target in self.settled):
                return None   # the app's own click on a roll, or an answer to somebody else
        private = bool((data.get("flags") if isinstance(data.get("flags"), int) else 0) & PRIVATE_FLAG)
        if user or private:
            if by_app:
                return None
            if used.get("name") and classify_command(seat.prefix() + str(used["name"]), seat.prefix(), seat.roll_command())[0] == ROLL:
                return None
            if not user and self.app_interactions and at - next(reversed(self.app_interactions.values())) < ACT_SECONDS:
                return None
            owner = next((other for other in self.seats() if other.user_id() == user), seat)
            command = next((entry for entry in reversed(self.commands)
                            if entry.channel == channel and at - entry.asked < WATCH_SECONDS), None)
            why = "answers a press or slash command made by hand" + (" (/{})".format(used["name"]) if used.get("name") else "")
            if command is not None:
                why += ", {} after command {}".format(_seconds(at - command.asked), command.number)
            return Found(owner, command, why, holds=command is not None or bool(used.get("name")))
        return self._unlinked(seat, data, channel, at)

    def _unlinked(self, seat, data, channel, at):
        """The same for a message that says nothing about what it answers: by its time, its text and what else was asked."""
        text = str(data.get("content") or "")
        if about(clean_text(text)) == ROLLS:
            self._answered([entry for entry in self.others if entry.channel == channel and entry.roll])
            return None
        private_chat = not data.get("guild_id")
        command = next((entry for entry in reversed(self.commands)
                        if not entry.met and entry.left > 0 and at - entry.asked <= COMMAND_SECONDS
                        and (entry.channel == channel or private_chat)), None)
        card = None
        if command is None:
            card = next((entry for entry in reversed(self.followed)
                         if entry.channel == channel or private_chat and entry.seat() is seat), None)
        pressed = self.pressed_by_hand(at)
        late = card is not None and not pressed and at - card.at > ACT_SECONDS
        asked = [entry for entry in self.others if entry.channel == channel and at - entry.at <= OTHERS_SECONDS]
        picture = _has_picture(data)
        if command is None and card is None or picture and (asked or late):
            self._answered([entry for entry in asked if entry.roll == picture] or asked)
            return None   # nothing of the player's is open here, or it is a roll
        named = private_chat or self._names_player(data)
        if (card is not None or not named) and (_KAKERA_WON_RE.search(text) or parse_marriage(text)):
            return None   # what became of a roll
        built = bool(data.get("embeds") or data.get("components"))
        stranger = ""
        if named:
            asked = [entry for entry in asked if entry.own]
        else:
            stranger = _OTHER_NAME_RE.match(text)
            stranger = stranger.group(1) if stranger else ""
            if _MENTION_RE.search(text) or stranger and (asked or stranger.casefold() in self.strangers):
                self._answered(asked)
                return None
        if built:
            asked = [entry for entry in asked if not entry.roll]   # a roll is answered with a picture or a plain text
        if asked and card is not None and (built or late and not named):
            self.entry(seat, "left out", ["one message of the game bot, {} after {} by {}: message={}".format(
                _seconds(at - asked[0].at), quote(asked[0].text), "one of your accounts" if asked[0].own else "another player", _id(data))])
            self._answered(asked)
            return None
        doubt = ""
        if asked:
            if named:
                self._answered(asked)
            doubt = "{} was asked here {} before".format(quote(asked[0].text), _seconds(at - asked[0].at))
        elif stranger:
            doubt = "it begins with a name that is not yours"
        elif late and not named:
            doubt = "it names nobody"
        if command is not None:
            command.left -= 1
            command.met = not doubt
            why = "answers command {}, {} after it".format(command.number, _seconds(at - command.asked))
        else:
            command = card.command
            why = "came {} after the last change of card {}".format(_seconds(at - card.at), card.number)
            if pressed:
                why += " and {} after a press by hand".format(_seconds(at - self.hand[0]))
            elif late and named:
                why += " and names you"
        return Found((command or card).seat(), command, why + (" (not sure: {})".format(doubt) if doubt else ""), not doubt, card is None)

    def _answered(self, asked):
        """The oldest of these commands has its answer now, so it explains no other message."""
        if asked:
            self.others.remove(asked[0])

    def _seen_on_change(self, seat, data, at):
        """The same for a card known only by its change: one that was open before the switch, or that was missed."""
        used = _dict(data.get("interaction_metadata")) or _dict(data.get("interaction"))
        user, channel = _id(used.get("user")) or _id(used.get("user_id")), _id(data.get("channel_id"))
        if _id(data) in self.settled or _has_picture(data) or user and not self.is_own(user) or _id(used) in self.app_interactions:
            return None
        why = "seen for the first time when it changed"
        note = "the state before is unknown, so this change names no button; type the command again and press on the new card"
        if user:
            return Found(seat, None, why + "; it answers a press or slash command made by hand", note=note)
        if not data.get("components") or _id(data.get("author")) != seat.game_id:
            return None
        if self._names_player(data):
            return Found(seat, None, why + "; it names you", note=note)
        # Any other card may be a stranger's. Before the first command nothing tells where the player is.
        if self.typed_since_on and not (any(card.channel == channel for card in self.followed) or any(
                command.channel == channel and at - command.asked <= WATCH_SECONDS for command in self.commands)):
            return None
        if self.hand and at - self.hand[0] <= ACT_SECONDS:
            why += ", {} after a press by hand".format(_seconds(at - self.hand[0]))
        elif not (isinstance(data.get("flags"), int) and data["flags"] & CARD_FLAG):
            return None
        return Found(seat, None, why + "; not sure that it is yours", False, False, note)

    def _new_card(self, seat, data, at, found):
        seat = found.seat or seat
        self.numbers["card"] += 1
        channel = _id(data.get("channel_id"))
        card = Card(self.numbers["card"], seat, channel, found.command, found.sure, at)
        card.state = {key: data.get(key) for key in _STATE_KEYS}
        card.parts = parts_of(card.state)
        card.edited = str(data.get("edited_timestamp") or "")
        card.holds = found.holds
        self.cards[_id(data)] = card
        while len(self.cards) > MAX_CARDS:
            del self.cards[self._least_needed()]
        if found.holds:
            self._follow(card)
            self.heat(at)
        used = _dict(data.get("interaction_metadata")) or _dict(data.get("interaction"))
        fields = [Field("message", _id(data)), Field("channel", channel), Field("guild", _id(data.get("guild_id")) or "none (private message)"),
                  Field("type", str(data.get("type"))), Field("flags", flag_text(data.get("flags")))]
        for key, value in (("reply_to", _id(_dict(data.get("message_reference")).get("message_id"))),
                           ("interaction", _id(used)), ("pressed_on", _id(used.get("interacted_message_id"))),
                           ("written", data.get("timestamp")), ("edited", data.get("edited_timestamp"))):
            if value:
                fields.append(Field(key, redact_keep_ids(quote(value))[1:-1]))
        self.entry(seat, "card {} new".format(card.number), rows(found.why + ":", fields, LINE_CHARS)
                   + ([found.note] if found.note else []) + self._whole(card), card)

    def _least_needed(self):
        """The place to give away: a text without a button first, then a card that may be a stranger's, then the oldest."""
        open_one = max((card.number for card in self.cards.values() if card.holds and card.pressable), default=0)
        return min((key for key, card in self.cards.items() if card.number != open_one),
                   key=lambda key: (self.cards[key].pressable, self.cards[key].sure))

    def _whole(self, card):
        return tree(card.parts, LINE_CHARS) or ["the message is empty"]

    def _on_message_update(self, seat, data, at):
        card = self.cards.get(_id(data))
        by_bot = self.presses.message_changed(data, at)
        if card is None:
            found = None if by_bot else self._seen_on_change(seat, data, at)
            if found is not None:
                self._new_card(seat, data, at, found)
            return
        edited = str(data.get("edited_timestamp") or "")
        if edited and card.edited and edited < card.edited:
            return   # the other account is late with an older state
        state = dict(card.state, **{key: data[key] for key in _STATE_KEYS if key in data})
        parts = parts_of(state)
        lines = changes(card.parts, parts, LINE_CHARS)
        if state.get("flags") != card.state.get("flags"):
            lines.insert(0, "flags: {} → {}".format(flag_text(card.state.get("flags")), flag_text(state.get("flags"))))
        before, since = card.parts, at - card.at
        card.state, card.parts, card.edited = state, parts, edited or card.edited
        if not lines:
            return
        card.at = card.alive = at
        self.cards.move_to_end(_id(data))
        if card.sure or card in self.followed:
            self._follow(card)
            self.heat(at)
        if card.unseen:
            card.unseen = False
            lines = ["changes in between were left out; the whole card now:"] + self._whole(card)
        else:
            lines.insert(0, "{} after the change before: message={}{}".format(
                _seconds(since), _id(data), " edited=" + quote(edited)[1:-1] if edited else ""))
            lines.extend(self._press(card, before, parts, at))
        self.entry(card.seat() or seat, "card {} change".format(card.number), lines, card)

    def _press(self, card, before, after, at, deleted=False):
        if card.press and at - card.press[0] <= ACT_SECONDS:
            pressed = next((part for part in before if part.text("custom_id") == card.press[1]), None)
            return ["pressed by the bot, not by hand: {}".format(
                describe(pressed) if pressed else "custom_id=" + quote(card.press[1]))]
        lines = guess_button(before, after, deleted).split("\n")
        lines[0] = ("likely: " if card.sure else "not sure that this card is yours; if it is: ") + lines[0]
        if self.hand and at - self.hand[0] <= ACT_SECONDS:
            lines[0] += "; {} (id {}) came {} before".format(self.hand[1], self.hand[2] or "none", _seconds(at - self.hand[0]))
        return lines

    def _on_message_delete(self, seat, data, at):
        key = _id(data)
        self.presses.message_deleted(key, at)
        card = self.cards.pop(key, None)
        if card is None:
            return
        self._keep(self.settled, key)
        self.entry(card.seat() or seat, "card {} deleted".format(card.number), [
            "{} after the change before: message={}".format(_seconds(at - card.at), key)]
            + self._press(card, card.parts, [], at, deleted=True), card)
        card.at = card.alive = at   # what comes right after a deletion may answer the same press

    def _on_message_delete_bulk(self, seat, data, at):
        ids = data.get("ids")
        for key in ids if isinstance(ids, list) else ():
            self._on_message_delete(seat, {"id": key}, at)

    def _reaction(self, seat, data, at, added):
        key, user = _id(data.get("message_id")), _id(data.get("user_id"))
        emoji = _dict(data.get("emoji"))
        card, command = self.cards.get(key), self.command_ids.get(key)
        if card is None and command is None:
            return
        mark = (key, user, _id(emoji), str(emoji.get("name")))
        if self.reacted.get(mark, False) == added:
            return
        self._keep(self.reacted, mark, added)
        target = "card {}".format(card.number) if card else "command {}".format(command.number)
        since = at - (card.at if card else command.asked)
        who = "the game bot" if user == seat.game_id else "your account"
        fields = [text_field("emoji", emoji.get("name") or "")]
        if emoji.get("id"):
            fields.append(Field("emoji_id", _id(emoji)))
        self.entry((card or command).seat() or seat, target, rows("{} {} a reaction, {} after it:".format(
            who, "added" if added else "took away", _seconds(since)), fields + [Field("message", key)], LINE_CHARS))

    def _on_message_reaction_add(self, seat, data, at):
        self._reaction(seat, data, at, True)

    def _on_message_reaction_remove(self, seat, data, at):
        self._reaction(seat, data, at, False)

    # ---- interactions

    def _interaction(self, seat, event, data, at):
        key, nonce = _id(data), str(data.get("nonce") or "")
        if nonce in self.sent_nonces or (key and key in self.app_interactions):
            if key:
                self._keep(self.app_interactions, key, at)
            self.presses.heard(event, data, at)
            return
        self.hand = (at, event, key)
        self.heat(at)
        fields = [Field(str(name), quote(redact_keep_ids(data[name]))[1:-1]) for name in sorted(data, key=str)
                  if isinstance(data[name], (str, int, float)) and not _SECRET_KEY_RE.search(str(name))]
        self.entry(seat, "event {}".format(event), rows("for something pressed or sent by hand:", fields, LINE_CHARS))

    def _on_interaction_create(self, seat, data, at):
        self._interaction(seat, "INTERACTION_CREATE", data, at)

    def _on_interaction_success(self, seat, data, at):
        self._interaction(seat, "INTERACTION_SUCCESS", data, at)

    def _on_interaction_failure(self, seat, data, at):
        self._interaction(seat, "INTERACTION_FAILURE", data, at)

    def _on_interaction_failed(self, seat, data, at):
        self._interaction(seat, "INTERACTION_FAILED", data, at)

    def _on_interaction_modal_create(self, seat, data, at):
        nonce = str(data.get("nonce") or "")
        if nonce in self.sent_nonces:
            self.presses.heard("INTERACTION_MODAL_CREATE", data, at)
            if self.sent_nonces[nonce] not in self.cards:
                return
        self.numbers["window"] += 1
        self.heat(at)
        fields = [Field("id", _id(data)), Field("nonce", quote(nonce)[1:-1]), text_field("title", data.get("title") or ""),
                  text_field("custom_id", data.get("custom_id") or "")]
        self.entry(seat, "window {} opened".format(self.numbers["window"]),
                   rows("with these fields to fill in:", fields, LINE_CHARS) + tree(parts_of(data), LINE_CHARS))

    # ---- the bot's own presses

    def _on_press_sent(self, seat, data, at):
        card = self.cards.get(data["message"])
        if card is not None:
            card.press = (at, data["custom_id"])
        look = data["look"]
        self.presses.sent(seat, data, look if isinstance(look, dict) else raw_state(*look), card, at)

    def _on_press_done(self, seat, data, at):
        self.presses.request_done(data["nonce"], data["error"], at)


RECORDER = Recorder()


def _held(message):
    """What ``raw_state`` needs of a message of the library, taken hold of at once: its next edit puts others in their place."""
    return message.content, message.embeds, message.components, getattr(message, "edited_at", None)


class Seat:
    """One account's place at the recorder. Nothing is attached to its client while it is off."""

    def __init__(self, client, game_id, log, recorder=None):
        self._client = weakref.ref(client)
        self.game_id = str(game_id)
        self.log = log
        self.recorder = recorder or RECORDER
        self.on = False
        self._taps = {}
        self._http = {}
        self._pressing = None   # the library's message a press is being sent for

    def user_id(self):
        return _id(getattr(getattr(self._client(), "user", None), "id", None))

    def user_names(self):
        user = getattr(self._client(), "user", None)
        return {str(name) for name in (getattr(user, "name", None), getattr(user, "global_name", None)) if name}

    def names(self, guild_id=None):
        """Every name the game bot may call this account by."""
        names = self.user_names() | self.recorder.nicks.get(self.user_id(), set())
        try:
            names.add(self._client().get_guild(int(guild_id)).me.nick)
        except Exception:
            pass   # a private chat, or a server the library does not know yet
        return names

    def recent_messages(self, channel, limit):
        """``(id, raw state)`` of the game bot's messages in a channel that the library remembers, newest first."""
        found = 0
        for message in reversed(list(getattr(getattr(self._client(), "_connection", None), "_messages", None) or ())):
            if _id(getattr(getattr(message, "channel", None), "id", None)) != channel or _id(getattr(message.author, "id", None)) != self.game_id:
                continue
            yield str(message.id), self.recorder.raw_cards.get(str(message.id)) or raw_state(*_held(message))
            found += 1
            if found >= limit:
                return

    def known_message(self, key):
        """The raw state of one message, or None."""
        if key in self.recorder.raw_cards:
            return self.recorder.raw_cards[key]
        for message in reversed(list(getattr(getattr(self._client(), "_connection", None), "_messages", None) or ())):
            if str(message.id) == key:
                return raw_state(*_held(message))
        return None

    def prefix(self):
        return str(getattr(self._client(), "mudae_prefix", "") or "$")

    def roll_command(self):
        return str(getattr(self._client(), "roll_command", "") or "")

    def closed(self):
        client = self._client()
        try:
            return client is None or bool(client.is_closed())
        except Exception:
            return False

    def switch(self, on):
        on = bool(on)
        client = self._client()
        if on == self.on or client is None:
            return
        try:
            if on:
                self._attach(client)
            else:
                self._detach(client)
        except Exception as error:   # another version of the library: the bot itself must not notice
            if on:
                try:
                    self._detach(client)
                except Exception:
                    pass
                self.log("buttons: recording is not possible here ({}: {})".format(error.__class__.__name__, error))
                return
        self.on = on
        self.recorder.seat_on(self, on)
        self.recorder.put(self, "SWITCH", on)

    def _attach(self, client):
        parsers = client._connection.parsers
        for event in EVENTS:
            tap = self._tap(event, parsers.get(event))
            self._taps[event] = (tap, parsers.get(event))
            parsers[event] = tap
        original, interact = client.http.request, client.http.interact
        note = self._note_request

        def request(route, *args, **kwargs):
            press = None
            try:
                press = note(route, kwargs)
            except Exception:
                pass
            return original(route, *args, **kwargs) if press is None else self._watch(press, original, route, args, kwargs)

        def pressed(*args, **kwargs):
            self._pressing = kwargs.get("message") or (args[3] if len(args) > 3 else None)
            try:
                return interact(*args, **kwargs)
            finally:
                self._pressing = None

        for name, tap in (("request", request), ("interact", pressed)):
            self._http[name] = (tap, client.http.__dict__.get(name))
            setattr(client.http, name, tap)

    async def _watch(self, press, original, route, args, kwargs):
        """The request of a press, as it would be, with a note of when and how it came back."""
        error = "it was given up before Discord took it"
        try:
            result = await original(route, *args, **kwargs)
            error = ""
            return result
        except Exception as problem:
            error = "{}: {}".format(problem.__class__.__name__, problem)
            raise
        finally:
            try:
                self.recorder.expect(*press[1:])
                self.recorder.put(self, "PRESS_DONE", {"nonce": press[0], "error": redact_keep_ids(" ".join(error.split()))[:200]})
            except Exception:
                pass

    def _detach(self, client):
        parsers = client._connection.parsers
        for event, (tap, original) in self._taps.items():
            if parsers.get(event) is not tap:
                continue
            if original is None:
                del parsers[event]
            else:
                parsers[event] = original
        self._taps = {}
        for name, (tap, original) in self._http.items():
            if client.http.__dict__.get(name) is not tap:
                continue
            if original is None:
                delattr(client.http, name)
            else:
                setattr(client.http, name, original)
        self._http = {}

    def _tap(self, event, original):
        see = self._see

        def tap(data):
            try:
                see(event, data)
            except Exception:
                pass
            if original is not None:
                return original(data)
        return tap

    def _see(self, event, data):
        """On the event loop: is this worth a copy? Most of a busy server's messages end here."""
        if not self.on:
            return
        recorder = self.recorder
        if not isinstance(data, dict):
            return
        if event in INTERACTIONS:
            recorder.put(self, event, copy.deepcopy(data))
            return
        if event.startswith("MESSAGE_DELETE"):
            if recorder.warm() or any(recorder.expects(_id(key)) for key in [data.get("id")] + _list(data.get("ids"))):
                recorder.put(self, event, {"id": data.get("id"), "ids": data.get("ids")})
            return
        if event.startswith("MESSAGE_REACTION"):
            if recorder.warm() and (_id(data.get("user_id")) == self.game_id or recorder.is_own(_id(data.get("user_id")))):
                recorder.put(self, event, copy.deepcopy(data))
            return
        author = _id(data.get("author"))
        content = data.get("content") if isinstance(data.get("content"), str) else ""
        if author == self.game_id or (event == "MESSAGE_UPDATE" and not author):
            used = _dict(data.get("interaction_metadata")) or _dict(data.get("interaction"))
            flags = data.get("flags") if isinstance(data.get("flags"), int) else 0
            if data.get("components") and (flags & CARD_FLAG or _id(data) in recorder.raw_cards):
                recorder.keep_raw(data)
            # A text may be what became of a press; a roll without one is not looked at.
            if not (recorder.warm() or recorder.is_own(_id(used.get("user"))) or flags & PRIVATE_FLAG
                    or (recorder.expects(_id(data)) if event == "MESSAGE_UPDATE" else content)):
                return
        elif event == "MESSAGE_UPDATE":
            return
        elif content.startswith(self.prefix()):
            own = recorder.is_own(author)
            if own and str(data.get("nonce")) not in recorder.sent_nonces:
                recorder.heat()   # the answer may come before the background thread has read the command
            elif not own and not recorder.warm():
                return   # the bot's own commands always count: their answers must not be taken for those of its presses
        elif not (recorder.warm() and _ANSWER_RE.match(content.strip())):
            return
        picked = {key: copy.deepcopy(data[key]) for key in _MESSAGE_KEYS if key in data}
        if isinstance(data.get("member"), dict):
            picked["member"] = {"nick": data["member"].get("nick")}
        recorder.put(self, event, picked)

    def _note_request(self, route, options):
        """What the app sends: its own commands and presses are not the player's. Gives a button press its marks."""
        path, method = getattr(route, "path", ""), getattr(route, "method", "")
        if method == "PUT" and "/reactions/" in path:
            self.recorder.app_reactions.append((self.user_id(), _id(route.channel_id), self.recorder.clock()))
            return None
        if method != "POST" or not (path == "/interactions" or path.endswith("/messages")):
            return None
        body = options.get("json")
        if body is None:
            for item in options.get("form") or ():
                if item.get("name") == "payload_json":
                    body = json.loads(item.get("data") or item.get("value") or "{}")
        if not isinstance(body, dict):
            return None
        if path != "/interactions":
            if body.get("nonce") is not None:
                self.recorder.note_sent(body["nonce"])
            self.recorder.sent_texts.append((self.user_id(), _id(route.channel_id), str(body.get("content") or ""), self.recorder.clock()))
            return None
        message, nonce = _id(body.get("message_id")), str(body.get("nonce") or "")
        if nonce:
            self.recorder.note_sent(nonce, message)
        custom_id = _dict(body.get("data")).get("custom_id")
        if not message or custom_id is None or body.get("type", 3) != 3:
            return None
        channel = _id(body.get("channel_id"))
        self.recorder.expect(message, channel)
        self.recorder.put(self, "PRESS_SENT", {"message": message, "channel": channel, "nonce": nonce, "custom_id": str(custom_id),
                                               "look": self._look(message)})
        return nonce, message, channel

    def _look(self, key):
        """The pressed message as it is now. Only taken hold of here; the background thread reads it."""
        raw = self.recorder.raw_cards.get(key)
        if raw is not None:
            return raw
        message = self._pressing
        if message is None or _id(getattr(message, "id", None)) != key or not hasattr(message, "components"):
            message = self._client()._connection._get_message(int(key))
        return _held(message) if message is not None else {}


def install(client, game_id, log, data=None):
    """Give ``client`` its seat (``client.button_record``) and switch it on when the settings say so."""
    client.button_record = Seat(client, game_id, log)
    client.button_record.switch(wanted(data))
    return client.button_record
