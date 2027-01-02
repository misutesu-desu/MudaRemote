"""Messages built from the newer Discord components: read them raw, press one button once.

The game bot sends some cards as a container of sections (a text with its own
button beside it) instead of an embed with rows of buttons. discord.py-self
knows neither part: such a message arrives with empty ``components`` and
``content``. So the raw message is read here, from the gateway event as it
comes in (the only way for a private reply) or with one GET, and a button is
pressed through the library's own interaction call with the raw ``custom_id``.
"""

import re
from collections import OrderedDict
from dataclasses import dataclass
from types import SimpleNamespace
from typing import List, Optional, Tuple

ACTION_ROW, BUTTON, SECTION, TEXT, CONTAINER = 1, 2, 9, 10, 17
FLAG_EPHEMERAL = 1 << 6
FLAG_COMPONENTS_V2 = 1 << 15
LINK_STYLE = 5
KEPT_RAW_MESSAGES = 30


@dataclass(frozen=True)
class Button:
    custom_id: str = ""
    label: str = ""
    emoji: str = ""
    disabled: bool = False


@dataclass(frozen=True)
class Row:
    """One text with the button that belongs to it (None: a text alone)."""

    text: str
    button: Optional[Button] = None


def _button(raw) -> Button:
    emoji = raw.get("emoji") or {}
    pressable = bool(raw.get("custom_id")) and raw.get("style") != LINK_STYLE
    return Button(custom_id=str(raw.get("custom_id") or ""), label=str(raw.get("label") or ""),
                  emoji=str(emoji.get("name") or ""), disabled=bool(raw.get("disabled")) or not pressable)


def _walk(components, rows, loose):
    for item in components or ():
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == TEXT:
            rows.append(Row(str(item.get("content") or "")))
        elif kind == SECTION:
            text = "\n".join(str(part.get("content") or "") for part in item.get("components") or ()
                             if isinstance(part, dict) and part.get("type") == TEXT)
            accessory = item.get("accessory") or {}
            rows.append(Row(text, _button(accessory) if accessory.get("type") == BUTTON else None))
        elif kind == ACTION_ROW:
            buttons = [_button(part) for part in item.get("components") or ()
                       if isinstance(part, dict) and part.get("type") == BUTTON]
            if len(buttons) == 1 and rows and rows[-1].button is None:
                rows[-1] = Row(rows[-1].text, buttons[0])
            else:
                loose.extend(buttons)
        else:
            _walk(item.get("components"), rows, loose)


def component_rows(data) -> Tuple[Tuple[Row, ...], Tuple[Button, ...]]:
    """The message's texts in order, each with its own button, and the buttons that belong to none."""
    rows: List[Row] = []
    loose: List[Button] = []
    _walk((data or {}).get("components"), rows, loose)
    return tuple(rows), tuple(loose)


def has_buttons(data) -> bool:
    rows, loose = component_rows(data)
    return bool(loose) or any(row.button is not None for row in rows)


def embed_text(data) -> str:
    parts = []
    for embed in (data or {}).get("embeds") or ():
        if not isinstance(embed, dict):
            continue
        parts += [(embed.get("author") or {}).get("name"), embed.get("title"), embed.get("description")]
        for item in embed.get("fields") or ():
            parts += [item.get("name"), item.get("value")]
        parts.append((embed.get("footer") or {}).get("text"))
    return "\n".join(str(part) for part in parts if part)


def message_text(data) -> str:
    """Everything a person reads in the message: content, embeds and component texts."""
    rows, _loose = component_rows(data)
    parts = [str((data or {}).get("content") or ""), embed_text(data)] + [row.text for row in rows]
    return "\n".join(part for part in parts if part)


def flags_of(data) -> int:
    try:
        return int((data or {}).get("flags") or 0)
    except (TypeError, ValueError):
        return 0


def is_ephemeral(data) -> bool:
    return bool(flags_of(data) & FLAG_EPHEMERAL)


def is_components_v2(data) -> bool:
    return bool(flags_of(data) & FLAG_COMPONENTS_V2)


def reference_id(data) -> Optional[int]:
    return _number(((data or {}).get("message_reference") or {}).get("message_id"))


def caller_id(data) -> Optional[str]:
    """The user whose slash command or button press this message answers."""
    for key in ("interaction_metadata", "interaction"):
        user = ((data or {}).get(key) or {}).get("user") or {}
        if user.get("id"):
            return str(user["id"])
    return None


_OPENED_BY_RE = re.compile(r"(?P<command>\d{17,20})p\d{17,20}p\d+")


def command_id(data) -> Optional[int]:
    """The command message that opened a card: the game bot starts every ``custom_id`` with it."""
    rows, loose = component_rows(data)
    buttons = [row.button for row in rows if row.button is not None] + list(loose)
    found = [_OPENED_BY_RE.fullmatch(button.custom_id) for button in buttons if button.custom_id]
    commands = {match.group("command") if match else None for match in found}
    return int(commands.pop()) if len(commands) == 1 and None not in commands else None


def _number(value) -> Optional[int]:
    text = str(value or "")
    return int(text) if text.isdigit() else None


def outline(data, limit=900) -> str:
    """The build of a message that was not understood, for the log: types and texts, no ids."""
    def part(item):
        if not isinstance(item, dict):
            return "?"
        kind = item.get("type")
        if kind == TEXT:
            return "text «{}»".format(re.sub(r"\d{15,}", "…", str(item.get("content") or ""))[:120])
        if kind == BUTTON:
            shown = _button(item)
            return "button «{}{}»{}".format(shown.emoji and shown.emoji + " ", shown.label, " off" if shown.disabled else "")
        inner = [part(child) for child in item.get("components") or ()]
        if item.get("accessory"):
            inner.append(part(item["accessory"]))
        return "{}[{}]".format(kind, ", ".join(inner))
    text = "; ".join(part(item) for item in (data or {}).get("components") or ()) or "no components"
    return text[:limit]


# ---------------------------------------------------------------------------
# Raw messages
# ---------------------------------------------------------------------------

class RawMessages:
    """The last raw messages of one author, kept as the gateway delivers them.

    ``attach`` puts a reader in front of the library's own handler of new
    messages; the handler gets the same event unchanged, whatever happens here.
    """

    def __init__(self, author_id, keep=KEPT_RAW_MESSAGES):
        self.author_id = str(author_id)
        self.keep = keep
        self._kept = OrderedDict()

    def attach(self, client) -> bool:
        parsers = getattr(getattr(client, "_connection", None), "parsers", None)
        original = parsers.get("MESSAGE_CREATE") if isinstance(parsers, dict) else None
        if original is None or getattr(original, "_raw_messages", None) is self:
            return original is not None

        def handler(data):
            try:
                self.remember(data)
            except Exception:
                pass
            return original(data)

        handler._raw_messages = self
        parsers["MESSAGE_CREATE"] = handler
        return True

    def remember(self, data):
        if str((data.get("author") or {}).get("id")) != self.author_id:
            return
        # Only what the library cannot show by itself; ordinary rolls are not kept.
        if not (is_components_v2(data) or is_ephemeral(data)):
            return
        self._kept[str(data.get("id"))] = data
        while len(self._kept) > self.keep:
            self._kept.popitem(last=False)

    def get(self, message_id):
        return self._kept.get(str(message_id))


def raw_of(message) -> dict:
    """The raw form of an ordinary message, put together from what the library knows of it."""
    def button(item):
        style = getattr(item, "style", None)
        return {"type": BUTTON, "custom_id": getattr(item, "custom_id", None), "label": getattr(item, "label", None),
                "emoji": {"name": getattr(getattr(item, "emoji", None), "name", None)},
                "disabled": bool(getattr(item, "disabled", False)), "style": getattr(style, "value", style)}

    author, reference = getattr(message, "author", None), getattr(message, "reference", None)
    caller = getattr(getattr(message, "interaction", None), "user", None)
    data = {
        "id": str(getattr(message, "id", "")),
        "channel_id": str(getattr(getattr(message, "channel", None), "id", "")),
        "author": {"id": str(getattr(author, "id", ""))},
        "application_id": getattr(message, "application_id", None),
        "flags": getattr(getattr(message, "flags", None), "value", 0),
        "content": str(getattr(message, "content", "") or ""),
        "embeds": [embed.to_dict() for embed in getattr(message, "embeds", None) or () if hasattr(embed, "to_dict")],
        "components": [{"type": ACTION_ROW, "components": [button(item) for item in getattr(row, "children", None) or ()]}
                       for row in getattr(message, "components", None) or ()],
        "mentions": [{"id": str(getattr(user, "id", ""))} for user in getattr(message, "mentions", None) or ()],
    }
    if getattr(reference, "message_id", None):
        data["message_reference"] = {"message_id": str(reference.message_id)}
    if getattr(caller, "id", None):
        data["interaction"] = {"user": {"id": str(caller.id)}}
    return data


async def fetch_raw(client, channel_id, message_id):
    """One GET of a message as Discord stores it, or None (a private reply cannot be read this way)."""
    try:
        data = await client.http.get_message(channel_id, message_id)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# One press
# ---------------------------------------------------------------------------

class SecondSendRefused(Exception):
    """The library wanted to send the same press again; whether the first one arrived is not known."""


class _FirstTryOnly:
    """Stands in the library's list of files, which it rewinds before every try with the try's number."""

    def reset(self, *, seek=0, **_unused):
        if seek:
            raise SecondSendRefused("the press is never sent twice")


class _OneTryHTTP:
    """The library's HTTP client for one press: same request, no silent repeat.

    On a server error, a time-out or a lost connection the library sends the
    same request up to five times. A press that spends something may already
    have arrived the first time.
    """

    def __init__(self, http):
        self._http = http

    def interact(self, *args, **kwargs):
        return type(self._http).interact(self, *args, **kwargs)

    def request(self, route, *, files=None, form=None, **kwargs):
        return self._http.request(route, files=[_FirstTryOnly()], form=None, **kwargs)

    def __getattr__(self, name):
        return getattr(self._http, name)


class RawButtonPress:
    """``click()`` presses one button of a raw message exactly once."""

    def __init__(self, client, channel, data, custom_id):
        self.client = client
        self.channel = channel
        self.data = data
        self.custom_id = custom_id

    def _message(self):
        author_id = (self.data.get("author") or {}).get("id")
        return SimpleNamespace(
            _state=self.client._connection, id=_number(self.data.get("id")), flags=SimpleNamespace(value=flags_of(self.data)),
            application_id=_number(self.data.get("application_id")), author=SimpleNamespace(id=_number(author_id)),
            guild=getattr(self.channel, "guild", None))

    async def click(self):
        from discord import InteractionType, utils
        from discord.interactions import _wrapped_interaction

        state = self.client._connection
        once = SimpleNamespace(_interaction_cache=state._interaction_cache, client=state.client,
                               http=_OneTryHTTP(state.http))
        return await _wrapped_interaction(
            once, utils._generate_nonce(), InteractionType.component, None, self.channel,
            {"component_type": BUTTON, "custom_id": self.custom_id}, message=self._message())
