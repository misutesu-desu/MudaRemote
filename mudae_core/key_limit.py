"""What the "Pause on Key Limit" hour stops.

``key_limit_pause_scope`` picks it per profile:

* ``everything`` is the old behaviour and the default. Rolls, $us, $mk and
  the $tu status loop all wait, so $daily, $dk and sphere games wait too.
* ``rolls only`` stops rolls, $us and $mk. The $tu loop keeps running, so
  $daily, $dk and sphere games go on during the hour.

Claims, snipes and kakera clicks on other people's rolls never waited for the
key limit, in either scope.

A pause belongs to one client. Each pause gets a generation number, so the
timer of an earlier pause cannot end a later one, and turning the switch off
ends a running pause at once.
"""

import datetime

SCOPE_EVERYTHING = "everything"
SCOPE_ROLLS_ONLY = "rolls only"
KEY_LIMIT_SCOPES = (SCOPE_EVERYTHING, SCOPE_ROLLS_ONLY)
DEFAULT_SCOPE = SCOPE_EVERYTHING

AREA_ROLLS = "rolls"
AREA_OTHER = "other"


def normalize_scope(value):
    text = str(value or "").strip().lower().replace("_", " ")
    return text if text in KEY_LIMIT_SCOPES else DEFAULT_SCOPE


def validate_key_limit_settings(data):
    value = (data or {}).get("key_limit_pause_scope", DEFAULT_SCOPE)
    if str(value or "").strip().lower().replace("_", " ") not in KEY_LIMIT_SCOPES:
        return ["Key limit pause scope must be everything or rolls only."]
    return []


def key_limit_blocks(client, area=AREA_OTHER):
    """Whether the running key-limit pause stops work of this area now."""
    if not getattr(client, "key_limit_hit", False):
        return False
    if area == AREA_ROLLS:
        return True
    return normalize_scope(getattr(client, "key_limit_pause_scope", DEFAULT_SCOPE)) == SCOPE_EVERYTHING


def _clock_text(moment):
    if moment is None:
        return ""
    try:
        local = moment.astimezone() if moment.tzinfo is not None else moment
    except (ValueError, OverflowError, OSError):
        local = moment
    return local.strftime("%H:%M")


def key_limit_pause_line(scope, account=None, resume_at=None):
    rolls_only = normalize_scope(scope) == SCOPE_ROLLS_ONLY
    if account is None and resume_at is None:
        if rolls_only:
            return "Key Limit Hit. Pausing rolls for 1h; $tu, $daily, $dk and sphere games go on."
        return "Key Limit Hit. Pausing 1h."
    where = " on {}".format(account) if account else ""
    until = ", resuming about {}".format(_clock_text(resume_at)) if resume_at is not None else ""
    what = "rolls for 1h" if rolls_only else "1h"
    rest = "; $tu, $daily, $dk and sphere games go on" if rolls_only else ""
    return 'Key Limit Hit{}. Pausing {}{}{}. Turn off "Pause on Key Limit" to resume now.'.format(
        where, what, until, rest)


def start_key_limit_pause(client, seconds, now=None, account=None):
    """Mark this client paused for ``seconds``; return (generation, line to log)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    client.key_limit_generation = int(getattr(client, "key_limit_generation", 0)) + 1
    client.key_limit_hit = True
    client.key_limit_resume_at = now + datetime.timedelta(seconds=max(0.0, float(seconds)))
    line = key_limit_pause_line(getattr(client, "key_limit_pause_scope", DEFAULT_SCOPE), account, client.key_limit_resume_at)
    return client.key_limit_generation, line


def end_key_limit_pause(client, generation=None):
    """End the running pause. A timer passes its own generation: a stale one changes nothing."""
    if not getattr(client, "key_limit_hit", False):
        return False
    if generation is not None and generation != getattr(client, "key_limit_generation", 0):
        return False
    client.key_limit_hit = False
    client.key_limit_resume_at = None
    return True


MAX_REMEMBERED_CHAOS_CHARACTERS = 5000


class ChaosKeyMemory:
    """Own characters last seen with 10+ keys.

    Once the hourly key limit is reached Mudae shows the limit line in place of
    the key count, so the card no longer says whether the character has them.
    """

    def __init__(self):
        self._names = {}

    @staticmethod
    def _key(name):
        return str(name or "").strip().casefold()

    def observe(self, name, has_chaos_key):
        key = self._key(name)
        if not key:
            return
        self._names.pop(key, None)
        if has_chaos_key:
            self._names[key] = True
            if len(self._names) > MAX_REMEMBERED_CHAOS_CHARACTERS:
                del self._names[next(iter(self._names))]

    def knows(self, name):
        return self._key(name) in self._names
