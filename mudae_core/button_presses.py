"""One line for every button press: who, on what, which button, and how it ended.

    press 7 by the bot at 12:00:04.183 on "Rem": button 2 [0.1] emoji="kakeraP" custom_id="…" message=… → accepted
    after 183 ms; the message: button 2 is greyed out; Mudae: ":kakeraP: me +402 ($k)"

``Presses`` belongs to ``button_record.Recorder`` and runs on its background
thread only. A press of the bot starts when its request leaves (``sent``); the
request's own end, Discord's interaction events and the game bot's messages are
matched to it, and its line is written once nothing more can be expected. No
line ever waits in front of a press: all of this happens after it.

The game bot's texts seldom say which press they answer. A refusal is given to a
press only when it is about that kind of button and one press alone can be meant;
otherwise its words stand there as «not sure which press».

A press by hand is only known by what follows it: a reply that names it, or a
win or a marriage of one of the accounts for which the bot pressed nothing.
"""

import re
import time
import unicodedata
import weakref
from collections import OrderedDict, namedtuple

from .kakera import normalize_kakera_interaction_emoji, parse_kakera_result
from .manual_commands import parse_marriage as _parse_marriage
from .message_parts import Field, as_dict, describe, id_text, parts_of, quote, redact_keep_ids, seconds_text, text_field
from .status import looks_like_tu_status_snapshot, status_message_addresses_identity

# After the answer a change or a word of the game bot still belongs to the press for this long; after such a sign, shorter.
SETTLE_SECONDS = 2.0
SIGN_SECONDS = 0.8
# The library itself waits 12 s for Discord's answer, counted from the end of the request.
ANSWER_SECONDS = 12.5
# A request may wait behind a rate limit.
REQUEST_SECONDS = 180.0
# A finished press still explains a late message for this long; a refusal, which says less about its press, for the shorter time.
LATE_SECONDS = 20.0
LATE_REFUSAL_SECONDS = 8.0
NAME_CHARS = 40
WORDS_CHARS = 200
CHANGES_SHOWN = 4
RECENT_MESSAGES = 80
# Which key of a message the parts with this first letter of a place come from.
_HOLDERS = {"c": "content", "e": "embeds", "x": "attachments"}

_REFUSED_RE = re.compile(
    r"\bcan'?t\b|\bcannot\b|\bcan not\b|not enough|n't have\b|do(?:es)? not have\b|not allowed|\balready\b|too late|must wait|have to wait"
    r"|\bmissing\b|invalid|not your\b|n't your\b|nao pode|nao tem\b|no puede|no tiene|suficiente|ne pouvez pas|ne peu[xt] pas"
    r"|n'avez pas|pas assez|\bdeja\b", re.IGNORECASE)
# What a button is for, and what a refusal is about.
KAKERA, CLAIM, SPHERES, ROLLS = "kakera", "claim", "spheres", "rolls"
_ABOUT = (
    (ROLLS, re.compile(r"\b(?:roulette|roleta|ruleta)\b[^\n]{0,30}\blimit", re.IGNORECASE)),
    (KAKERA, re.compile(r"\b(?:react|reagir|reaccionar)\b", re.IGNORECASE)),
    (CLAIM, re.compile(r"\bclaim|\bmarr(?:y|ied)\b|\bcasar|\breclam|\bmarier\b", re.IGNORECASE)),
    (SPHERES, re.compile(r":sp(?:[A-Z]2?|\d+)?:|\bspheres?\b|\besferas?\b|\benough\b|\bmissing\b|\bneed\b|\bsuficiente|\bassez\b", re.IGNORECASE)),
)
_SPHERE_EMOJI_RE = re.compile(r"sp(?:[A-Z0-9]|$)")
_EMOJI_RE = re.compile(r"<a?:([A-Za-z0-9_~]+):\d+>")
_MARKS_RE = re.compile(r"[*`]+|~~|__|^\s*(?:-#|#{1,3})\s+", re.MULTILINE)
# What the library keeps of a message and the gateway's own data have in common.
_COMPARED = ("label", "emoji", "style", "text", "title", "description", "author", "footer", "image", "thumbnail", "color", "name", "value")


def raw_state(content, embeds, components, edited_at=None):
    """A message of the library as raw data again: only what is compared and named here."""
    def button(item):
        emoji, style = getattr(item, "emoji", None), getattr(item, "style", None)
        style = getattr(style, "value", style)
        data = {"type": 2 if style is not None else 3, "custom_id": getattr(item, "custom_id", None), "label": getattr(item, "label", None),
                "disabled": bool(getattr(item, "disabled", False)), "style": style}
        if emoji is not None:
            data["emoji"] = {"name": getattr(emoji, "name", None) or str(emoji), "id": getattr(emoji, "id", None)}
        return data

    return {"content": content, "edited_timestamp": edited_at.isoformat(timespec="microseconds") if edited_at else None,
            "embeds": [embed.to_dict() for embed in embeds or () if hasattr(embed, "to_dict")],
            "components": [{"type": 1, "components": [button(item) for item in getattr(row, "children", None) or ()]}
                           for row in components or ()]}


def clean_text(value, room=0):
    """A text of the game bot without its markdown, on one line, safe to log; cut after ``room`` characters."""
    text = _MARKS_RE.sub("", _EMOJI_RE.sub(r":\1: ", redact_keep_ids(value or "")))
    text = " ".join(text.split())
    return text[:room - 1].rstrip() + "…" if room and len(text) > room else text


def name_of(parts):
    """The short name of a card: its character, its title, or the first words of its text."""
    for place, key in (("e0", "author"), ("e0", "title")):
        for part in parts:
            if part.place == place and part.text(key):
                return clean_text(part.text(key), NAME_CHARS)
    for part in parts:
        for key in ("text", "description"):
            words = clean_text(part.text(key).strip().split("\n", 1)[0], NAME_CHARS)
            if words:
                return words
    return ""


def _step(key, old, new):
    old, new = old or "", new or ""
    if key in ("style", "color"):
        return "{} {} → {}".format(key, old or "nothing", new or "nothing")
    start = 0
    if max(len(old), len(new)) > NAME_CHARS:   # show the place where they part, not the same beginning twice
        while start < min(len(old), len(new)) and old[start] == new[start]:
            start += 1
        start = max(0, start - 12)
    cut = [("…" if start else "") + text[start:start + NAME_CHARS] + ("…" if len(text) > start + NAME_CHARS else "") for text in (old, new)]
    return "{} {} → {}".format(key, *(quote(text) if text else "nothing" for text in cut))


def short_changes(before, after, custom_id=""):
    """What is different on a message, in a few words each; the pressed button first."""
    old = {part.place: part for part in before}
    new = {part.place: part for part in after}
    first, buttons, texts = [], [], []
    if any(part.name == "button" for part in before) and not any(part.name == "button" for part in after):
        first.append("its buttons are gone")
        old = {place: part for place, part in old.items() if part.name not in ("button", "row")}
    for place in list(old) + [place for place in new if place not in old]:
        a, b = old.get(place), new.get(place)
        if a is None or b is None or a.name != b.name:
            if (a or b).name in ("button", "text", "embed", "field"):
                (buttons if (a or b).name == "button" else texts).append("{} {}".format((a or b).title, "taken away" if b is None else "added" if a is None else "replaced"))
            continue
        steps = [_step("" if key == a.name else key, a.text(key), b.text(key)).strip() for key in _COMPARED if a.text(key) != b.text(key)]
        if a.name == "button":
            if a.usable != b.usable:
                steps.append("can be pressed again" if b.usable else "is greyed out")
            if steps:
                (first if custom_id and custom_id in (a.text("custom_id"), b.text("custom_id")) else buttons).append(
                    "button {} {}".format(a.number, ", ".join(steps)))
        elif steps:
            texts.append("{}{}".format("" if a.name == "embed" else a.title + " ", ", ".join(steps)))
    if len(buttons) > 3:
        buttons = ["{} {}buttons changed".format(len(buttons), "other " if first else "")]
    return first + texts + buttons if first else buttons + texts


def _plain(text):
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.replace("’", "'")) if not unicodedata.combining(ch))


def says_no(text):
    """Do these words of the game bot sound like a refusal?"""
    return bool(_REFUSED_RE.search(_plain(text)))


def about(text):
    """What the game bot talks about, or "". ``ROLLS``: that no roll is left, which answers no button."""
    plain = _plain(text)
    subjects = [name for name, pattern in _ABOUT if pattern.search(plain)]
    if KAKERA in subjects and CLAIM in subjects or not says_no(text) and (KAKERA in subjects or CLAIM in subjects):
        return ""   # the lines of a short $tu
    return next(iter(subjects), "")


# What the game bot said after a press. ``kind``: WON (a win or a marriage), REFUSED, SAID (a plain answer to it),
# UNSURE (it may be the answer to another one); ``to``: the numbers of the presses it may mean.
WON, REFUSED, SAID, UNSURE = "won", "refused", "said", "unsure"
Words = namedtuple("Words", "text private at kind to", defaults=("",))


def _whom(words):
    return (", only to you" if words.private else "") + (" (not sure which press{})".format(words.to) if words.kind == UNSURE else "")


def _span(value):
    return "{:.0f} ms".format(value * 1000) if value < 1 else seconds_text(value)


class Press:
    def __init__(self, number, seat, at, wall, bot=True):
        self.number = number
        self.seat = weakref.ref(seat)
        self.user = seat.user_id()
        self.bot = bot
        self.at = at
        self.wall = wall
        self.until = at + REQUEST_SECONDS
        self.message = self.channel = self.nonce = self.custom_id = self.interaction = self.name = ""
        self.card = None          # its number, when the recorder follows the message
        self.button = None
        self.why = ""             # by hand: how it is known
        self.parts = []           # the message as it was before
        self.edited = ""          # and when it was edited last
        self.changed = []
        self.moved = False
        self.deleted = None
        self.taken = None         # when Discord took the request
        self.end = self.answered = None   # what became of it, and when
        self.words = []
        self.closed = None        # when its line was written

    @property
    def title(self):
        return "press {} by {}".format(self.number, "the bot" if self.bot else "hand")

    @property
    def won(self):
        return any(words.kind == WON for words in self.words)

    @property
    def over(self):
        """The game bot has told what became of it: another text answers something else."""
        return any(words.kind != UNSURE for words in self.words)

    @property
    def on_roll(self):
        return any(part.name == "embed" and part.text("image") for part in self.parts)

    @property
    def kind(self):
        """What its button is for, "" when the button is not known."""
        if self.button is None:
            return ""
        emoji = self.button.text("emoji")
        if emoji.casefold().startswith("kakera"):
            return KAKERA
        if _SPHERE_EMOJI_RE.match(emoji):
            return SPHERES
        return CLAIM if self.on_roll and not self.button.text("emoji_id") else "other"   # a list's arrows are the server's own emoji

    def look(self, parts):
        self.parts = parts
        self.name = name_of(parts) or self.name
        self.button = next((part for part in parts if part.name == "button" and self.custom_id and part.text("custom_id") == self.custom_id), None)

    def sign(self, at):
        """Something of the game bot came: the rest follows at once or not at all."""
        if self.answered is not None or not self.bot:
            self.until = max(at, self.answered or at) + SIGN_SECONDS

    def line(self, at):
        target = "card {} ".format(self.card) if self.card else ""
        target = (target + quote(self.name)) if self.name else target.strip() or "a message"
        button = describe(self.button) if self.button else "a button" + (" custom_id=" + text_field("custom_id", self.custom_id).shown if self.custom_id else "")
        when = time.strftime("%H:%M:%S", time.localtime(self.wall)) + ".{:03d}".format(int(self.wall % 1 * 1000))
        return "{} at {} on {}: {}{} → {}".format(self.title + self.why, when, target, button,
                                                  " message=" + self.message if self.message else "", "; ".join(self.result(at)))

    def result(self, at):
        said = ["Mudae{}: {}".format(_whom(words), quote(words.text)) for words in self.words]
        no = next((index for index, words in enumerate(self.words) if words.kind == REFUSED), None)
        out = []
        if self.end:
            out.append(self.end)
        elif self.answered is not None:
            out.append("accepted after " + _span(self.answered - self.at))
        elif self.bot:
            out.append("no answer from Discord in {}{}".format(seconds_text(at - self.at),
                                                               "" if self.taken is None else "; it took the request after " + _span(self.taken - self.at)))
        if no is not None:
            words = self.words[no]
            out.insert(0, "refused after {}: {}".format(_span(words.at - self.at), quote(words.text)) if self.bot else "refused: " + quote(words.text))
            del said[no]
            if self.end is None and self.answered is not None:
                out[1] = "Discord " + out[1]
        if self.moved and self.card:
            out.append("the changes are written at card {}".format(self.card))
        elif self.changed:
            more = len(self.changed) - CHANGES_SHOWN
            out.append("the message: " + ", ".join(self.changed[:CHANGES_SHOWN]) + (" and {} more".format(more) if more > 0 else ""))
        if self.deleted is not None:
            out.append("the message was deleted" + (" {} after it".format(_span(self.deleted - self.at)) if self.bot else ""))
        if self.bot and self.answered is not None and self.end is None and not (self.words or self.moved or self.deleted):
            out.append("nothing seen after it")
        return out + said


def parse_marriage(text):
    """(owner, character) of a "... are now married" line, without the heart that leads it."""
    return _parse_marriage(re.sub(r"^[^\w\n*]+\s+", "", str(text or ""), flags=re.MULTILINE))


class Presses:
    def __init__(self, recorder):
        self.recorder = recorder
        self.open = []
        self.closed = []                   # finished ones that may still explain what comes late
        self.read = OrderedDict()          # message id -> whether a press explained it: two accounts see one message
        self.number = 0

    # ---- time

    def next_due(self):
        return min((press.until for press in self.open), default=None)

    def due(self, at):
        for press in [press for press in self.open if at >= press.until]:
            self.finish(press, at)
        self.closed = [press for press in self.closed if at - press.closed <= LATE_SECONDS]

    def end_all(self, at, seat=None):
        for press in [press for press in self.open if seat is None or press.seat() is seat]:
            press.end = press.end or (None if press.answered is not None else "the recording ended before the answer")
            self.finish(press, at)

    def finish(self, press, at):
        self.open.remove(press)
        press.closed = at
        self.closed.append(press)
        try:
            line = press.line(at)
        except Exception as error:   # an odd message costs its own line only
            line = "{}: could not be written ({})".format(press.title, error.__class__.__name__)
        self.write(press, line)

    def write(self, press, line):
        seat = press.seat() or next(iter(self.recorder.seats()), None)
        if seat is not None:
            self.recorder.say(seat, ["buttons " + line], bot=press.bot)

    def _new(self, seat, at, bot=True):
        self.number += 1
        press = Press(self.number, seat, at, self.recorder.wall() - (self.recorder.clock() - at), bot)
        self.open.append(press)
        return press

    # ---- the bot's own presses

    def sent(self, seat, data, state, card, at):
        for other in [other for other in self.open if other.bot and other.message == data["message"] and other.user == seat.user_id()
                      and (other.answered is not None or other.moved)]:
            self.finish(other, at)   # what comes now belongs to the next one
        press = self._new(seat, at)
        press.message, press.channel, press.custom_id, press.nonce = data["message"], data["channel"], data["custom_id"], data["nonce"]
        press.card = card.number if card else None
        press.edited = card.edited if card else str(state.get("edited_timestamp") or "")
        press.look(card.parts if card else parts_of(state))
        return press

    def _find(self, nonce="", interaction=""):
        for press in reversed(self.closed + self.open):
            if press.bot and (nonce and press.nonce == nonce or interaction and press.interaction == interaction):
                return press
        return None

    def request_done(self, nonce, error, at):
        """The request itself came back; ``error`` is "" when Discord took it."""
        press = self._find(nonce)
        if press is None or press.closed is not None:
            return
        if error:
            press.end = "failed after {}: {}".format(_span(at - press.at), error)
            self.finish(press, at)
            return
        press.taken = at
        if press.answered is None:
            press.until = at + ANSWER_SECONDS

    def heard(self, event, data, at):
        """An interaction event of the bot's own press."""
        key = id_text(data)
        press = self._find(str(data.get("nonce") or ""), key)
        if press is None:
            return
        press.interaction = press.interaction or key
        if event == "INTERACTION_CREATE":
            return
        end = None
        if event == "INTERACTION_MODAL_CREATE":
            end = "opened a window to fill in after {}: {}".format(_span(at - press.at), quote(clean_text(data.get("title"), NAME_CHARS)))
        elif event != "INTERACTION_SUCCESS":
            more = [Field(name, quote(redact_keep_ids(data[name]))[1:-1]) for name in ("reason_code", "error_code", "message") if data.get(name) not in (None, "")]
            end = "failed after {}: Discord says so{}".format(_span(at - press.at), "".join(" {}={}".format(field.key, field.shown) for field in more))
        if press.closed is not None:
            if press.answered is None:
                press.answered = at
                self.write(press, "{}: Discord answered after all: {}".format(press.title, end or "accepted after " + _span(at - press.at)))
            return
        press.answered, press.end = at, end
        press.until = at + (SIGN_SECONDS if press.over or press.moved else SETTLE_SECONDS)

    # ---- what the game bot did

    def message_changed(self, data, at):
        """True when the bot itself pressed on this message, so its change is no card of the player."""
        key, edited = id_text(data), str(data.get("edited_timestamp") or "")
        for press in [press for press in self.open if press.message == key]:
            if edited and press.edited and edited < press.edited:
                continue   # another account is late with an older state
            press.edited = edited or press.edited
            # An update may name only what changed.
            parts = parts_of(data) + [part for part in press.parts if _HOLDERS.get(part.place[0], "components") not in data]
            found = short_changes(press.parts, parts, press.custom_id)
            if found:
                press.changed += [text for text in found if text not in press.changed]
                press.parts, press.moved = parts, True
                press.sign(at)
        return any(press.bot and press.message == key for press in self.open + self.closed)

    def message_deleted(self, key, at):
        for press in [press for press in self.open if press.message == key and press.deleted is None]:
            press.deleted = at
            press.sign(at)

    def message_came(self, seat, data, at):
        """A new message of the game bot. True when it certainly answers a press, so it is no card of its own."""
        key = id_text(data)
        if key in self.read:
            return self.read[key]
        self.read[key] = sure = self._words(seat, data, at)
        while len(self.read) > 200:
            self.read.popitem(last=False)
        return sure

    def _words(self, seat, data, at):
        text = str(data.get("content") or "")
        used = as_dict(data.get("interaction_metadata")) or as_dict(data.get("interaction"))
        user = id_text(used.get("user")) or id_text(used.get("user_id"))
        if user and not self.recorder.is_own(user):
            return False
        channel, guild = id_text(data.get("channel_id")), id_text(data.get("guild_id"))
        private = bool((data.get("flags") if isinstance(data.get("flags"), int) else 0) & 1 << 6)
        said = clean_text(text or name_of(parts_of(data)), WORDS_CHARS) or "(no text, message={})".format(id_text(data))
        linked = Words(said, private, at, REFUSED if says_no(said) else SAID)
        press = self._find(interaction=id_text(used)) if used else None
        if press is not None:
            self._tell(press, linked)
            return True
        if user:
            target = id_text(used.get("interacted_message_id"))
            built = bool(data.get("embeds") or data.get("components"))
            if not target or built or target in self.recorder.cards:
                return False
            # Another account may have it before the pressing one has heard of its interaction.
            press = next((press for press in self.open if press.bot and press.user == user and press.message == target and not press.interaction), None)
            owner = next((other for other in self.recorder.seats() if other.user_id() == user), seat)
            self._tell(press or self._by_hand(owner, channel, at, target), linked)
            return True
        for owner in self.recorder.seats():
            names = {name for name in owner.names(guild) if name}
            won, married = parse_kakera_result(text, names), parse_marriage(text)
            if won is None and not (married and married[0].casefold() in {name.casefold() for name in names}):
                married = None
            if won is not None or married:
                press = self._pressed_by(owner, channel, won.emoji_name if won else "", "" if won else married[1], at)
                if press is None and self.recorder.reacted_by_app(owner.user_id(), channel, at - LATE_SECONDS):
                    return True
                if press is None:
                    press = self._guess_by_hand(owner, channel, at, "" if won else married[1], won.emoji_name if won else "")
                self._tell(press, Words(said, private, at, WON))
                return True
            if text and status_message_addresses_identity(text, names, owner.user_id()) and not looks_like_tu_status_snapshot(text):
                return self._names_account(owner, channel, data, Words(said, private, at, UNSURE))
        return False

    def _names_account(self, owner, channel, data, words):
        """A text for this account that does not say what it answers. True when it can only be about a press of the bot."""
        text, at, user = clean_text(data.get("content")), words.at, owner.user_id()
        subject = about(text)
        exact = subject in (KAKERA, CLAIM)   # said about such a button, or by a command that tells the times
        asked = self.recorder.awaits(user, channel, text, at, exact)
        if subject == ROLLS or asked and not exact:
            return False
        reply = id_text(as_dict(data.get("message_reference")).get("message_id"))
        followed = self.recorder.follows(channel)

        def fits(press):
            return (press.bot and press.user == user and press.channel == channel and not press.over and (not reply or reply == press.message)
                    and (not exact or press.kind in (subject, "")) and not (subject == SPHERES and followed and press.on_roll))
        waiting = [press for press in self.open if fits(press)]
        late = [press for press in self.closed if at - press.closed <= LATE_REFUSAL_SECONDS and press.kind and fits(press)] if exact else []
        found = late + waiting
        bots = (bool(found and subject) and all(press.kind == subject for press in found) and not (subject == SPHERES and followed)
                and not asked and not self.recorder.pressed_by_hand(at))
        if bots and len(found) == 1:
            words = words._replace(kind=REFUSED if says_no(text) else SAID)
        elif len(found) > 1:
            words = words._replace(to=": " + " or ".join(str(press.number) for press in found))
        for press in waiting or late:
            self._tell(press, words)
        return bots

    def _pressed_by(self, owner, channel, emoji, name, at):
        """The bot's press that a win with this emoji, or the marriage with this character, belongs to."""
        mine = [press for press in self.open + self.closed[::-1] if press.bot and press.user == owner.user_id() and press.channel == channel]
        if name:
            wanted = clean_text(name, NAME_CHARS).casefold()
            found = [press for press in mine if press.name.casefold() in ("", wanted)]
        else:
            wanted = _plain_emoji(emoji)
            found = [press for press in mine if press.button is None or _plain_emoji(press.button.text("emoji")) == wanted]
        waiting = [press for press in found if not press.over]
        if not waiting and not name:   # Mudae may name another colour than the one pressed
            waiting = [press for press in mine if press.closed is None and not press.over and press.kind == KAKERA]
        # One said to be refused is likelier than a press by hand, and one press may be answered in two messages.
        return next(iter(waiting or [press for press in found if not press.won or at - press.words[-1].at <= SETTLE_SECONDS]), None)

    def _tell(self, press, words):
        press.words.append(words)
        if press.closed is not None:
            self.write(press, "{}: {} after it Mudae said{}: {}".format(press.title, _span(words.at - press.at), _whom(words), quote(words.text)))
        elif words.kind != UNSURE:   # after an unsure one its own answer may still come
            press.sign(words.at)

    # ---- presses by hand

    def _by_hand(self, owner, channel, at, message, state=None):
        press = next((press for press in self.open if not press.bot and press.message == message and press.user == owner.user_id()), None) if message else None
        if press is None:
            press = self._new(owner, at, bot=False)
            press.message, press.channel, press.until = message, channel, at + SETTLE_SECONDS
            press.look(parts_of(state if state is not None else owner.known_message(message)))
            usable = [part for part in press.parts if part.usable]
            if len(usable) == 1:
                press.custom_id, press.button = usable[0].text("custom_id"), usable[0]
            if message:
                self.recorder.expect(message, channel, at)
        return press

    def _guess_by_hand(self, owner, channel, at, name, emoji):
        """The newest card here that has this name, or a button with this emoji; the bot pressed nothing on it."""
        for key, state in owner.recent_messages(channel, RECENT_MESSAGES):
            parts = parts_of(state)
            buttons = [part for part in parts if part.name == "button"]
            if emoji:
                buttons = [part for part in buttons if _plain_emoji(part.text("emoji")) == _plain_emoji(emoji)]
            if buttons and (not name or name_of(parts).casefold() == clean_text(name, NAME_CHARS).casefold()):
                press = self._by_hand(owner, channel, at, key, state)
                if press.button is None and (emoji or len(buttons) == 1):
                    press.custom_id, press.button = buttons[0].text("custom_id"), buttons[0]
                break
        else:
            press = self._by_hand(owner, channel, at, "", {})
            press.name = clean_text(name, NAME_CHARS)
        press.why = " (likely: the bot pressed nothing for this)"
        return press


def _plain_emoji(name):
    return normalize_kakera_interaction_emoji(name)
