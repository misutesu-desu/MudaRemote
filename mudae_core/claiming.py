"""Pure helpers for interpreting Mudae claim outcomes and cooldowns."""

from dataclasses import dataclass
import datetime
from enum import Enum
import re
from typing import Iterable, Optional


class ClaimOutcome(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class ClaimEvidence:
    outcome: ClaimOutcome
    winner: Optional[str] = None
    source: str = "none"


def _is_success_button_style(button: object) -> bool:
    style = getattr(button, "style", None)
    return bool(
        style is not None
        and (
            getattr(style, "value", None) == 3
            or str(style).casefold().endswith("success")
            or str(style) == "3"
        )
    )


# Discord names a Unicode button emoji by its character, so a typed name such
# as blue_heart never matches. Map the hearts people copy from Discord.
CLAIM_EMOJI_SHORTCODES = {
    "heart": "❤️", "red_heart": "❤️", "hearts": "♥️",
    "orange_heart": "🧡", "yellow_heart": "💛", "green_heart": "💚",
    "blue_heart": "💙", "light_blue_heart": "🩵", "purple_heart": "💜",
    "black_heart": "🖤", "white_heart": "🤍", "brown_heart": "🤎", "pink_heart": "🩷",
    "grey_heart": "🩶", "gray_heart": "🩶", "sparkling_heart": "💖", "heartpulse": "💗",
    "cupid": "💘", "heartbeat": "💓", "two_hearts": "💕", "revolving_hearts": "💞",
    "gift_heart": "💝", "heart_decoration": "💟", "heart_exclamation": "❣️",
    "heart_on_fire": "❤️‍🔥", "mending_heart": "❤️‍🩹", "love_letter": "💌",
    "bride_with_veil": "👰", "person_with_veil": "👰", "woman_with_veil": "👰‍♀️",
    "man_with_veil": "👰‍♂️",
}


def expand_claim_emojis(claim_emojis: Iterable[object]) -> list:
    """Return the configured claim emojis plus the forms Discord may report.

    Adds the character for a typed shortcode (blue_heart, :blue_heart:) and
    the spelling with and without the U+FE0F variation selector, so a heart
    matches however it was entered.
    """
    expanded = []

    def add(value):
        if value and value not in expanded:
            expanded.append(value)

    for item in claim_emojis or ():
        text = str(item or "").strip()
        if not text:
            continue
        add(text)
        name_match = re.fullmatch(r"<a?:([^:\s]+):\d+>", text)
        if name_match is None:
            name_match = re.fullmatch(r":([^:\s]+):", text)
        if name_match:
            add(name_match.group(1))
        mapped = CLAIM_EMOJI_SHORTCODES.get(text.strip(":").casefold())
        for value in (text, mapped):
            if value:
                add(value)
                add(value.replace("️", ""))
                if len(value) == 1:
                    add(value + "️")
    return expanded


def has_free_claim_button(components: object, claim_emojis: Iterable[object]) -> bool:
    """Detect Mudae's green claim button, which does not consume a claim right."""
    allowed = {str(emoji) for emoji in claim_emojis}
    for component in components or ():
        for button in getattr(component, "children", ()) or ():
            if getattr(button, "disabled", False):
                continue
            emoji = getattr(getattr(button, "emoji", None), "name", None)
            if emoji is not None and str(emoji) in allowed and _is_success_button_style(button):
                return True
    return False


def normalize_external_text(value: object) -> str:
    """Normalize Discord/Mudae text without depending on a specific markdown style."""
    text = str(value or "")
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"<@!?(\d+)>", r" user-\1 ", text)
    text = re.sub(r"[*_~`>|]+", " ", text)
    text = re.sub(r"[^\w]+", " ", text.casefold(), flags=re.UNICODE)
    return " ".join(text.split())


def _contains_normalized(haystack: str, needle: object) -> bool:
    normalized = normalize_external_text(needle).strip()
    if not normalized:
        return False
    return " {} ".format(normalized) in " {} ".format(haystack)


def identity_matches(value: object, identities: Iterable[object], user_id: Optional[int] = None) -> bool:
    normalized = normalize_external_text(value)
    if user_id is not None and _contains_normalized(normalized, "user-{}".format(user_id)):
        return True
    return any(_contains_normalized(normalized, identity) for identity in identities if identity)


def classify_claim_text(
    content: object,
    character_name: object,
    identities: Iterable[object],
    user_id: Optional[int] = None,
) -> ClaimEvidence:
    """Require a completed ownership statement and identify its actual claimant."""
    raw = str(content or "")
    character = normalize_external_text(character_name)
    if not character or not _contains_normalized(normalize_external_text(raw), character):
        return ClaimEvidence(ClaimOutcome.INCONCLUSIVE)

    def plain_text(value):
        text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", str(value))
        return re.sub(r"[*~`]", "", text).strip()

    character_pattern = re.escape(plain_text(character_name))
    owner_pattern = r"(?P<owner><@!?\d+>|[^<>\n!?]+?)"
    # Match the relationship, not arbitrary mentions elsewhere in the message.
    # Punctuation ends a confirmation; a following wish ping is not its owner.
    patterns = (
        rf"{owner_pattern} and {character_pattern} are now married",
        rf"{character_pattern} and {owner_pattern} are now married",
        rf"{owner_pattern} (?<!not )(?<!never )(?<!n't )(?:has claimed|claimed) {character_pattern}",
        rf"{owner_pattern} (?:se casou com|casou com|se casó con|a épousé) {character_pattern}",
        rf"{owner_pattern} e {character_pattern} (?:agora estão casados|estão agora casados)",
        rf"{owner_pattern} et {character_pattern} sont (?:maintenant |désormais )?mariés",
        rf"{owner_pattern} y {character_pattern} (?:ahora están casados|están ahora casados)",
    )
    owner_last_patterns = (
        rf"{character_pattern} (?:belongs to|is now married to|was claimed by|has been claimed by) {owner_pattern}",
        rf"{character_pattern} (?:foi reclamado por|foi reclamada por|foi reivindicado por|foi reivindicada por) {owner_pattern}",
    )
    own_names = {normalize_external_text(identity) for identity in identities if identity}
    own_names.discard(character)
    for line in raw.splitlines():
        # Prompts and quoted announcements do not confirm a new claim.
        if line.lstrip().startswith(">") or "?" in line:
            continue
        text = plain_text(line)
        match = next(
            (match for pattern in patterns
             if (match := re.match(rf"^{pattern}(?:[!.]|$)", text, flags=re.IGNORECASE))),
            None,
        )
        if match is None:
            match = next(
                (match for pattern in owner_last_patterns
                 if (match := re.fullmatch(rf"{pattern}[!.]*", text, flags=re.IGNORECASE))),
                None,
            )
        if match is None:
            continue
        owner = match.group("owner").strip()
        normalized_owner = normalize_external_text(owner)
        mention = re.fullmatch(r"<@!?(\d+)>", owner)
        if mention:
            is_self = user_id is not None and int(mention.group(1)) == user_id
        else:
            is_self = normalized_owner in own_names
        if not normalized_owner:
            continue
        return ClaimEvidence(
            ClaimOutcome.SUCCESS if is_self else ClaimOutcome.FAILURE,
            winner=None if is_self else owner,
            source="confirmation-text",
        )
    return ClaimEvidence(ClaimOutcome.INCONCLUSIVE)


def is_claim_announcement_for_character(content: object, character_name: object) -> bool:
    """Return whether a Mudae message announces that the character was claimed."""
    normalized = normalize_external_text(content)
    character = normalize_external_text(character_name)
    if not character or not _contains_normalized(normalized, character):
        return False

    # Forcedivorce prompts also contain relationship wording, but they are not
    # new claims and must never start another release cycle.
    excluded_markers = (
        "force the divorce",
        "forcedivorce",
        "belongs to",
        "divorced",
    )
    if any(marker in normalized for marker in excluded_markers):
        return False

    claim_markers = (
        "are now married",
        "is now married",
        "has claimed",
        " claimed ",
        "casou",
        "casado",
        "reclamado",
        "marie",
        "mariee",
        "epous",
        "se caso",
    )
    padded = " {} ".format(normalized)
    return any(marker in padded for marker in claim_markers)


def classify_claim_owner(
    owner: object,
    identities: Iterable[object],
    user_id: Optional[int] = None,
) -> ClaimEvidence:
    """Treat an owner on the edited character embed as authoritative evidence."""
    if not owner:
        return ClaimEvidence(ClaimOutcome.INCONCLUSIVE)
    if identity_matches(owner, identities, user_id=user_id):
        return ClaimEvidence(ClaimOutcome.SUCCESS, source="character-owner")
    return ClaimEvidence(ClaimOutcome.FAILURE, winner=str(owner), source="character-owner")


def cooldown_deadline(
    now: datetime.datetime,
    minutes: int,
    safety_seconds: float = 2.0,
) -> datetime.datetime:
    """Build a timezone-preserving deadline without truncating seconds early."""
    return now + datetime.timedelta(minutes=max(0, int(minutes)), seconds=max(0.0, safety_seconds))


def basic_panic_claim_fallback_is_active(
    enabled: bool,
    claim_right_available: bool,
    next_claim_reset_at_utc: Optional[datetime.datetime],
    now_utc: Optional[datetime.datetime] = None,
    final_round_minutes: int = 60,
) -> bool:
    """Whether the configured basic panic fallback is active in the final claim round."""
    if not enabled or not claim_right_available or next_claim_reset_at_utc is None:
        return False
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    remaining_seconds = (next_claim_reset_at_utc - now).total_seconds()
    return 0 < remaining_seconds <= max(0, int(final_round_minutes)) * 60


def can_spend_restore_on_character(
    kakera_value: int,
    minimum_kakera: int,
    is_wishlist_target: bool,
    restore_for_wishlist: bool,
) -> bool:
    """Keep a panic claim's relaxed value floor from spending $rt on any card."""
    if is_wishlist_target and restore_for_wishlist:
        return True
    return int(kakera_value or 0) >= max(0, int(minimum_kakera or 0))


# "Use $rt for a valuable roll": off by default. When on, it is the $rt rule:
# a roll worth at least its minimum is claimed with $rt once the claim is used.
# When off (or absent in an older preset) auto_rt_enabled / rt_min_kakera apply
# exactly as before.
VALUABLE_RT_SETTING = "rt_valuable_roll_enabled"
VALUABLE_RT_MIN_SETTING = "rt_valuable_roll_min_kakera"
VALUABLE_RT_DEFAULT_MIN = 300
VALUABLE_RT_LABEL = "Use $rt for a valuable roll"


def valuable_rt_settings(data):
    """Return (enabled, minimum) of the valuable-roll $rt rule from a preset."""
    data = data or {}
    enabled = bool(data.get(VALUABLE_RT_SETTING, False))
    try:
        minimum = int(data.get(VALUABLE_RT_MIN_SETTING, VALUABLE_RT_DEFAULT_MIN))
    except (TypeError, ValueError):
        minimum = VALUABLE_RT_DEFAULT_MIN
    return enabled, max(0, minimum)


def validate_valuable_rt_settings(data):
    errors = []
    data = data or {}
    if VALUABLE_RT_SETTING in data and not isinstance(data.get(VALUABLE_RT_SETTING), bool):
        errors.append("Use $rt for a valuable roll must be true or false.")
    if VALUABLE_RT_MIN_SETTING in data:
        value = data.get(VALUABLE_RT_MIN_SETTING)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append("Worth at least (kakera) for $rt must be a whole number of at least 0.")
    return errors


def restore_rule(*, auto_rt_enabled, rt_min_kakera, valuable_on=False, valuable_min=VALUABLE_RT_DEFAULT_MIN):
    """Return (automatic, explicit_minimum): may the bot send $rt by itself, and from what value.

    With the valuable-roll rule on, $rt is sent for a roll worth at least its
    minimum whatever auto_rt_enabled says. Off: the older rule (an explicit
    minimum of 0 means Minimum Value to Claim)."""
    if valuable_on:
        try:
            minimum = int(valuable_min)
        except (TypeError, ValueError):
            minimum = VALUABLE_RT_DEFAULT_MIN
        return True, max(0, minimum)
    try:
        minimum = int(rt_min_kakera or 0)
    except (TypeError, ValueError):
        minimum = 0
    return bool(auto_rt_enabled), max(0, minimum)


def valuable_rt_line(card, kakera_value, minimum):
    """One log line: why $rt is sent now."""
    return "Using $rt for {} ({} ka): the claim is used and it is worth at least {} ka ({}).".format(
        card, int(kakera_value or 0), int(minimum or 0), VALUABLE_RT_LABEL)


def restore_skip_reason(
    *,
    auto_rt_enabled,
    rt_available,
    kakera_value,
    restore_minimum,
    is_wishlist_target=False,
    restore_for_wishlist=False,
    is_snipe=False,
    rt_only_self_rolls=False,
    valuable_rt=False,
):
    """Why $rt is not spent on a wanted card while the claim is used, or None."""
    if not rt_available:
        return "no $rt available"
    if not auto_rt_enabled and not valuable_rt:
        return "Use $rt Automatically is off"
    if is_snipe and rt_only_self_rolls:
        return "Private Restore is on and it is not your roll"
    if not can_spend_restore_on_character(kakera_value, restore_minimum, is_wishlist_target, restore_for_wishlist):
        if valuable_rt:
            return "below the Worth at least value of {} ka".format(max(0, int(restore_minimum or 0)))
        return "below the $rt minimum of {}".format(max(0, int(restore_minimum or 0)))
    return None


def rt_not_used_line(card, kakera_value, reason):
    """One log line: a wanted card was left because $rt was not used, and why."""
    return "Not claiming {} ({} ka): the claim is used and $rt was not used: {}.".format(
        card, int(kakera_value or 0), reason)


def snipe_owner_allowed(owner_id, owner_name, only_from, never_from) -> bool:
    """Check a roll owner against the snipe target list and the ignore list."""
    owner = set()
    if owner_id is not None:
        owner.add(str(owner_id))
    if owner_name:
        owner.add(str(owner_name).strip().casefold())
    if never_from and owner & set(never_from):
        return False
    if only_from and not owner & set(only_from):
        return False
    return True


# A roll's claim button stays usable for about this long after the roll appears.
CLAIM_WINDOW_SECONDS = 45


def roll_age_seconds(created_at: object, now: Optional[datetime.datetime] = None) -> Optional[float]:
    """Seconds since a roll appeared, or None when its time is unknown."""
    if not isinstance(created_at, datetime.datetime) or created_at.tzinfo is None:
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return max(0.0, (now - created_at).total_seconds())


# How long a claim waits for a better character before it is spent.
CLAIM_PRIORITY_WAIT_DEFAULT = 30
CLAIM_PRIORITY_WAIT_MAX = CLAIM_WINDOW_SECONDS
# Time left for the click itself before the button or the claim round runs out.
CLAIM_PRIORITY_MARGIN_SECONDS = 2.0


@dataclass(frozen=True)
class ClaimCandidate:
    """A roll the claim rules want, kept until the best one can be chosen."""
    message: object
    name: str
    value: int
    is_series: bool = False
    is_snipe: bool = False


def claim_priority_delay(wait: float, account_delay: float = 0.0, seconds_to_reset: Optional[float] = None) -> float:
    """Seconds between the first candidate and the choice.

    The account's own snipe delay is added, so accounts that share a channel
    keep taking turns. The first candidate must still have its button, and a
    claim that is ready must not be carried past its reset.
    """
    delay = min(wait + max(0.0, account_delay), CLAIM_WINDOW_SECONDS - CLAIM_PRIORITY_MARGIN_SECONDS)
    if seconds_to_reset is not None:
        delay = min(delay, seconds_to_reset - CLAIM_PRIORITY_MARGIN_SECONDS)
    return max(0.0, delay)


def order_claim_candidates(candidates: Iterable[ClaimCandidate]) -> list:
    """Series first, then the highest value; the newest roll wins a tie."""
    return sorted(candidates, key=lambda item: (item.is_series, item.value, item.message.id), reverse=True)


def claim_priority_line(ordered: list) -> str:
    best = ordered[0]
    line = f"Claim priority: chose {best.name} ({best.value} ka{', series' if best.is_series else ''})"
    if len(ordered) == 1:
        return line + ", the only candidate."
    shown = ", ".join(f"{item.name} ({item.value} ka)" for item in ordered[1:6])
    more = f" and {len(ordered) - 6} more" if len(ordered) > 6 else ""
    return f"{line} over {shown}{more}."


def hybrid_defers_roll(hybrid_window: bool, meets_own_minimum: bool) -> bool:
    """Whether Hybrid Smart Panic Claim may hold a roll until the batch ends.

    A roll that meets the account's own claim rules is claimed at once, as it
    is outside the panic window: waiting for the end of a batch outlives the
    roll's claim window or lets a worse roll be taken first. Only what the
    account would not claim on its own rules (the panic fallback below the
    minimum) waits.
    """
    return bool(hybrid_window and not meets_own_minimum)


def window_closed_line(card: str, age: float) -> str:
    return f"Not claiming {card}: its claim window closed {float(age):.0f}s after it was rolled."
