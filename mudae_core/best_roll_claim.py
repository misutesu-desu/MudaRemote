"""Claim the best roll when nothing meets the minimum (``claim_best_when_nothing_qualifies``).

When a batch of this account's own rolls ends and none of its rolls met the
normal claim rules, the bot may claim the highest-value roll that can still be
claimed. Off by default; with it off nothing changes.

A roll's claim button stays usable for ``CLAIM_WINDOW_SECONDS`` after the roll
appeared; ``CLAIM_SAFETY_MARGIN_SECONDS`` is kept for the click. Early rolls
expire while later ones are still coming, so:

* the best roll so far is claimed when it is about to expire only if the batch
  is over and the timing setting allows a claim now; otherwise it is let go and
  the next best one is tracked;
* when the batch is over (no rolling, then a short settle) the best roll still
  inside its window is claimed;
* best = highest kakera value, ties go to the newest roll.

A round stands down as soon as one of its rolls met the claim rules or the
account claimed a character, and it makes at most one claim action.

$rt: with no claim available the account may take the best roll with $rt, but
only by its own $rt settings: "Minimum Value for $rt" above 0 and the roll worth
at least that, "Use $rt Automatically" on and $rt available. With "Minimum Value
for $rt" at 0 the best roll is never taken with $rt. $rt and the click after it
need time, so while only $rt can take the roll it counts as expiring
``RESTORE_LEAD_SECONDS`` earlier, and $rt is not started with less than
``RESTORE_MIN_SECONDS`` left.

Pure logic (no Discord); ``mudae_bot.py`` wires it.
"""

import threading

# One claim window for the whole bot (the panic-window skip uses the same value).
from .claiming import CLAIM_WINDOW_SECONDS

SETTING = "claim_best_when_nothing_qualifies"
WHEN_SETTING = "claim_best_when"
FLOOR_SETTING = "claim_best_min_kakera"

CLAIM_SAFETY_MARGIN_SECONDS = 6
# After the batch ends, wait this long before the round counts as over.
ROUND_SETTLE_SECONDS = 3.0
# How often the round driver looks at the round.
DRIVER_STEP_SECONDS = 0.5
# $rt then the claim: the command, Mudae's check mark and the click.
RESTORE_LEAD_SECONDS = 10.0
RESTORE_MIN_SECONDS = 8.0

WHEN_LAST_ROUND = "last round"
WHEN_EVERY_ROUND = "every round"
WHENS = (WHEN_LAST_ROUND, WHEN_EVERY_ROUND)
DEFAULT_WHEN = WHEN_LAST_ROUND

OPEN = "open"
CLAIMING = "claiming"
DONE = "done"

# Why the best roll may not be taken with $rt.
RT_MIN_UNSET = "Minimum Value for $rt is 0"
RT_TOO_LATE = "too late in the roll's claim window for $rt"


def normalize_when(value):
    text = str(value or "").strip().lower().replace("_", " ")
    return WHEN_EVERY_ROUND if text == WHEN_EVERY_ROUND else DEFAULT_WHEN


def normalize_floor(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def validate_best_roll_settings(data):
    data = data or {}
    errors = []
    when = str(data.get(WHEN_SETTING, DEFAULT_WHEN) or "").strip().lower().replace("_", " ")
    if when and when not in WHENS:
        errors.append("Best roll timing must be last round or every round.")
    floor = data.get(FLOOR_SETTING, 0)
    if floor not in (None, ""):
        try:
            valid = not isinstance(floor, bool) and int(floor) >= 0
        except (TypeError, ValueError):
            valid = False
        if not valid:
            errors.append("Best roll minimum must be a whole number >= 0.")
    return errors


def claim_deadline(appeared_at, window=CLAIM_WINDOW_SECONDS, margin=CLAIM_SAFETY_MARGIN_SECONDS):
    """The last moment a click may still be started for a roll (monotonic seconds)."""
    return float(appeared_at) + float(window) - float(margin)


def is_last_round(*, now, claim_reset_at, next_batches):
    """Will no further roll batch finish before the claim reset?

    ``now`` and ``claim_reset_at`` are comparable times; ``next_batches`` holds
    ``(start, duration)`` for each next batch. An unknown claim reset or an
    unknown start is not the last round (the safer answer: no claim).
    """
    if claim_reset_at is None or now is None or claim_reset_at <= now:
        return False
    for start, duration in next_batches:
        if start is None:
            return False
        finish = start + duration if duration else start
        if finish < claim_reset_at:
            return False
    return True


def restore_blocker(*, rt_min_kakera, kakera, auto_rt_enabled, rt_available, rt_only_self_rolls=False,
                    own_roll=True, rt_in_flight=False, valuable_rt=False):
    """Why the best roll may not be taken with $rt, or None.

    ``rt_min_kakera`` and ``auto_rt_enabled`` are the account's $rt rule as
    ``mudae_core.claiming.restore_rule`` gives it: "Minimum Value for $rt" and
    "Use $rt Automatically", or, with ``valuable_rt`` ("Use $rt for a valuable
    roll") on, its "Worth at least" value and True. A minimum of 0 means never
    here (its fallback to "Minimum Value to Claim" cannot apply: the roll is
    below that minimum).
    """
    minimum = normalize_floor(rt_min_kakera)
    if minimum <= 0:
        return RT_MIN_UNSET
    if normalize_floor(kakera) < minimum:
        if valuable_rt:
            return "below the Worth at least value of {} ka".format(minimum)
        return "below the $rt minimum of {}".format(minimum)
    if not auto_rt_enabled:
        return "Use $rt Automatically is off"
    if not rt_available:
        return "no $rt available"
    if rt_only_self_rolls and not own_roll:
        return "Private Restore is on and it is not your roll"
    if rt_in_flight:
        return "a $rt is already being sent"
    return None


def expiry_lead(*, claim_available, restore_possible):
    """How much earlier a roll counts as expiring: only while $rt is the one way left."""
    return RESTORE_LEAD_SECONDS if (not claim_available and restore_possible) else 0.0


def restore_in_time(now, deadline, min_seconds=RESTORE_MIN_SECONDS):
    """Is there still time to send $rt and then click before ``deadline``?"""
    return float(deadline) - float(now) >= float(min_seconds)


class Candidate:
    __slots__ = ("message_id", "card", "kakera", "channel_id", "appeared_at")

    def __init__(self, message_id, card, kakera, channel_id, appeared_at):
        self.message_id = message_id
        self.card = str(card or "")
        self.kakera = normalize_floor(kakera)
        self.channel_id = channel_id
        self.appeared_at = float(appeared_at)

    @property
    def deadline(self):
        return claim_deadline(self.appeared_at)

    def rank(self):
        return (self.kakera, self.appeared_at)


class Decision:
    """What the driver should do now.

    kind: ``wait``, ``claim`` (claim ``candidate``, then call ``finish``),
    ``let_go`` (``candidate`` expired unclaimed), ``below_floor``, ``not_now``
    (the timing setting does not allow a claim), ``stand_down`` (a roll met the
    claim rules), ``empty`` (nothing to claim) or ``idle`` (no open round).
    """

    __slots__ = ("kind", "candidate", "reason")

    def __init__(self, kind, candidate=None, reason=""):
        self.kind = kind
        self.candidate = candidate
        self.reason = reason

    def __repr__(self):
        return "Decision({!r}, {!r})".format(self.kind, getattr(self.candidate, "card", None))


class _Round:
    __slots__ = ("number", "state", "candidates", "qualified", "driver_started", "quiet_since", "below_floor")

    def __init__(self, number):
        self.number = number
        self.state = OPEN
        self.candidates = {}
        self.qualified = ""
        self.driver_started = False
        self.quiet_since = None
        self.below_floor = None


class BestRollBoard:
    """Thread-safe rounds, one per key (the bot uses one key per account)."""

    def __init__(self, *, settle_seconds=None):
        self._lock = threading.Lock()
        self._rounds = {}
        self._numbers = {}
        self.settle_seconds = float(ROUND_SETTLE_SECONDS if settle_seconds is None else settle_seconds)

    def _open(self, key):
        current = self._rounds.get(key)
        if current is None or current.state == DONE:
            number = self._numbers.get(key, 0) + 1
            self._numbers[key] = number
            current = _Round(number)
            self._rounds[key] = current
        return current

    @staticmethod
    def _start_driver(current):
        if current.driver_started:
            return False
        current.driver_started = True
        return True

    def round_number(self, key):
        with self._lock:
            current = self._rounds.get(key)
            return current.number if current is not None else 0

    def state(self, key):
        with self._lock:
            current = self._rounds.get(key)
            return current.state if current is not None else None

    def is_open(self, key):
        return self.state(key) == OPEN

    def add(self, key, candidate, *, floor=0):
        """Keep a roll that did not qualify. True when the caller must start the round driver."""
        with self._lock:
            current = self._open(key)
            if current.state != OPEN:
                return False
            if candidate.kakera < normalize_floor(floor):
                best = current.below_floor
                if best is None or candidate.rank() >= best.rank():
                    current.below_floor = candidate
            else:
                current.candidates[candidate.message_id] = candidate
            current.quiet_since = None
            return self._start_driver(current)

    def mark_qualified(self, key, why="a roll met the claim rules"):
        """A roll met the normal claim rules: the round stands down. True when the caller must start the driver."""
        with self._lock:
            current = self._open(key)
            if current.state != OPEN:
                return False
            if not current.qualified:
                current.qualified = str(why or "a roll met the claim rules")
            current.quiet_since = None
            return self._start_driver(current)

    def note_claimed(self, key, why="a character was claimed"):
        """The account claimed a character: an open round stands down (no new round opens)."""
        with self._lock:
            current = self._rounds.get(key)
            if current is None or current.state != OPEN:
                return False
            if not current.qualified:
                current.qualified = str(why)
            return True

    def step(self, key, now, *, rolling, policy_allows, exclude=None, lead=0.0):
        """One look at the round. ``exclude(candidate)`` gives a reason to drop it, or None.

        ``lead``: seconds before its deadline a roll already counts as
        expiring (see ``expiry_lead``). Returning ``claim`` moves the round to
        ``claiming`` (its single claim action); the caller then calls ``finish``.
        """
        with self._lock:
            current = self._rounds.get(key)
            if current is None or current.state != OPEN:
                return Decision("idle")
            if rolling:
                current.quiet_since = None
            elif current.quiet_since is None:
                current.quiet_since = now
            settled = (not rolling and current.quiet_since is not None
                       and now - current.quiet_since >= self.settle_seconds)
            if current.qualified:
                # Stay open until the batch is over, so its later rolls join this round.
                current.candidates.clear()
                if not settled:
                    return Decision("wait")
                current.state = DONE
                return Decision("stand_down", reason=current.qualified)
            if exclude is not None:
                for message_id, candidate in list(current.candidates.items()):
                    try:
                        reason = exclude(candidate)
                    except Exception:
                        reason = "could not be checked"
                    if reason:
                        current.candidates.pop(message_id, None)
            ranked = sorted(current.candidates.values(), key=Candidate.rank, reverse=True)
            best = ranked[0] if ranked else None
            best_expired = False
            lead = max(0.0, float(lead or 0.0))
            for candidate in ranked:
                if now >= candidate.deadline - lead:
                    current.candidates.pop(candidate.message_id, None)
                    best_expired = best_expired or candidate is best
            if best_expired:
                # Claim the best roll now only when no later roll can still beat it.
                if not rolling and policy_allows:
                    current.state = CLAIMING
                    return Decision("claim", best, "about to expire")
                return Decision("let_go", best, "expired")
            if not settled:
                return Decision("wait")
            live = sorted(current.candidates.values(), key=Candidate.rank, reverse=True)
            if not live:
                current.state = DONE
                if current.below_floor is not None:
                    return Decision("below_floor", current.below_floor, "below the floor")
                return Decision("empty")
            if not policy_allows:
                current.state = DONE
                return Decision("not_now", live[0], "not the last round before the claim reset")
            current.state = CLAIMING
            return Decision("claim", live[0], "batch over")

    def finish(self, key):
        """After the round's claim action (sent or not): the round is done."""
        with self._lock:
            current = self._rounds.get(key)
            if current is None or current.state != CLAIMING:
                return False
            current.state = DONE
            return True

    def close(self, key):
        with self._lock:
            current = self._rounds.get(key)
            if current is not None and current.state in (OPEN, CLAIMING):
                current.state = DONE


_PREFIX = "Nothing met the minimum this round"


def claiming_line(card, kakera):
    return "{}: claiming the best roll, {} ({} ka).".format(_PREFIX, card, kakera)


def restore_claiming_line(card, kakera):
    return "{} and the claim is used: claiming the best roll with $rt, {} ({} ka).".format(_PREFIX, card, kakera)


def let_go_line(card, kakera):
    return "{}: let {} ({} ka) go, its claim window closed.".format(_PREFIX, card, kakera)


def below_floor_line(card, kakera, floor):
    return "{}: skipped {} ({} ka), below the best roll minimum of {}.".format(_PREFIX, card, kakera, floor)


def not_now_line(card, kakera):
    return "{}: not claiming {} ({} ka), not the last round before the claim reset.".format(_PREFIX, card, kakera)


def not_claiming_line(card, kakera, reason):
    return "{}: not claiming {} ({} ka), {}.".format(_PREFIX, card, kakera, reason)


def restore_not_used_line(card, kakera, reason):
    return "{}: not claiming {} ({} ka), the claim is used and $rt was not used: {}.".format(
        _PREFIX, card, kakera, reason)
