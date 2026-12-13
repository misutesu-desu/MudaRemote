"""Discord usernames of the accounts, learned when each account logs in.

When an account is ready, the bot records its Discord username in the account
state file (``account_state.json``, keyed by the Discord user ID, section
``discord_name``) together with a short one-way fingerprint of the token it
logged in with -- never the token itself. The editor, the Android app and the
log of a preset with several tokens read it back by fingerprint, so a name
follows its token when tokens are reordered and is not shown any more once the
token is replaced or removed.
"""

import hashlib
import json
import re

STATE_SECTION = "discord_name"
FINGERPRINT_LENGTH = 16
MAX_NAME_LENGTH = 40
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_TAG_RE = re.compile(r"^\[[^\]]+\]\s*")


def fingerprint(token):
    """A short one-way id of a token (it cannot be turned back into the token); '' for none."""
    token = str(token or "").strip()
    if not token:
        return ""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:FINGERPRINT_LENGTH]


def clean_name(value):
    """A username safe to show on one line."""
    text = _CONTROL_RE.sub(" ", str(value or "")).strip()
    return text[:MAX_NAME_LENGTH].strip()


def username_of(user):
    """The account's Discord username (``client.user.name``), or ''."""
    return clean_name(getattr(user, "name", "") if user is not None else "")


def record_login(store, user_id, token, user):
    """Remember who logged in with ``token``. Returns True when the stored record changed."""
    name = username_of(user)
    fp = fingerprint(token)
    if store is None or not name or not fp or user_id in (None, ""):
        return False
    record = {"name": name, "fp": fp}
    if store.get(str(user_id), STATE_SECTION) == record:
        return False
    store.put(str(user_id), STATE_SECTION, record)
    return True


def names_by_fingerprint(state_path):
    """``{fingerprint: username}`` from the account state file ({} when it cannot be read)."""
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return {}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    found = {}
    for entry in (accounts or {}).values() if isinstance(accounts, dict) else ():
        record = entry.get(STATE_SECTION) if isinstance(entry, dict) else None
        if not isinstance(record, dict):
            continue
        name = clean_name(record.get("name"))
        fp = str(record.get("fp") or "")
        if name and fp:
            found[fp] = name
    return found


def name_for(names, token):
    """The username stored for this token's account, or ''."""
    if not isinstance(names, dict) or not token:
        return ""
    return clean_name(names.get(fingerprint(token)))


def account_list_text(names, tokens):
    """One line naming the accounts of a token list in order ("1 alice · 2 bob · 3 not signed in yet")."""
    if isinstance(tokens, str):
        tokens = [tokens]
    tokens = [token for token in (tokens or ()) if str(token or "").strip()]
    if not tokens:
        return ""
    parts = []
    for index, token in enumerate(tokens, 1):
        parts.append("{} {}".format(index, name_for(names, token) or "not signed in yet"))
    return " · ".join(parts)


def labels_logs(preset_data):
    """Log lines carry the username only in a preset that runs several tokens."""
    try:
        return int((preset_data or {}).get("_account_count", 1) or 1) > 1
    except (TypeError, ValueError):
        return False


def named_message(name, message):
    """Put the account's username in front of a log message, after a leading "[TAG] "."""
    text = str(message)
    if not name:
        return text
    match = _TAG_RE.match(text)
    head = text[:match.end()] if match else ""
    return "{}{}: {}".format(head, name, text[len(head):])


__all__ = [
    "STATE_SECTION", "fingerprint", "clean_name", "username_of", "record_login",
    "names_by_fingerprint", "name_for", "account_list_text", "labels_logs", "named_message",
]
