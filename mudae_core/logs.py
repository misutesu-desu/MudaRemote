"""One readable log line for every message, with tokens and ids removed (pure logic).

The line shape (what ``build_line`` writes to the console, the preset's log
file and the webhook)::

    YYYY-MM-DD HH:MM:SS | preset[ #n] | LEVEL | feature | message

``#n`` is the account of a preset with several tokens (#2 is the second
token); the first account has no number. When the message starts with the
account label of ``mudae_core.account_roles`` («main: », «alt 1: »), the
label moves into this column instead («preset (main)», «preset (alt 1)»), so
the account is named once per line. LEVEL is INFO, WARN, ERROR or DEBUG.
The feature says which part of the bot wrote the line and comes from
``classify_feature``, so no log call has to name it.

The lines the bot wrote before this shape,
``[YYYY-MM-DD HH:MM:SS] [preset      ] <icon> [KIND]   message``, still parse.

Nothing here imports discord or tkinter. ``redact_text`` removes tokens,
authorization headers, webhook URLs and long numeric ids before a line is
shown, stored, sent or exported.
"""

import datetime
import os
import re
from typing import Iterable, List, NamedTuple, Optional, Sequence

LINE_SEPARATOR = " | "
SEPARATOR_REPLACEMENT = " / "
MAX_LINE_CHARS = 1200
LEVELS = ("INFO", "WARN", "ERROR", "DEBUG")
LOGS_FOLDER_NAME = "logs"

# Which part of the bot wrote a line. Dotted ids group: «kakera» matches kakera.react too.
FEATURES = (
    "roll", "claim", "snipe.character", "snipe.series", "kakera.react", "kakera.power",
    "kakera.loot", "kakera.farm", "spheres", "spheres.oh", "spheres.oc", "spheres.oq",
    "spheres.ot", "perk10", "fast_setup", "key_limit", "manual", "divorce", "daily",
    "main_alt", "give", "schedule", "status", "connection", "updater", "runtime",
)

_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (.*?) \| (INFO|WARN|ERROR|DEBUG) \| ([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*) \| (.*)$"
)
# The shape of the original console lines, with or without color codes. The
# preset name is cut to 12 characters there, and the icon in front of
# «[KIND]» is an emoji.
_OLD_LINE_RE = re.compile(
    r"^(?:\x1b\[[;\d]*m)?\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[(.*?)\]\s+[^\[\]]*?\[([A-Z]+)\]\s*(.*?)(?:\x1b\[[;\d]*m)?$"
)
_ACCOUNT_RE = re.compile(r"^(.*?) #(\d{1,3})$")
# «Garden (main)», «Garden (alt 1)»: the column after an account label moved into it.
_ROLE_RE = re.compile(r"^(.*?) \((main|alt (\d{1,3}))\)$")
# The label account_roles.labelled_message puts in front of a message.
_LABEL_RE = re.compile(r"^(main|alt (\d{1,3})): ")

# ------------------------------------------------------------------ redaction

# Discord tokens: three dot-separated URL-safe parts (also the older mfa. form).
_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:mfa\.[A-Za-z0-9_-]{20,}|[A-Za-z0-9_-]{18,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,})(?![A-Za-z0-9_-])"
)
_WEBHOOK_RE = re.compile(r"(https?://(?:[\w-]+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/)\d+/[\w-]+", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization|proxy-authorization)(\s*[:=]\s*)(?:(?:bearer|bot|basic)\s+)?[^\s,;'\"]+")
_BEARER_RE = re.compile(r"(?i)\b(bearer|bot)\s+[A-Za-z0-9._~+/=-]{20,}")
_MENTION_RE = re.compile(r"<(@[!&]?|#|a?:\w+:)(\d{5,})>")
_LONG_ID_RE = re.compile(r"(?<!\d)(\d{15,22})(?!\d)")
TOKEN_REMOVED = "[token removed]"
# An exact value is only removed when it looks like a real credential: long
# and without whitespace. A short or word-like «token» (a test value, a typo)
# would otherwise erase ordinary words such as «second» from every line. The
# token shapes, authorization headers and webhook URLs above stay the main
# protection and do not depend on this.
MIN_SECRET_CHARS = 24


def is_secret_like(value) -> bool:
    """True for a value worth removing by exact match: >= 24 characters, no whitespace."""
    text = str(value if value is not None else "")
    return len(text) >= MIN_SECRET_CHARS and not any(ch.isspace() for ch in text)


def shorten_id(digits) -> str:
    """«…1234»: the last four digits only."""
    return "…" + str(digits)[-4:]


def redact_text(text, secrets: Iterable[str] = ()) -> str:
    """Remove tokens, authorization headers and webhook URLs; shorten ids and mentions.

    ``secrets`` are exact values to remove first (the preset's own tokens);
    only values that pass ``is_secret_like`` count, shorter or word-like
    strings are ignored. Safe to run twice.
    """
    clean = str(text if text is not None else "")
    for secret in sorted({str(s) for s in secrets if s and is_secret_like(s)}, key=len, reverse=True):
        clean = clean.replace(secret, TOKEN_REMOVED)
    clean = _WEBHOOK_RE.sub(lambda m: m.group(1) + TOKEN_REMOVED, clean)
    clean = _AUTH_HEADER_RE.sub(lambda m: m.group(1) + m.group(2) + TOKEN_REMOVED, clean)
    clean = _BEARER_RE.sub(lambda m: m.group(1) + " " + TOKEN_REMOVED, clean)
    clean = _TOKEN_RE.sub(TOKEN_REMOVED, clean)
    clean = _MENTION_RE.sub(lambda m: "<{}{}>".format(m.group(1), shorten_id(m.group(2))), clean)
    clean = _LONG_ID_RE.sub(lambda m: shorten_id(m.group(1)), clean)
    return clean


def single_line(text, limit=MAX_LINE_CHARS) -> str:
    clean = re.sub(r"\s*[\r\n]+\s*", SEPARATOR_REPLACEMENT, str(text or "")).strip()
    if len(clean) > limit:
        clean = clean[: limit - 1].rstrip() + "…"
    return clean


def shorten_reply(text, limit=160) -> str:
    """The game bot's reply on one line, cut to ``limit`` characters."""
    return single_line(text, limit)


def action_summary(command, reply=None, outcome=None) -> str:
    """«Sent $dk · accepted · bot: …» for an action: the command that was sent,
    how it ended and a one-line summary of the game bot's reply (all optional
    after the command)."""
    parts = ["Sent {}".format(single_line(command, 80) or "a command")]
    if outcome:
        parts.append(single_line(outcome, 60))
    short = shorten_reply(reply) if reply else ""
    if short:
        parts.append("bot: " + short)
    return " · ".join(parts)


# ------------------------------------------------------------------ classifying

# The one helper every line goes through: the wording each feature already
# writes decides the feature, so no call site has to pass it. Order matters,
# the specific features come first.
_FEATURE_RULES = (
    # The one line of a roll nobody of the profile could take quotes every account's
    # reason (a key limit, ...): it stays with the hand-off. So do the lines of a
    # wished card shared by the profile (the card's name may be any word).
    ("main_alt", re.compile(r"nobody of this profile can claim it now|no hand-off of .+ to the main"
                            r"|^took .+ rolled by .+ with \$rt"
                            r"|\(wished by .+, rolled by .+\) - claimed by |: .+ clicked it, but ")),
    ("fast_setup", re.compile(r"fast setup")),
    # Kakera, sphere and harem gives to the main account (auto give).
    ("give", re.compile(r"^(?:kakera|sphere|harem) give\b|^harem check\b")),
    ("perk10", re.compile(r"\bperk[ -]?10\b|\$oi\b|\$mmz")),
    ("key_limit", re.compile(r"key[ -]?limit|\bkey mode\b")),
    ("manual", re.compile(r"\bmanual\b|by hand|using your \$tu|saw your claim of")),
    ("updater", re.compile(r"\bupdater\b|\bupdate (?:check|channel)\b|python (?:runtime|update)")),
    ("status", re.compile(r"^(?:claim|rt|pokemon \(\$p\)): (?:cooldown|ready)|^totals:|reset (?:prediction|anchor)")),
    # Main/alt claims, side rolls and shared kakera (main_alt_coop, alt_roll_claim): handing
    # rolls and buttons between the accounts of one profile.
    ("main_alt", re.compile(
        r"main account sync|\bside account|\balt account|hand-off|\bside roll|rolled by |left .+ for the main"
        r"|of this profile\b|^smart: |\(smart: |^rolling on - |rolling follows the main|offering .+ again"
        r"|^nobody took |rolling for (?:the|its) main|from the main with \$rt|^took kakera .+'s roll"
        r"|^main claimed .+ from .+'s roll")),
    ("kakera.farm", re.compile(r"kakera farm")),
    ("divorce", re.compile(r"divorc")),
    ("kakera.loot", re.compile(r"kakera loot|\bloot\b|\$arlp|\$kl\b|\bcandle\b|\bpins released")),
    ("spheres.oh", re.compile(r"\$oh\b|hidden ourosphere|harvest")),
    ("spheres.oc", re.compile(r"\$oc\b|\bchest\b")),
    ("spheres.oq", re.compile(r"\$oq\b")),
    ("spheres.ot", re.compile(r"\$ot\b")),
    ("spheres", re.compile(r"sphere|ourosphere")),
    ("snipe.series", re.compile(r"series snipe|snipe.*\bseries\b")),
    ("snipe.character", re.compile(r"\bsnip(?:e|ed|es|ing)\b")),
    ("kakera.power", re.compile(r"\$dk\b|insufficient power|\bpower \(|\bpower still\b|\bdk (?:refill|logic)\b")),
    ("schedule", re.compile(r"inactive hours|active period|maintenance|next scheduled roll|scheduled roll")),
    ("roll", re.compile(r"extra rolls|\$mk rolls|\bmk rolls\b")),
    ("claim", re.compile(r"claim|best roll|\$rt\b|\brt\b|married|\bwish|reaction fallback|\bfree event card")),
    ("kakera.react", re.compile(r"kakera")),
    ("status", re.compile(r"\$tu\b|\bstatus\b|cooldown|\breset\b|\bavailable\b")),
    ("daily", re.compile(r"\$daily\b|\$p\b|pokemon")),
    ("roll", re.compile(r"\broll|\$us\b|\$wa\b|\$ma\b|\$mg\b|\$ha\b|\$wg\b|\$mk\b|panic|lurking|smart timing")),
    ("connection", re.compile(r"connect|gateway|\blogin\b|rate[ -]?limit|\bslash\b|\bhttp \d{3}\b|no send permissions|\bchannel\b")),
)
_LEVEL_FEATURE = {"CLAIM": "claim", "KAKERA": "kakera.react", "CHECK": "status", "RESET": "status"}
_PROFILE_FEATURE = {"UPDATER": "updater"}


def classify_feature(message, log_type="INFO", profile="") -> str:
    """Which feature wrote the line: an id from ``FEATURES``."""
    lowered = str(message or "").casefold()
    for feature, pattern in _FEATURE_RULES:
        if pattern.search(lowered):
            return feature
    by_profile = _PROFILE_FEATURE.get(str(profile or "").strip().upper())
    if by_profile:
        return by_profile
    return _LEVEL_FEATURE.get(str(log_type or "").upper(), "runtime")


def level_of(log_type) -> str:
    """The line's LEVEL from the logger's type (CLAIM, KAKERA, CHECK, RESET are INFO)."""
    level = str(log_type or "INFO").upper()
    if level in ("ERROR", "CRITICAL", "FATAL"):
        return "ERROR"
    if level in ("WARN", "WARNING"):
        return "WARN"
    if level == "DEBUG":
        return "DEBUG"
    return "INFO"


# ------------------------------------------------------------------ format and parse

class LogEntry(NamedTuple):
    stamp: str
    profile: str      # the preset, with «#n» when it is not the first account
    account: int      # 1 = the first (main) token, 2 = «#2» ...
    level: str
    feature: str
    message: str


def split_account(profile):
    """«Garden #2» -> («Garden», 2); «Garden (alt 1)» -> («Garden», 2); «Garden» -> («Garden», 1)."""
    text = str(profile or "")
    match = _ACCOUNT_RE.match(text)
    if match:
        return match.group(1), int(match.group(2))
    match = _ROLE_RE.match(text)
    if match:
        return match.group(1), (int(match.group(3)) + 1) if match.group(3) else 1
    return text, 1


def place_account_label(profile, message):
    """Move a leading «main: » / «alt N: » label into the account column.

    Returns (column, message). The label moves only when it agrees with the
    column's «#n» (main = no number, alt N = #N+1); otherwise both stay as
    they are.
    """
    text = str(message if message is not None else "")
    match = _LABEL_RE.match(text)
    if not match:
        return profile, text
    name, account = split_account(profile)
    if _ROLE_RE.match(str(profile or "")):
        return profile, text
    wanted = (int(match.group(2)) + 1) if match.group(2) else 1
    if wanted != account:
        return profile, text
    return "{} ({})".format(name, match.group(1)), text[match.end():]


def clean_profile(name) -> str:
    text = single_line(name, 60).replace("|", "/").strip()
    return text or "MudaRemote"


def format_line(when, profile, level, feature, message) -> str:
    """``when`` is a datetime or an already formatted stamp."""
    stamp = when.strftime("%Y-%m-%d %H:%M:%S") if hasattr(when, "strftime") else str(when)
    feature = str(feature or "runtime")
    if feature not in FEATURES:
        feature = "runtime"
    body = single_line(message).replace(" | ", SEPARATOR_REPLACEMENT)
    return LINE_SEPARATOR.join((stamp, clean_profile(profile), level_of(level), feature, body))


def build_line(when, profile, log_type, message, secrets: Iterable[str] = (), feature=None) -> str:
    """Redact, classify and format in one step (what the logger calls).

    ``feature`` is optional: without it ``classify_feature`` reads it from the
    message, so existing log calls need no change.
    """
    safe_message = redact_text(message, secrets)
    safe_profile = redact_text(profile, secrets)
    safe_profile, safe_message = place_account_label(safe_profile, safe_message)
    tag = feature or classify_feature(safe_message, log_type, safe_profile)
    return format_line(when, safe_profile, log_type, tag, safe_message)


def parse_line(line) -> Optional[LogEntry]:
    """A stored line of either shape, or ``None`` when it is neither."""
    text = str(line or "").rstrip("\r\n")
    match = _LINE_RE.match(text)
    if match:
        stamp, profile, level, feature, message = match.groups()
        return LogEntry(stamp, profile, split_account(profile)[1], level, feature, message)
    match = _OLD_LINE_RE.match(text)
    if match:
        stamp, profile, kind, message = match.groups()
        profile = profile.strip()
        return LogEntry(stamp, profile, split_account(profile)[1], level_of(kind),
                        classify_feature(message, kind, profile), message)
    return None


# ------------------------------------------------------------------ filtering

def _wanted_account(account):
    text = str(account if account is not None else "").strip().casefold().lstrip("#")
    if text in ("", "all", "*"):
        return None
    if text == "main":
        return 1
    try:
        return int(text)
    except ValueError:
        return None


def filter_lines(lines: Iterable[str], level=None, feature=None, account=None, search="") -> List[str]:
    """Keep the lines that match every given filter (empty or «all» = no filter).

    ``level`` compares whole values (a comma list such as «WARN,ERROR» is fine),
    ``feature`` also matches its children («kakera» keeps kakera.react),
    ``account`` is a number or «main» (= 1), ``search`` is a case-insensitive
    substring of the line. A line that does not parse is kept only when no
    level/feature/account filter is set.
    """
    wanted_levels = {part.strip().upper() for part in str(level or "").split(",") if part.strip()}
    if wanted_levels & {"ALL", "*"}:
        wanted_levels = set()
    wanted_feature = str(feature or "").strip().casefold()
    if wanted_feature in ("all", "*"):
        wanted_feature = ""
    wanted_account = _wanted_account(account)
    needle = str(search or "").strip().casefold()
    structured = bool(wanted_levels or wanted_feature or wanted_account is not None)
    result = []
    for line in lines:
        entry = parse_line(line)
        if entry is None:
            if structured:
                continue
        else:
            if wanted_levels and entry.level not in wanted_levels:
                continue
            if wanted_feature and not (entry.feature == wanted_feature or entry.feature.startswith(wanted_feature + ".")):
                continue
            if wanted_account is not None and entry.account != wanted_account:
                continue
        if needle and needle not in str(line).casefold():
            continue
        result.append(str(line).rstrip("\r\n"))
    return result


def features_in(lines: Iterable[str]) -> List[str]:
    return sorted({entry.feature for entry in map(parse_line, lines) if entry})


def accounts_in(lines: Iterable[str]) -> List[int]:
    return sorted({entry.account for entry in map(parse_line, lines) if entry})


# ------------------------------------------------------------------ files and export

def list_log_files(folder):
    """The preset log files of ``folder`` (``<preset>-<start>_log.txt``), oldest first."""
    try:
        names = [name for name in os.listdir(folder) if name.endswith("_log.txt")]
    except OSError:
        return []
    paths = [os.path.join(folder, name) for name in names]
    return sorted((path for path in paths if os.path.isfile(path)), key=lambda path: (os.path.getmtime(path), path))


def read_log_lines(folder, max_lines=20000) -> List[str]:
    """The stored lines of every preset log file (oldest file first), the last ``max_lines``."""
    lines: List[str] = []
    for path in list_log_files(folder):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines.extend(line.rstrip("\r\n") for line in handle if line.strip())
        except OSError:
            continue
    return lines[-max_lines:]


def export_text(lines: Sequence[str], secrets: Iterable[str] = ()) -> str:
    """What «Save as TXT» writes: the given (already filtered) lines, redacted
    once more because files written by older versions were not."""
    clean = [redact_text(str(line).rstrip("\r\n"), secrets) for line in lines]
    return "\n".join(clean) + ("\n" if clean else "")


def export_file_name(now=None) -> str:
    now = now or datetime.datetime.now()
    return "MudaRemote-logs-{}.txt".format(now.strftime("%Y-%m-%d_%H-%M-%S"))


def save_export(path, lines: Sequence[str], secrets: Iterable[str] = ()) -> bool:
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(export_text(lines, secrets))
        return True
    except OSError:
        return False
