"""Distinguish player commands from app sends and track pending Mudae replies."""

import re
import threading
import time
from collections import OrderedDict

BUSY_SECONDS = 8.0
# How long a recorded app send waits for its own message to come back.
APP_SEND_MATCH_SECONDS = 20.0

TU = "tu"
ROLL = "roll"
RT = "rt"
GIVEK = "givek"
GIVESP = "givesp"
GIVE = "give"
OI = "oi"
OIC = "oic"
SPHERE_GAME = "sphere game"
DK = "dk"
DAILY = "daily"
US = "us"
MK = "mk"
SHOP = "shop"
SHOP_REFUND = "shop_refund"
ANSWER = "answer"
OTHER = "other"

ROLL_COMMANDS = ("w", "h", "m", "wx", "mx", "hx", "wa", "ha", "ma", "wg", "hg", "mg", "wb", "hb", "mb",
                 "rolls")
SPHERE_GAMES = ("oh", "oc", "oq", "ot")
ANSWERS = ("y", "n", "yes", "no", "cancel")
SPHERE_CHANGING = (GIVESP, OI, OIC, SPHERE_GAME, SHOP_REFUND)
KAKERA_CHANGING = (GIVEK,)

_MENTION_RE = re.compile(r"<@!?(\d+)>")
_MARRIED_RE = re.compile(r"^(?P<owner>.+?) and (?P<character>.+?) are now married\b", re.IGNORECASE)


def normalize(text):
    return " ".join(str(text or "").split()).casefold()


def classify_command(content, prefix="$", roll_command="", extra_tu_aliases=()):
    """Return (kind, word), or (None, "") for ordinary chat."""
    text = normalize(content)
    prefix = normalize(prefix) or "$"
    if text in ANSWERS or text == f"{prefix}exit":
        return ANSWER, text
    if not text.startswith(prefix):
        return None, ""
    body = text[len(prefix):].strip()
    if not body:
        return None, ""
    word = body.split(" ", 1)[0]
    if word == "exit":
        return ANSWER, "$exit"
    if word == "tu" or word in {normalize(alias) for alias in extra_tu_aliases if alias}:
        return TU, word
    if word in ROLL_COMMANDS or word == normalize(roll_command):
        return ROLL, word
    if word in SPHERE_GAMES:
        return SPHERE_GAME, word
    known = {
        "rt": RT, "givek": GIVEK, "givesp": GIVESP, "give": GIVE, "oi": OI, "oic": OIC,
        "dk": DK, "daily": DAILY, "us": US, "mk": MK,
        "shop": SHOP, "ouroshop": SHOP, "shoprefund": SHOP_REFUND, "ouroshoprefund": SHOP_REFUND,
    }
    return known.get(word, OTHER), word


def mentioned_ids(content):
    return [match.group(1) for match in _MENTION_RE.finditer(str(content or ""))]


def parse_marriage(text):
    """Return (owner, character) from "<owner> and <character> are now married", else None."""
    for line in str(text or "").splitlines():
        match = _MARRIED_RE.match(re.sub(r"[*_~`>]", "", line).strip())
        if match:
            return match.group("owner").strip(), match.group("character").strip()
    return None


class AppSendLedger:
    """Recognize gateway echoes by id, or by content while the send is in flight."""

    def __init__(self, *, monotonic=time.monotonic, limit=200):
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self._pending = OrderedDict()  # token -> (channel_id, text, at)
        self._ids = OrderedDict()      # message id -> at
        self._next = 0
        self._limit = max(10, int(limit))

    def expect(self, channel_id, content):
        with self._lock:
            self._next += 1
            token = self._next
            self._pending[token] = (channel_id, normalize(content), self._monotonic())
            while len(self._pending) > self._limit:
                self._pending.popitem(last=False)
            return token

    def _remember_id(self, message_id, now):
        if message_id is not None:
            self._ids[message_id] = now
            while len(self._ids) > self._limit:
                self._ids.popitem(last=False)

    def confirm(self, token, message_id):
        with self._lock:
            entry = self._pending.pop(token, None)
            self._remember_id(message_id, self._monotonic())
            return entry is not None

    def cancel(self, token):
        with self._lock:
            self._pending.pop(token, None)

    def is_app_message(self, message_id, channel_id, content):
        with self._lock:
            if message_id is not None and message_id in self._ids:
                return True
            now = self._monotonic()
            text = normalize(content)
            for token, (channel, expected, at) in list(self._pending.items()):
                if now - at > APP_SEND_MATCH_SECONDS:
                    self._pending.pop(token, None)
                    continue
                if channel == channel_id and expected == text:
                    # The gateway can deliver our own message before send() returns its id.
                    self._pending.pop(token, None)
                    self._remember_id(message_id, now)
                    return True
            return False


class ManualCommand:
    __slots__ = ("kind", "word", "channel_id", "message_id", "started", "replied", "content")

    def __init__(self, kind, word, channel_id, message_id, started, content=""):
        self.kind = kind
        self.word = word
        self.channel_id = channel_id
        self.message_id = message_id
        self.started = started
        self.replied = False
        self.content = content


class ManualCommandWatch:
    """Track the latest manual command for one account."""

    def __init__(self, *, monotonic=time.monotonic, busy_seconds=BUSY_SECONDS):
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self.busy_seconds = float(busy_seconds)
        self._current = None

    def begin(self, kind, word, channel_id, message_id, content=""):
        with self._lock:
            command = ManualCommand(kind, word, channel_id, message_id, self._monotonic(), content)
            self._current = command
            return command

    def current(self):
        with self._lock:
            command = self._current
            if command is None:
                return None
            if command.replied or self._monotonic() - command.started >= self.busy_seconds:
                self._current = None
                return None
            return command

    def busy_reason(self):
        command = self.current()
        if command is None:
            return None
        if command.kind == ANSWER:
            return "you answered the game bot yourself"
        return f"you are using ${command.word} by hand" if command.word else "you are typing a command"

    def on_bot_reply(self, channel_id):
        """Return the command answered in this channel, if still in flight."""
        with self._lock:
            command = self._current
            if command is None or command.channel_id != channel_id:
                return None
            self._current = None
            if self._monotonic() - command.started >= self.busy_seconds:
                return None
            command.replied = True
            return command


def saw_command_line(word, effect=""):
    text = f"saw your ${word}"
    if effect:
        text += f" - {effect}"
    return text.encode("ascii", "backslashreplace").decode("ascii")
