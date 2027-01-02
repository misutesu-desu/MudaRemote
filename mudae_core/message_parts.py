"""A raw Discord message as a flat list of parts, and what changed between two of them.

discord.py-self does not read Discord's newer message kind (components v2:
containers, sections with a button beside the text), so this works on the
gateway's own dictionaries. Every part has a *place*::

    0.2.a    in the message's first part, its third part, that part's accessory
    0.4.o1   the second option of a menu
    e0.f2    the third field of the first embed
    c        the message's plain text          x0   the first attachment

``rows`` turns parts into text that is made for reading and still exact: each
text is a JSON string (``json.loads`` gives it back), and a text too long for
one line goes on as ``text.1/3=… text.2/3=…``.

Pure logic: no Discord, no logging. Broken payloads give fewer parts, never an error.
"""

import base64
import json
import re
from collections import OrderedDict

MAX_PARTS = 400
MAX_DEPTH = 10

COMPONENT_NAMES = {
    1: "row", 2: "button", 3: "menu", 4: "text input", 5: "user menu", 6: "role menu", 7: "mention menu",
    8: "channel menu", 9: "section", 10: "text", 11: "picture", 12: "gallery", 13: "file", 14: "separator",
    17: "container", 18: "label", 19: "file upload",
}
BUTTON_STYLES = {1: "blue", 2: "grey", 3: "green", 4: "red", 5: "link", 6: "premium"}
FLAG_NAMES = ((6, "only you can see it"), (7, "still loading"), (15, "components v2"))

# These come first and in this order; whatever else a part holds follows by name.
_ORDER = ("style", "label", "emoji", "custom_id", "disabled", "url", "title", "name", "value", "content", "description",
          "placeholder", "min_values", "max_values", "required", "default", "inline", "accent_color", "color",
          "media", "file", "divider", "spacing", "spoiler")
_CHILDREN = ("components", "accessory", "component", "items", "options")
_SECRET_KEY_RE = re.compile(r"token|secret|password|auth|session|mail|phone", re.IGNORECASE)
_RENAMED = {"content": "text", "accent_color": "accent"}
_DIVIDER_RE = re.compile(r"(?<= )\|(?= )")
_CDN_RE = re.compile(r"^(https://(?:cdn\.discordapp\.com|media\.discordapp\.net|images-ext-\d+\.discordapp\.net)/[^?]*)\?.*$")


# Discord tokens: three dot-separated URL-safe parts (also the older mfa. form).
_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:mfa\.[A-Za-z0-9_-]{20,}|[A-Za-z0-9_-]{18,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,})(?![A-Za-z0-9_-])"
)
_MAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
_WEBHOOK_RE = re.compile(r"(/api/webhooks/\d+/)[A-Za-z0-9_-]+")
TOKEN_REMOVED = "[token removed]"
MAIL_REMOVED = "[mail removed]"


def _is_token(text) -> bool:
    """A Discord token starts with its account's id in base64; a button's id with two dots does not."""
    if text.startswith("mfa."):
        return True
    head = text.split(".", 1)[0]
    try:
        return base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)).isdigit()
    except ValueError:
        return False


def redact_keep_ids(text) -> str:
    """Remove tokens, webhook keys and mail addresses only. Safe to run twice."""
    clean = str(text if text is not None else "")
    clean = _TOKEN_RE.sub(lambda m: TOKEN_REMOVED if _is_token(m.group(0)) else m.group(0), clean)
    clean = _WEBHOOK_RE.sub(lambda m: m.group(1) + TOKEN_REMOVED, clean)
    return _MAIL_RE.sub(MAIL_REMOVED, clean)


def id_text(value):
    """An id as text, or "" (also for a missing or broken holder)."""
    if isinstance(value, dict):
        value = value.get("id")
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    return value if isinstance(value, list) else []


def seconds_text(value):
    value = max(0.0, value)
    return "{:.1f} s".format(value) if value < 90 else "{} min {:02d} s".format(int(value) // 60, int(value) % 60)


class Field:
    """``shown`` is what a line prints; ``text`` is set when it is a quoted text that may go over several lines."""
    __slots__ = ("key", "shown", "text")

    def __init__(self, key, shown, text=None):
        self.key = key
        self.shown = shown
        self.text = text


class Part:
    __slots__ = ("place", "name", "number", "fields")

    def __init__(self, place, name, fields=(), number=0):
        self.place = place
        self.name = name
        self.number = number   # buttons only: 1, 2, 3 … in reading order
        self.fields = OrderedDict((field.key, field) for field in fields)

    def text(self, key):
        field = self.fields.get(key)
        return "" if field is None else field.text if field.text is not None else field.shown

    @property
    def usable(self):
        return self.name == "button" and self.text("disabled") != "yes"

    @property
    def title(self):
        return "[{}] {}{}".format(self.place, self.name, " {}".format(self.number) if self.number else "")

    @property
    def depth(self):
        return self.place.count(".")


def quote(value):
    """A JSON string on one line, with everything invisible written as \\uXXXX."""
    out = []
    for ch in str(value):
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch != " " and not ch.isprintable():
            code = ord(ch)
            if code > 0xFFFF:
                code -= 0x10000
                out.append("\\u{:04x}\\u{:04x}".format(0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)))
            else:
                out.append("\\u{:04x}".format(code))
        else:
            out.append(ch)
    # " | " and "Bot said:" stay free as marks for whatever cuts log lines into columns.
    return '"' + _DIVIDER_RE.sub("\\\\u007c", "".join(out)).replace("Bot said:", "Bot said\\u003a") + '"'


def text_field(key, value):
    text = redact_keep_ids(value)
    return Field(key, quote(text), text)


def short_url(url):
    """Discord's own picture links without the signature that changes with every message."""
    match = _CDN_RE.match(str(url))
    return match.group(1) if match else str(url)


def _public(value, depth=0):
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        return {str(key): _public(item, depth + 1) for key, item in value.items()
                if not _SECRET_KEY_RE.search(str(key))}
    if isinstance(value, (list, tuple)):
        return [_public(item, depth + 1) for item in value]
    return value


def _fields_of(item, key, value):
    if value is None:
        return
    if key == "emoji" and isinstance(value, dict):
        if value.get("name") is not None:
            yield text_field("emoji", value["name"])
        if value.get("id"):
            yield Field("emoji_id", str(value["id"]))
        if value.get("animated"):
            yield Field("animated", "yes")
    elif key == "style" and item.get("type") == 2:
        yield Field("style", "{}({})".format(value, BUTTON_STYLES.get(value, "?")))
    elif key in ("accent_color", "color") and isinstance(value, int) and not isinstance(value, bool):
        yield Field(_RENAMED.get(key, key), "#{:06x}".format(value))
    elif key in ("media", "file") and isinstance(value, dict):
        yield text_field("url", short_url(value.get("url") or ""))
    elif isinstance(value, bool):
        yield Field(key, "yes" if value else "no")
    elif isinstance(value, (int, float)):
        yield Field(key, str(value))
    elif isinstance(value, str):
        yield text_field(_RENAMED.get(key, key), short_url(value) if key == "url" else value)
    else:
        yield text_field(key, json.dumps(_public(value), ensure_ascii=False, default=str))


def item_fields(item, skip=()):
    if item.get("type") == 2 and "disabled" not in item:
        item = dict(item, disabled=False)
    keys = [key for key in _ORDER if key in item]
    keys += sorted((key for key in item if key not in _ORDER), key=str)
    fields = []
    for key in keys:
        if key == "type" or key in skip or _SECRET_KEY_RE.search(str(key)):
            continue
        fields.extend(_fields_of(item, key, item[key]))
    return fields


def _walk(parts, item, place, forced=None):
    if len(parts) >= MAX_PARTS or place.count(".") > MAX_DEPTH:
        return
    if not isinstance(item, dict):
        parts.append(Part(place, "unreadable", [text_field("raw", str(item)[:300])]))
        return
    kind = item.get("type")
    name = forced or COMPONENT_NAMES.get(kind if isinstance(kind, int) else None) or "part"
    fields = item_fields(item, skip=[key for key in _CHILDREN if isinstance(item.get(key), (list, dict))])
    if not forced:
        fields.insert(0, Field("type", str(kind)))
    parts.append(Part(place, name, fields))
    for key, letter, child in (("components", "", None), ("items", "m", "picture"), ("options", "o", "option")):
        children = item.get(key)
        if isinstance(children, list):
            for index, entry in enumerate(children):
                _walk(parts, entry, "{}.{}{}".format(place, letter, index), child)
    for key, letter in (("accessory", "a"), ("component", "c")):
        if isinstance(item.get(key), dict):
            _walk(parts, item[key], "{}.{}".format(place, letter))


def _embed(parts, embed, place):
    if not isinstance(embed, dict):
        parts.append(Part(place, "unreadable", [text_field("raw", str(embed)[:300])]))
        return
    nested = ("author", "footer", "image", "thumbnail", "fields", "provider", "video")
    fields = item_fields(embed, skip=nested + ("content_scan_version", "id"))
    for key, inner in (("author", "name"), ("footer", "text"), ("image", "url"), ("thumbnail", "url")):
        value = embed.get(key)
        if isinstance(value, dict) and value.get(inner):
            fields.append(text_field(key, short_url(value[inner]) if inner == "url" else value[inner]))
    parts.append(Part(place, "embed", fields))
    for index, field in enumerate(embed.get("fields") if isinstance(embed.get("fields"), list) else ()):
        if isinstance(field, dict):
            parts.append(Part("{}.f{}".format(place, index), "field", item_fields(field)))


def parts_of(message):
    """Every part of a raw message, in reading order; its buttons are numbered from 1."""
    parts = []
    if not isinstance(message, dict):
        return parts
    if message.get("content"):
        parts.append(Part("c", "text", [text_field("text", message["content"])]))
    for key, letter, read in (("embeds", "e", _embed), ("components", "", _walk)):
        items = message.get(key)
        for index, item in enumerate(items if isinstance(items, list) else ()):
            read(parts, item, "{}{}".format(letter, index))
    files = message.get("attachments")
    for index, item in enumerate(files if isinstance(files, list) else ()):
        if isinstance(item, dict):
            parts.append(Part("x{}".format(index), "attachment", [
                text_field("name", item.get("filename") or ""), text_field("url", short_url(item.get("url") or ""))]))
    number = 0
    for part in parts:
        if part.name == "button":
            number += 1
            part.number = number
    return parts


def flag_text(flags):
    if not isinstance(flags, int):
        return "0"
    names = [name for bit, name in FLAG_NAMES if flags & (1 << bit)]
    return str(flags) + (" ({})".format(", ".join(names)) if names else "")


# ------------------------------------------------------------------ text

def _chunks(text, room):
    pieces, piece, used = [], [], 0
    for ch in text:
        size = len(quote(ch)) - 2
        if piece and used + size > room:
            pieces.append("".join(piece))
            piece, used = [], 0
        piece.append(ch)
        used += size
    pieces.append("".join(piece))
    return pieces


def rows(title, fields, width, indent=0):
    """The lines of one part. A field is never cut: it moves to the next line, or goes on in numbered pieces."""
    head = "  " * min(indent, 6) + title
    lines, line = [], head
    for field in fields:
        tokens = ["{}={}".format(field.key, field.shown)]
        room = max(40, width - len(head) - len(field.key) - 12)
        if len(tokens[0]) > width - len(head) - 1 and field.text is not None:
            pieces = _chunks(field.text, room)
            tokens = ["{}.{}/{}={}".format(field.key, index + 1, len(pieces), quote(piece))
                      for index, piece in enumerate(pieces)]
        for token in tokens:
            if line != head and len(line) + 1 + len(token) > width:
                lines.append(line)
                line = head
            line += " " + token
    lines.append(line)
    return lines


def tree(parts, width):
    lines = []
    for part in parts:
        lines.extend(rows(part.title, part.fields.values(), width, part.depth))
    return lines


def changes(before, after, width):
    """Only what is different, as lines «place what: before → after»."""
    old = OrderedDict((part.place, part) for part in before)
    new = OrderedDict((part.place, part) for part in after)
    lines = []
    for place, part in old.items():
        now = new.get(place)
        if now is None:
            lines.extend(rows(part.title + " taken away:", part.fields.values(), width))
        elif now.name != part.name:
            lines.extend(rows(part.title + " was:", part.fields.values(), width))
            lines.extend(rows(now.title + " is now:", now.fields.values(), width))
        else:
            lines.extend(_field_changes(part, now, width))
    for place, part in new.items():
        if place not in old:
            lines.extend(rows(part.title + " added:", part.fields.values(), width))
    return lines


def _field_changes(part, now, width):
    # A button's id says which one it is even when the places have shifted.
    title = now.title
    if now.name == "button" and part.text("custom_id") == now.text("custom_id") and now.text("custom_id"):
        title += " (custom_id={})".format(now.fields["custom_id"].shown)
    lines, line = [], ""
    for key in OrderedDict.fromkeys(list(part.fields) + list(now.fields)):
        a, b = part.fields.get(key), now.fields.get(key)
        if key == "id" or (a is not None and b is not None and a.shown == b.shown):
            continue   # «id» is only Discord's running number of the part
        word = "" if key == part.name else " " + key
        step = "{}: {} → {}".format(word, a.shown if a else "nothing", b.shown if b else "nothing")
        if line and len(line) + 1 + len(step) <= width:
            line += "," + step
            continue
        if line:
            lines.append(line)
        line = title + step
        if len(line) > width:
            line = ""
            for name, field in (("before", a), ("after", b)):
                lines.extend(rows(title, [Field("{}.{}".format(key, name), field.shown, field.text)], width) if field
                             else ["{} {}.{}=nothing".format(title, key, name)])
    return lines + [line] if line else lines


# ------------------------------------------------------------------ which button was it

_LEVEL_RE = re.compile(r"\b(?:LVL|LV|LEVEL|NV|NIV(?:EL|EAU)?)\b\.?[\s*]*(\d+)|\[\W*(MAX)\W*\]", re.IGNORECASE)
# At the end of a footer, up to a harem of many thousands: «Page 2 / 7», «… ~~ 1,002 / 3,190».
_FOOTER_PAGE_RE = re.compile(r"(?<![\d.,/])(\d{1,3}(?:[.,]\d{3})+|\d{1,6})\s*/\s*(\d{1,3}(?:[.,]\d{3})+|\d{1,6})\W*$")
_PAGE_RE = re.compile(r"(?<![\d.,/])(\d{1,3})\s*/\s*(\d{1,3})(?![\d.,/%])")
_PERK_RE = re.compile(r"\bperk\W{0,4}(\d{1,3})\b", re.IGNORECASE)
_FORWARD_RE = re.compile(r"next|right|forward|»|>|→|➡|▶|⏩|⏭|suiv|sig|próx|prox", re.IGNORECASE)
_BACK_RE = re.compile(r"prev|left|back|«|<|←|⬅|◀|⏪|⏮|préc|ant", re.IGNORECASE)
_CLOSE_RE = re.compile(r"close|cancel|exit|stop|delete|dismiss|✖|✕|❌|🗑|^x$", re.IGNORECASE)


def _level(text):
    match = _LEVEL_RE.search(text)
    if not match:
        return ""
    return "MAX" if match.group(2) else "LVL " + match.group(1)


def _words(text):
    return "".join(ch for ch in _LEVEL_RE.sub("", text).casefold() if ch.isalpha())


def _button_words(button):
    return " ".join(button.text(key) for key in ("label", "emoji", "custom_id"))


def describe(button):
    shown = ["{}={}".format(key, button.fields[key].shown)
             for key in ("label", "emoji", "custom_id") if key in button.fields]
    return "{} {}".format("button {} [{}]".format(button.number, button.place), " ".join(shown)).strip()


def _beside(button, parts):
    """The text a button stands beside (the section it is the accessory of)."""
    if not button.place.endswith(".a"):
        return None
    section = button.place[:-1]
    return "\n".join(part.text("text") for part in parts if part.name == "text" and part.place.startswith(section))


def _page(parts):
    """``(page, pages)``: from a footer («Belongs to … ~~ 2 / 3190») before any other text."""
    for footer in (True, False):
        for part in parts:
            for name, field in part.fields.items():
                if (name == "footer") is not footer:
                    continue
                text = field.text or ""
                match = (footer and _FOOTER_PAGE_RE.search(text)) or _PAGE_RE.search(text)
                if match:
                    page, pages = (int(re.sub(r"\D", "", number)) for number in match.groups())
                    if 1 <= page <= pages:
                        return page, pages
    return None


def _perks(parts):
    """The numbers of the perks a page shows: the first «perk N» beside each button."""
    found = [_PERK_RE.search(_beside(part, parts) or "") for part in parts if part.name == "button"]
    return sorted({int(match.group(1)) for match in found if match})


def _span(numbers):
    return "{}-{}".format(numbers[0], numbers[-1]) if len(numbers) > 1 else str(numbers[0])


def _turn(before, after):
    """``("forward" or "back", what shows it)`` when another page is shown now, else ``(None, "")``."""
    old, new = _perks(before), _perks(after)
    if old and new and not set(old) & set(new):
        forward = new[0] > old[0]
        if max(old[0], new[0]) - min(old[-1], new[-1]) > max(len(old), len(new)):
            forward = not forward   # a whole page lies between them: from the last to the first, or the other way round
        return "forward" if forward else "back", "perks {} → {}".format(_span(old), _span(new))
    old, new = _page(before), _page(after)
    if not old or not new or old[1] != new[1] or old[0] == new[0]:
        return None, ""
    forward = new[0] > old[0]
    if new[1] > 2 and {old[0], new[0]} == {1, new[1]}:
        forward = not forward
    return "forward" if forward else "back", "page {}/{} → {}/{}".format(*(old + new))


def guess_button(before, after, deleted=False):
    """«button 3 … — why» for the press that must have led from ``before`` to ``after``; always a guess.

    When it cannot be one button, the ones it may be follow, each on its own line.
    """
    buttons = [part for part in before if part.name == "button"]
    usable = [part for part in buttons if part.usable]
    if not usable:
        return "not a button: none could be pressed before this"
    unknown = "not clear; these could be pressed: {}".format(", ".join(str(part.number) for part in usable))

    def only(found, why):
        return "{} — {}".format(describe(found[0]), why) if len(found) == 1 else None

    if deleted:
        return only([part for part in usable if _CLOSE_RE.search(_button_words(part))],
                    "the message was deleted and this is its close button") or unknown
    now = {part.place: part for part in after}
    reworded, levelled, numbers = [], [], []
    for part in usable:
        old = _beside(part, before)
        new = _beside(part, after)
        if old is None or new is None or old == new:
            continue
        if _words(old) != _words(new):
            reworded.append((part, old, new))
        elif _level(old) != _level(new):
            levelled.append((part, old, new))
        else:
            numbers.append((part, old, new))
    # In a shop the last spheres turn every button grey: there the text beside one tells which it was.
    if not (levelled or reworded) and not [part for part in after if part.usable] and len(usable) > 1:
        return "not a button, or its last one: no button can be pressed any more"
    way, step = _turn(before, after)
    if len(reworded) < 2 and not step.startswith("perks"):
        for group in (levelled, reworded, numbers):
            if len(group) == 1:
                part, old, new = group[0]
                change = "went {} → {}".format(_level(old) or "?", _level(new) or "?") if _level(old) != _level(new) else "changed"
                return "{} — the text beside it {}".format(describe(part), change)
            if group:
                break

    turned = len(reworded) > 1 or len(levelled) > 1 or way is not None
    loose = [part for part in usable if _beside(part, before) is None]
    marked = [part for part in loose if part.place in now and now[part.place].name == "button"
              and now[part.place].text("custom_id") == part.text("custom_id")
              and (not now[part.place].usable or now[part.place].text("style") != part.text("style"))]
    if turned:
        why = "the page changed" + (" {} ({})".format(way, step) if way else "")
        pattern = {"forward": _FORWARD_RE, "back": _BACK_RE}.get(way)
        found = pattern and only([part for part in loose if pattern.search(_button_words(part))],
                                 "{} and this button says {}".format(why, way))
        found = found or only(marked, why + " and this button is the marked one now") or only(
            loose, why + " and no other button turns pages")
        if found:
            return found
        if loose:
            return "\n".join(["one of buttons {} — {}".format(", ".join(str(part.number) for part in loose), why)]
                             + ["may be: " + describe(part) for part in loose])
        return unknown

    grey = [part for part in usable if part.place in now and now[part.place].name == "button" and not now[part.place].usable]
    if grey:
        return only(grey, "it turned grey") or unknown
    altered = [part for part in usable if part.place in now
               and any(part.text(key) != now[part.place].text(key) for key in ("label", "emoji", "style"))]
    return only(altered, "only this button changed") or only(usable, "it is the only one") or unknown
