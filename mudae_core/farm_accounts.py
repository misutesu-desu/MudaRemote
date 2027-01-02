"""Which accounts of a preset with several tokens run the Kakera Farming Loop.

Off by default (``farm_alts_claim_normally`` = False): every account of the
preset farms, as before. When it is on, only the accounts listed in
``farm_accounts`` farm and send ``$forcedivorce``; every other account claims,
divorces and uses $rt as if the farming loop were off. Accounts are counted in
token order: 1 = the first token (the main), 2 = the second token (alt 1), ...
An empty or unusable list means the first account alone.

``bot_config.configure_client`` turns the stored ``farm_character_enabled``
into the account's own flag with ``effective_farm_enabled``, so every farm
hook of the bot follows it.
"""

import re

MAIN_INDEX = 1
MAX_INDEX = 1000

_ALT_RE = re.compile(r"^alt\s*#?\s*(\d+)$")


def _one_index(item):
    """1, "1", "main", "alt 2" -> an account index; None when unusable."""
    if isinstance(item, bool):
        return None
    if isinstance(item, int):
        number = item
    elif isinstance(item, float) and item.is_integer():
        number = int(item)
    elif isinstance(item, str):
        text = item.strip().casefold()
        if text == "main":
            number = MAIN_INDEX
        elif text.isdigit():
            number = int(text)
        else:
            match = _ALT_RE.match(text)
            if not match:
                return None
            number = int(match.group(1)) + 1
    else:
        return None
    return number if MAIN_INDEX <= number <= MAX_INDEX else None


def account_index(value, fallback=MAIN_INDEX):
    """The 1-based position of an account in its preset's token list."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(MAIN_INDEX, number)


def invalid_farm_accounts(value):
    """The entries of a stored ``farm_accounts`` that are not accounts."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        return [value]
    return [item for item in value if _one_index(item) is None]


def normalize_farm_accounts(value):
    """Sorted unique account indexes; the first account alone when nothing usable is listed."""
    items = value if isinstance(value, (list, tuple)) else ([value] if value is not None else [])
    indexes = sorted({index for index in (_one_index(item) for item in items) if index is not None})
    return indexes or [MAIN_INDEX]


def account_farms(index=MAIN_INDEX, alts_claim_normally=False, farm_accounts=None):
    """True when this account runs the farming loop (if the loop itself is on)."""
    if not alts_claim_normally:
        return True
    return account_index(index) in normalize_farm_accounts(farm_accounts)


def effective_farm_enabled(preset_data, index=MAIN_INDEX):
    """The farming loop as this account runs it: the stored switch and this account farms."""
    data = preset_data or {}
    stored = data.get("farm_character_enabled", False)
    if not stored:
        return stored
    farms = account_farms(index, bool(data.get("farm_alts_claim_normally", False)), data.get("farm_accounts"))
    return stored if farms else False


__all__ = [
    "MAIN_INDEX", "account_index", "invalid_farm_accounts", "normalize_farm_accounts",
    "account_farms", "effective_farm_enabled",
]
