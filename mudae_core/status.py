"""Status freshness helpers used to minimize physical Mudae ``$tu`` queries."""

from collections import OrderedDict
from dataclasses import dataclass, field
import datetime
import math
import re
import threading
import time
import unicodedata
from typing import Optional


STATUS_FIELDS = frozenset(("claim", "rolls", "rt", "power", "dk", "points"))
TU_FAILURE_BACKOFF_SECONDS = (30.0, 60.0, 120.0, 300.0, 600.0, 900.0)
TU_CACHE_TTL_SECONDS = 30.0 * 60.0


@dataclass(frozen=True)
class ServerResetSnapshot:
    server_id: int
    observed_at_utc: datetime.datetime
    roll_reset_at_utc: datetime.datetime = None
    observed_fields: frozenset = frozenset()


class ServerResetCoordinator:
    """Stores shared reset boundaries learned passively from server ``$tu`` output."""

    def __init__(self, message_limit=2000):
        self._lock = threading.RLock()
        self._snapshots = {}
        self._seen_messages = OrderedDict()
        self._message_limit = max(1, int(message_limit))

    def observe(
        self,
        server_id,
        message_id,
        observed_at_utc,
        roll_reset_at_utc=None,
    ):
        """Record one status message and return ``(snapshot, changed)``."""
        if server_id is None or message_id is None:
            return None, False
        if roll_reset_at_utc is None:
            return self.snapshot(server_id), False
        with self._lock:
            if message_id in self._seen_messages:
                return self._snapshots.get(server_id), False
            self._seen_messages[message_id] = None
            while len(self._seen_messages) > self._message_limit:
                self._seen_messages.popitem(last=False)

            previous = self._snapshots.get(server_id)
            observed_fields = frozenset(
                field for field, value in (("rolls", roll_reset_at_utc),)
                if value is not None
            )
            snapshot = ServerResetSnapshot(
                server_id=int(server_id),
                observed_at_utc=observed_at_utc,
                roll_reset_at_utc=(
                    roll_reset_at_utc
                    if roll_reset_at_utc is not None
                    else getattr(previous, "roll_reset_at_utc", None)
                ),
                observed_fields=observed_fields,
            )
            self._snapshots[server_id] = snapshot
            return snapshot, True

    def snapshot(self, server_id):
        with self._lock:
            return self._snapshots.get(server_id)


SNAP_RESET_MINUTE_SECONDS = 5 * 60


def snap_to_reset_minute(boundary_utc, minute, now_utc=None, max_offset_seconds=SNAP_RESET_MINUTE_SECONDS):
    """Move a minute-rounded ``$tu`` deadline onto the server's configured reset minute.

    Only a nearby, still-future boundary is moved; anything else is returned as is.
    """
    if boundary_utc is None or minute is None:
        return boundary_utc
    try:
        minute = int(minute)
    except (TypeError, ValueError):
        return boundary_utc
    if not 0 <= minute <= 59:
        return boundary_utc
    base = boundary_utc.replace(minute=minute, second=0, microsecond=0)
    hour = datetime.timedelta(hours=1)
    snapped = min((base - hour, base, base + hour), key=lambda value: abs((value - boundary_utc).total_seconds()))
    if abs((snapped - boundary_utc).total_seconds()) > max_offset_seconds:
        return boundary_utc
    if now_utc is not None and snapped <= now_utc:
        return boundary_utc
    return snapped


@dataclass
class ResetAnchor:
    """A locally-predictable periodic reset schedule.

    ``$tu`` exposes timers rounded to minutes, so a raw future deadline is not
    a reliable identity for an interval.  This object keeps the first trusted
    boundary as an anchor and derives every later boundary from its configured
    interval.  Small later timer refinements are observations of that same
    schedule, not new cycles.
    """

    name: str
    interval_minutes: float
    anchor_at_utc: datetime.datetime = None
    next_boundary_at_utc: datetime.datetime = None
    next_boundary_index: int = 0
    confidence: bool = False
    authoritative_minute: Optional[int] = None
    # The server's reset minute for an interval longer than an hour (claims):
    # observations are pinned to it instead of the minute-rounded timer.
    snap_minute: Optional[int] = None

    def __post_init__(self):
        if self.authoritative_minute is not None:
            try:
                self.authoritative_minute = int(self.authoritative_minute)
            except (TypeError, ValueError):
                self.authoritative_minute = None

    def _calculate_authoritative_boundary(self, ref_utc):
        if self.authoritative_minute is None or ref_utc is None:
            return None, None
        minute = int(self.authoritative_minute)
        same_hour_boundary = ref_utc.replace(minute=minute, second=0, microsecond=0)
        if same_hour_boundary <= ref_utc:
            next_boundary = same_hour_boundary + datetime.timedelta(seconds=self.interval_seconds)
            anchor_boundary = same_hour_boundary
        else:
            next_boundary = same_hour_boundary
            anchor_boundary = same_hour_boundary - datetime.timedelta(seconds=self.interval_seconds)
        return anchor_boundary, next_boundary

    @property
    def interval_seconds(self):
        return max(1.0, float(self.interval_minutes or 0) * 60.0)

    def cycle_id_for_boundary(self, index=None):
        if self.anchor_at_utc is None:
            return None
        index = self.next_boundary_index if index is None else int(index)
        return (self.name, int(self.anchor_at_utc.timestamp()), index)

    def successor_cycle_id(self, cycle_id):
        if cycle_id is None:
            return None
        if isinstance(cycle_id, tuple) and len(cycle_id) >= 3 and cycle_id[0] == self.name:
            parts = list(cycle_id)
            parts[-1] = int(parts[-1]) + 1
            return tuple(parts)
        return None

    def observe(self, proposed_boundary_utc, observed_at_utc=None, *, tolerance_seconds=125.0,
                private_roll_count=False):
        """Accept a trusted future boundary and return ``(changed, refined)``.

        A difference inside the display/transport tolerance deliberately does
        not replace the anchor: retaining the anchor keeps daily-roll and
        humanization state attached to the same logical cycle.  A material
        disagreement safely starts a new authoritative schedule.
        """
        # A fresh private count may already belong to the following interval
        # while our minute-rounded/configured boundary is still imminent.
        # Consume that boundary without predicting another refill. Peer timers
        # alone cannot establish which interval this account's count belongs to.
        if (private_roll_count and self.name == "roll"
                and proposed_boundary_utc is not None and observed_at_utc is not None
                and self.next_boundary_at_utc is not None
                and 0 < (self.next_boundary_at_utc - observed_at_utc).total_seconds() <= tolerance_seconds
                and abs((proposed_boundary_utc - self.next_boundary_at_utc).total_seconds()
                        - self.interval_seconds) <= tolerance_seconds):
            self.advance_through(self.next_boundary_at_utc)

        if self.authoritative_minute is not None:
            ref_utc = observed_at_utc or proposed_boundary_utc
            if ref_utc is not None and (self.anchor_at_utc is None or self.next_boundary_at_utc is None):
                self.anchor_at_utc, self.next_boundary_at_utc = self._calculate_authoritative_boundary(ref_utc)
                self.next_boundary_index = 1
                self.confidence = True
                return True, False
            if self.next_boundary_at_utc is not None and ref_utc is not None:
                while self.next_boundary_at_utc <= ref_utc:
                    self.next_boundary_at_utc += datetime.timedelta(seconds=self.interval_seconds)
                    self.next_boundary_index += 1
            self.confidence = True
            return False, False

        if proposed_boundary_utc is None:
            return False, False
        proposed_boundary_utc = snap_to_reset_minute(proposed_boundary_utc, self.snap_minute, observed_at_utc)
        if self.anchor_at_utc is None or self.next_boundary_at_utc is None:
            self.anchor_at_utc = proposed_boundary_utc
            self.next_boundary_at_utc = proposed_boundary_utc
            self.next_boundary_index = 0
            self.confidence = True
            return True, False

        expected = self.next_boundary_at_utc
        if abs((proposed_boundary_utc - expected).total_seconds()) <= float(tolerance_seconds):
            self.confidence = True
            return False, True

        # A snapshot immediately after an already-known boundary normally
        # reports the following interval.  Advance the local schedule first
        # so that observation does not manufacture a fake cycle.
        while expected <= (observed_at_utc or proposed_boundary_utc):
            expected += datetime.timedelta(seconds=self.interval_seconds)
            self.next_boundary_index += 1
        if abs((proposed_boundary_utc - expected).total_seconds()) <= float(tolerance_seconds):
            self.next_boundary_at_utc = expected
            self.confidence = True
            return False, True

        self.anchor_at_utc = proposed_boundary_utc
        self.next_boundary_at_utc = proposed_boundary_utc
        self.next_boundary_index = 0
        self.confidence = True
        return True, False

    def adopt_minute(self, minute, now_utc, *, tolerance_seconds=125.0):
        """Pin this schedule to a reset minute learnt while running; returns True on a re-anchor.

        A boundary already within the timer tolerance of that minute is only
        moved onto it (same anchor, same cycle ids); a farther one starts a new
        authoritative schedule, as a material ``observe`` disagreement does.
        """
        try:
            minute = int(minute)
        except (TypeError, ValueError):
            return False
        if not 0 <= minute <= 59:
            return False
        self.authoritative_minute = minute
        if self.snap_minute is not None:
            self.snap_minute = minute
        if self.anchor_at_utc is None or self.next_boundary_at_utc is None:
            if now_utc is None:
                return False
            self.anchor_at_utc, self.next_boundary_at_utc = self._calculate_authoritative_boundary(now_utc)
            self.next_boundary_index = 1
            self.confidence = True
            return True
        current = self.next_boundary_at_utc
        base = current.replace(minute=minute, second=0, microsecond=0)
        hour = datetime.timedelta(hours=1)
        nearest = min((base - hour, base, base + hour), key=lambda value: abs((value - current).total_seconds()))
        if abs((nearest - current).total_seconds()) <= float(tolerance_seconds) and (now_utc is None or nearest > now_utc):
            self.next_boundary_at_utc = nearest
            self.confidence = True
            return False
        if now_utc is None:
            return False
        self.anchor_at_utc, self.next_boundary_at_utc = self._calculate_authoritative_boundary(now_utc)
        self.next_boundary_index = 1
        self.confidence = True
        return True

    def advance_through(self, now_utc):
        """Advance locally through passed boundaries and return their cycles."""
        if self.authoritative_minute is not None and (self.anchor_at_utc is None or self.next_boundary_at_utc is None) and now_utc is not None:
            self.anchor_at_utc, self.next_boundary_at_utc = self._calculate_authoritative_boundary(now_utc)
            self.next_boundary_index = 1
            self.confidence = True
        if not self.confidence or self.next_boundary_at_utc is None or now_utc is None:
            return []
        advanced = []
        while now_utc >= self.next_boundary_at_utc:
            advanced.append((self.cycle_id_for_boundary(), self.next_boundary_at_utc))
            self.next_boundary_at_utc += datetime.timedelta(seconds=self.interval_seconds)
            self.next_boundary_index += 1
        return advanced


_CLAIM_DENIED_COOLDOWN_RE = re.compile(
    r"(?:"
    r"can(?:not|'t)\s+(?:claim|marry)"
    r"|nao\s+pode[^\n]{0,80}?(?:casar|reclamar)"
    r"|no\s+puedes[^\n]{0,80}?(?:reclamar|casarte)"
    r"|ne\s+pouvez\s+pas[^\n]{0,80}?(?:marier|reclamer)"
    r")[^\n]{0,160}?\*{0,2}(?:(\d+)\s*h)?\s*(\d+)\*{0,2}\s*min\b",
    re.IGNORECASE,
)


def _fold_status_text(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    ).casefold()


def status_message_addresses_identity(content, identities, user_id=None):
    """Return whether a Mudae status line explicitly addresses one identity."""
    text = str(content or "")
    if user_id is not None and (
        "<@{}>".format(user_id) in text
        or "<@!{}>".format(user_id) in text
    ):
        return True

    identity_keys = {
        str(identity).strip().casefold()
        for identity in identities or ()
        if str(identity or "").strip()
    }
    if not identity_keys:
        return False

    bold_match = re.match(r"^\s*\*\*([^*]+)\*\*", text)
    if bold_match:
        addressed_name = bold_match.group(1)
    else:
        plain_match = re.match(r"^\s*([^,\n]{1,80})\s*,", text)
        addressed_name = plain_match.group(1).strip(" *_`~") if plain_match else ""
    return addressed_name.strip().casefold() in identity_keys


def parse_claim_denied_cooldown(content):
    """Return minutes for an explicit localized claim denial, else ``None``."""
    match = _CLAIM_DENIED_COOLDOWN_RE.search(_fold_status_text(content))
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    return hours * 60 + minutes


_NO_SAVED_ROLLS_RE = re.compile(
    r"\byou (?:don.?t|do not) have (?P<how>enough|any) (?:rolls stacked|stacked rolls)"
    r"|\bvocê não tem stacks suficientes\b", re.IGNORECASE)
_ROLLS_STACKED_RE = re.compile(r"(?:rolls stacked:?|stacks rolls:)\W*(?P<amount>\d[\d.,]*)", re.IGNORECASE)


def saved_rolls_refusal(content):
    """``"enough"`` or ``"any"`` when Mudae says a ``$us`` asked for more than is stacked, else ``None``."""
    match = _NO_SAVED_ROLLS_RE.search(str(content or ""))
    return (match.group("how") or "enough").lower() if match else None


def parse_saved_rolls_left(content):
    """Whole saved rolls in a ``$lk`` card («Rolls stacked: **1,661.7** ($us)» is 1661), else ``None``."""
    match = _ROLLS_STACKED_RE.search(str(content or ""))
    if not match:
        return None
    # Thousands come in groups of three; one or two digits at the end are a fraction.
    whole = re.sub(r"[.,]\d{1,2}$", "", match.group("amount").rstrip(".,"))
    return int(re.sub(r"\D", "", whole))


def looks_like_tu_status_snapshot(content) -> bool:
    """Distinguish a multi-section ``$tu`` snapshot from a claim rejection."""
    text = str(content or "")
    if text.count("\n") < 2:
        return False
    lowered = text.lower()
    marker_groups = (
        ("roll", "rolls"),
        ("claim",),
        ("$rt",),
        ("$dk",),
        ("$daily",),
        ("$p",),
        ("react", "kakera"),
    )
    matched_groups = sum(
        1 for markers in marker_groups if any(marker in lowered for marker in markers)
    )
    return matched_groups >= 3


def _normalize_fields(fields):
    if fields is None:
        return set(STATUS_FIELDS)
    if isinstance(fields, str):
        fields = (fields,)
    return {str(field) for field in fields if str(field) in STATUS_FIELDS}


@dataclass
class PendingStatusRequest:
    """A logical pending $tu status refresh coalesced across boundary triggers."""
    required_fields: set = field(default_factory=set)
    reasons: set = field(default_factory=set)
    cycle_id: object = None
    urgent: bool = False
    in_flight: bool = False


def initialize_status_tracking(client) -> None:
    """Initialize per-client status freshness and query backoff state."""
    client._status_dirty_fields = set()
    client._status_refresh_reasons = set()
    client._status_refresh_urgent = False
    client._tu_urgent_bypass_used = False
    client.desync_detected = False
    client._tu_failure_streak = 0
    client._tu_next_allowed_monotonic = 0.0
    client._tu_last_defer_log_monotonic = 0.0
    client._tu_missing_categories = set()
    client._tu_missing_category_warnings = set()
    client.tu_query_count = 0
    client._pending_status_request = None
    client._tu_in_flight = False
    client._tu_skipped_stale = False


def status_dirty_fields(client):
    """Return a copy of dirty fields while honoring the legacy boolean flag."""
    dirty = set(getattr(client, "_status_dirty_fields", set()))
    if bool(getattr(client, "desync_detected", False)) and not dirty:
        dirty.update(STATUS_FIELDS)
        client._status_dirty_fields = set(dirty)
    return dirty


def coalesce_status_request(
    client,
    fields=None,
    reason=None,
    urgent=False,
    cycle_id=None,
) -> tuple:
    """Merge requested fields/reasons into this client's active status demand.

    Returns ``(is_new, is_coalesced)``.
    """
    dirty = status_dirty_fields(client)
    new_fields = _normalize_fields(fields)
    dirty.update(new_fields)
    client._status_dirty_fields = dirty
    client.desync_detected = bool(dirty)

    reasons = set(getattr(client, "_status_refresh_reasons", set()))
    is_new_reason = False
    if reason:
        reason_str = str(reason)
        if reason_str not in reasons:
            is_new_reason = True
            reasons.add(reason_str)
        client._status_refresh_reasons = reasons

    if urgent:
        client._status_refresh_urgent = True
        if is_new_reason:
            client._tu_urgent_bypass_used = False

    pending = getattr(client, "_pending_status_request", None)
    in_flight = bool(getattr(client, "_tu_in_flight", False))
    if pending is not None or in_flight:
        if pending is None:
            pending = PendingStatusRequest(
                required_fields=set(dirty),
                reasons=set(reasons),
                cycle_id=cycle_id,
                urgent=bool(getattr(client, "_status_refresh_urgent", False)),
                in_flight=in_flight,
            )
            client._pending_status_request = pending
        else:
            pending.required_fields.update(new_fields or dirty)
            if reason:
                pending.reasons.add(str(reason))
            if urgent:
                pending.urgent = True
            if cycle_id is not None:
                pending.cycle_id = cycle_id
            pending.in_flight = in_flight
        return False, True

    pending = PendingStatusRequest(
        required_fields=set(dirty),
        reasons=set(reasons),
        cycle_id=cycle_id,
        urgent=bool(getattr(client, "_status_refresh_urgent", False)),
        in_flight=False,
    )
    client._pending_status_request = pending
    return True, False


def mark_status_dirty(client, fields=None, reason=None, urgent=False, cycle_id=None) -> None:
    """Mark only the status fields whose local value may no longer be reliable."""
    coalesce_status_request(client, fields=fields, reason=reason, urgent=urgent, cycle_id=cycle_id)


def clear_status_dirty(client, fields=None) -> None:
    """Clear fields made authoritative by local evidence or a fresh ``$tu``."""
    dirty = status_dirty_fields(client)
    if fields is None:
        dirty.clear()
    else:
        dirty.difference_update(_normalize_fields(fields))
    client._status_dirty_fields = dirty
    client.desync_detected = bool(dirty)
    deferred = getattr(client, "_roll_batch_deferred_status_fields", None)
    if deferred is not None:
        deferred.intersection_update(dirty)
    pending = getattr(client, "_pending_status_request", None)
    if pending is not None:
        if fields is None:
            pending.required_fields.clear()
        else:
            pending.required_fields.difference_update(_normalize_fields(fields))
    if not dirty:
        client._status_refresh_reasons = set()
        client._status_refresh_urgent = False
        client._tu_urgent_bypass_used = False
        if pending is not None and not pending.in_flight:
            client._pending_status_request = None


def status_refresh_reasons(client):
    return sorted(set(getattr(client, "_status_refresh_reasons", set())))


def tu_cache_seconds_remaining(last_query_utc, now_utc=None, ttl_seconds=TU_CACHE_TTL_SECONDS) -> float:
    """Return the bounded lifetime left for a cached ``$tu`` snapshot."""
    if last_query_utc is None:
        return 0.0
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    try:
        elapsed = max(0.0, (now - last_query_utc).total_seconds())
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, float(ttl_seconds) - elapsed)


def reconcile_roll_reset_deadline(previous_deadline, observed_at, proposed_deadline):
    """Keep a known imminent roll boundary until it has actually passed.

    Mudae reports reset timers in whole minutes.  A peer ``$tu`` received just
    before the boundary can therefore already say ``60 min`` for the next
    cycle.  Replacing this account's still-pending boundary with that rounded
    deadline would carry a cached zero-roll state into the new hour.
    """
    if proposed_deadline is None:
        return previous_deadline, False
    if previous_deadline is None or observed_at is None:
        return proposed_deadline, False
    if observed_at < previous_deadline and proposed_deadline > previous_deadline:
        return previous_deadline, False
    boundary_advanced = previous_deadline <= observed_at and proposed_deadline > observed_at
    return proposed_deadline, boundary_advanced


def reconcile_shared_roll_deadline(previous_deadline, observed_at, proposed_deadline):
    """Backward-compatible name for the canonical roll-boundary reconciler."""
    return reconcile_roll_reset_deadline(previous_deadline, observed_at, proposed_deadline)


CLAIM_TIMER_REFINEMENT_SECONDS = 120.0


def reconcile_private_claim_deadline(previous_deadline, observed_at, proposed_deadline):
    """Refine one account's rounded claim timer without changing its cycle.

    A status timer can vary by a minute around a displayed boundary.  Until the
    known deadline has passed, accept only a small refinement towards the
    existing boundary; never move it later into a previous dynamic round.
    A new cycle is established by a verified claim or after the old boundary.
    """
    if proposed_deadline is None:
        return previous_deadline, False
    if previous_deadline is None or observed_at is None or previous_deadline <= observed_at:
        return proposed_deadline, proposed_deadline != previous_deadline
    if proposed_deadline >= previous_deadline:
        return previous_deadline, False
    # A one-minute timer display plus transport latency is a normal refinement.
    if (previous_deadline - proposed_deadline).total_seconds() <= CLAIM_TIMER_REFINEMENT_SECONDS:
        return proposed_deadline, True
    return previous_deadline, False


def same_claim_cycle_deadline(previous_deadline, deadline):
    """Whether two deadlines name one boundary, allowing for a rounded timer."""
    if previous_deadline is None or deadline is None:
        return False
    return abs((deadline - previous_deadline).total_seconds()) <= CLAIM_TIMER_REFINEMENT_SECONDS


def dynamic_claim_round(claim_interval_minutes, deadline, now_utc=None):
    """Return the dynamic claim round for one account's private deadline."""
    total_rounds = max(1, math.ceil(float(claim_interval_minutes) / 60.0))
    if deadline is None:
        return total_rounds, total_rounds
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    remaining_minutes = (deadline - now).total_seconds() / 60.0
    if remaining_minutes <= 0:
        return total_rounds, total_rounds
    remaining_hours = math.ceil(remaining_minutes / 60.0)
    return max(1, total_rounds - remaining_hours + 1), total_rounds


def roll_reset_wait_minutes(reported_minutes, known_deadline, now_utc=None, fallback_minutes=60.0):
    """Use an already verified reset boundary when a duplicate parse misses it."""
    if reported_minutes is not None:
        return max(0.0, float(reported_minutes))
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    if known_deadline is not None:
        try:
            remaining = (known_deadline - now).total_seconds() / 60.0
        except (TypeError, ValueError):
            remaining = 0.0
        if remaining > 0:
            return max(0.05, remaining)
    return max(0.05, float(fallback_minutes))


def consume_tu_urgent_bypass(client) -> bool:
    """Allow one urgent state change to bypass an existing failure backoff."""
    if not bool(getattr(client, "_status_refresh_urgent", False)):
        return False
    if bool(getattr(client, "_tu_urgent_bypass_used", False)):
        return False
    client._tu_urgent_bypass_used = True
    return True


def consume_current_tu_urgency_for_backoff(client) -> bool:
    """Seal current urgent evidence against the retry defer it produced."""
    if not bool(getattr(client, "_status_refresh_urgent", False)):
        return False
    client._tu_urgent_bypass_used = True
    return True


def defer_tu_queries(client, seconds, now_monotonic=None) -> float:
    """Prevent repeated physical queries until a bounded monotonic deadline."""
    now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    deadline = now + max(0.0, float(seconds))
    current = float(getattr(client, "_tu_next_allowed_monotonic", 0.0))
    client._tu_next_allowed_monotonic = max(current, deadline)
    return client._tu_next_allowed_monotonic


def tu_retry_wait(client, now_monotonic=None) -> float:
    now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    return max(0.0, float(getattr(client, "_tu_next_allowed_monotonic", 0.0)) - now)


def rolls_usage_is_active(used_until_utc, now_utc=None) -> bool:
    """Return whether the hourly ``$rolls`` usage marker is still active.

    The marker is intentionally compared only with the current clock.  The
    reset deadline reported by ``$tu`` is recalculated from a rounded number
    of remaining minutes on every response, so it is not a stable identity for
    the current hourly interval.
    """
    if used_until_utc is None:
        return False
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    try:
        return now < used_until_utc
    except (TypeError, ValueError):
        return False


def nearest_periodic_boundary_distance(anchor_at_utc, interval_seconds, candidate_utc):
    """Return seconds from ``candidate`` to the nearest projected boundary."""
    if anchor_at_utc is None or candidate_utc is None:
        return float("inf")
    seconds = max(1.0, float(interval_seconds or 0.0))
    cycles = round((candidate_utc - anchor_at_utc).total_seconds() / seconds)
    boundary = anchor_at_utc + datetime.timedelta(seconds=cycles * seconds)
    return abs((candidate_utc - boundary).total_seconds())


def bounded_sanity_deadline(now_utc, roll_anchor, claim_anchor, seed_offset_seconds=0.0):
    """Choose a bounded, interval-aware time away from all projected resets."""
    roll_seconds = max(1.0, roll_anchor.interval_seconds)
    claim_seconds = max(1.0, claim_anchor.interval_seconds)
    candidate = now_utc + datetime.timedelta(
        seconds=roll_seconds * 4.0 + max(0.0, float(seed_offset_seconds or 0.0))
    )
    shortest = min(roll_seconds, claim_seconds)
    guard = min(180.0, max(1.0, shortest * 0.20))
    adjustment = max(guard * 1.25, shortest * 0.25)
    for _attempt in range(16):
        nearest = min(
            nearest_periodic_boundary_distance(roll_anchor.anchor_at_utc, roll_seconds, candidate),
            nearest_periodic_boundary_distance(claim_anchor.anchor_at_utc, claim_seconds, candidate),
        )
        if nearest >= guard:
            break
        candidate += datetime.timedelta(seconds=adjustment)
    return candidate, guard


def ensure_sanity_deadline_safe(candidate_utc, roll_anchor, claim_anchor, guard_seconds=None):
    """Move an already selected sanity time away from both projected resets."""
    if candidate_utc is None:
        return None
    roll_seconds = max(1.0, roll_anchor.interval_seconds)
    claim_seconds = max(1.0, claim_anchor.interval_seconds)
    guard = (
        min(180.0, max(1.0, min(roll_seconds, claim_seconds) * 0.20))
        if guard_seconds is None else max(0.0, float(guard_seconds))
    )
    adjustment = max(guard * 1.25, min(roll_seconds, claim_seconds) * 0.25)
    for _attempt in range(16):
        nearest = min(
            nearest_periodic_boundary_distance(roll_anchor.anchor_at_utc, roll_seconds, candidate_utc),
            nearest_periodic_boundary_distance(claim_anchor.anchor_at_utc, claim_seconds, candidate_utc),
        )
        if nearest >= guard:
            break
        candidate_utc += datetime.timedelta(seconds=adjustment)
    return candidate_utc


def record_tu_failure(client, now_monotonic=None) -> float:
    """Apply exponential retry backoff after a complete unanswered query cycle."""
    # A failed physical query ends any count-reconciliation attempt.  Import
    # lazily because runtime itself consumes status helpers.
    from .runtime import release_roll_count_reconciliation
    release_roll_count_reconciliation(client)
    streak = int(getattr(client, "_tu_failure_streak", 0)) + 1
    client._tu_failure_streak = streak
    index = min(streak - 1, len(TU_FAILURE_BACKOFF_SECONDS) - 1)
    delay = TU_FAILURE_BACKOFF_SECONDS[index]
    defer_tu_queries(client, delay, now_monotonic=now_monotonic)
    consume_current_tu_urgency_for_backoff(client)
    return delay


def record_tu_success(client) -> None:
    client._tu_failure_streak = 0
    client._tu_next_allowed_monotonic = 0.0
    client._tu_urgent_bypass_used = False
