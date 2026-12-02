"""Label the accounts of a profile that has several tokens.

The first token of a profile is its main account and every extra token is an
alt, in the order they are listed. ``_account_index`` (1 = the first token) and
``_account_count`` are set where the token list is expanded
(``runtime.prepare_active_presets`` and
``bot_runtime.RuntimeManager.start_instances_from_preset``). A profile with one
token has no label, so its log lines stay as they are.
"""

import re


def _index(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, number)


def account_label(account_index=1, account_count=1):
    """Return "main" or "alt N" when a profile runs several accounts, else an empty string."""
    index = _index(account_index)
    if _index(account_count) <= 1 and index <= 1:
        return ""
    return "main" if index == 1 else f"alt {index - 1}"


def account_label_for(preset_data):
    """Return the label of the account described by an expanded preset dict."""
    data = preset_data or {}
    return account_label(data.get("_account_index", 1), data.get("_account_count", 1))


_TAG_RE = re.compile(r"^\[[^\]]+\]\s*")


def labelled_message(label, message):
    """Put the account label in front of a log message, after a leading "[TAG] "."""
    text = str(message)
    if not label:
        return text
    match = _TAG_RE.match(text)
    head = text[:match.end()] if match else ""
    return f"{head}{label}: {text[len(head):]}"
