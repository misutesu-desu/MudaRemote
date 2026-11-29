"""What the "Pause on Key Limit" hour stops.

``key_limit_pause_scope`` picks it per profile:

* ``everything`` is the old behaviour and the default. Rolls, $us, $mk and
  the $tu status loop all wait, so $daily, $dk and sphere games wait too.
* ``rolls only`` stops rolls, $us and $mk. The $tu loop keeps running, so
  $daily, $dk and sphere games go on during the hour.

Claims, snipes and kakera clicks on other people's rolls never waited for the
key limit, in either scope.
"""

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


def key_limit_pause_line(scope):
    if normalize_scope(scope) == SCOPE_ROLLS_ONLY:
        return "Key Limit Hit. Pausing rolls for 1h; $tu, $daily, $dk and sphere games go on."
    return "Key Limit Hit. Pausing 1h."
