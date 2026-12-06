"""Discord usernames of a profile's accounts, detected when each account logs in.

The runtime records the username of every account that logged in, in the
account state file (section ``discord_name`` of the account's entry),
together with a short fingerprint of the token it logged in with, never the
token. The interface copies it into the profile (``discord_names``:
``{fingerprint: name}``) and shows it as that account's label. Keyed by the
fingerprint, a name follows its token when accounts are reordered and is
dropped when the token is replaced or removed. Profile names, which the user
types, are never changed.
"""

import hashlib
import json
import re

STATE_SECTION = "discord_name"
PROFILE_KEY = "discord_names"
MAX_NAME_LENGTH = 40
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def fingerprint(token):
    """A short one-way id of a token (it cannot be turned back into the token); '' for none."""
    token = str(token or "").strip()
    if not token:
        return ""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def clean_name(value):
    text = _CONTROL_RE.sub(" ", str(value or "")).strip()
    return text[:MAX_NAME_LENGTH].strip()


def username_of(user):
    """The account's Discord username (``client.user.name``), or ''."""
    return clean_name(getattr(user, "name", "") if user is not None else "")


def record_login(store, key, token, user):
    """Runtime hook (on ready): remember who this account is. Returns True when the record changed."""
    name = username_of(user)
    fp = fingerprint(token)
    if not name or not fp or store is None or not key:
        return False
    record = {"name": name, "fp": fp}
    if store.get(key, STATE_SECTION) == record:
        return False
    store.put(key, STATE_SECTION, record)
    return True


def detected_names(state_path):
    """``{fingerprint: name}`` of every account in the account state file."""
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return {}
    accounts = (data or {}).get("accounts") if isinstance(data, dict) else None
    out = {}
    for key, entry in (accounts or {}).items():
        record = entry.get(STATE_SECTION) if isinstance(entry, dict) else None
        if not isinstance(record, dict):
            continue
        name, fp = clean_name(record.get("name")), str(record.get("fp") or "")
        if name and fp:
            out[fp] = name
    return out


def merge_into(data, found, tokens):
    """Store ``found`` names of the profile's current ``tokens`` in ``data``; drop names of tokens it no
    longer has. Returns True when ``data`` changed."""
    current = {fingerprint(token) for token in tokens if token}
    stored = data.get(PROFILE_KEY)
    stored = dict(stored) if isinstance(stored, dict) else {}
    names = {fp: name for fp, name in stored.items() if fp in current}
    for fp, name in (found or {}).items():
        if fp in current:
            names[fp] = name
    if names == stored and (PROFILE_KEY in data or not names):
        return False
    if names:
        data[PROFILE_KEY] = names
    else:
        data.pop(PROFILE_KEY, None)
    return True


def name_for(data, token):
    """The stored Discord username of this token's account, or ''."""
    names = (data or {}).get(PROFILE_KEY)
    if not isinstance(names, dict):
        return ""
    return clean_name(names.get(fingerprint(token)))


__all__ = ["STATE_SECTION", "PROFILE_KEY", "fingerprint", "clean_name", "username_of", "record_login",
           "detected_names", "merge_into", "name_for"]
