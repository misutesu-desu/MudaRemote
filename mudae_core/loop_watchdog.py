"""Progress watchdog for one account's main roll/status loop.

The connection watchdog notices a dead gateway or a blocked event loop. It
cannot notice a loop that is alive but has quietly stopped doing its work: the
status loop keeps returning early (for example while two pieces of state wait
for each other) and nothing is logged, so the account stops rolling for hours.

``LoopProgress`` records the last real progress of the loop (a $tu answered, a
roll sent, a wait announced) together with the deadline the loop announced for
its next step. ``is_stalled`` is true once the loop is more than
``stall_minutes`` past that deadline, or past a later deadline it is known to
be waiting for (``extra_deadline``). The caller then logs one WARN line and
restarts that account's loop only.
"""

import datetime
import time

DEFAULT_STALL_MINUTES = 10.0
MIN_STALL_MINUTES = 2.0
MAX_STALL_MINUTES = 240.0


def stall_minutes_setting(value, default=DEFAULT_STALL_MINUTES):
    """The configured stall grace in minutes, kept within sane bounds."""
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        return float(default)
    if minutes != minutes:  # NaN
        return float(default)
    return max(MIN_STALL_MINUTES, min(MAX_STALL_MINUTES, minutes))


class LoopProgress:
    """Last progress of one loop and the deadline it announced for its next step."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.last_progress = None
        self.deadline = None
        self.reason = None

    def now(self):
        return self._clock()

    def mark(self, wait_seconds=0.0, reason=None):
        """Record progress now; the next step is due ``wait_seconds`` from now."""
        now = self._clock()
        try:
            wait = max(0.0, float(wait_seconds or 0.0))
        except (TypeError, ValueError):
            wait = 0.0
        self.last_progress = now
        self.deadline = now + wait
        self.reason = reason

    def overdue_seconds(self, extra_deadline=None):
        """Seconds past the latest known deadline (0 when not past it)."""
        if self.deadline is None:
            return 0.0
        deadline = self.deadline
        if extra_deadline is not None:
            deadline = max(deadline, extra_deadline)
        return max(0.0, self._clock() - deadline)

    def is_stalled(self, stall_minutes=DEFAULT_STALL_MINUTES, extra_deadline=None):
        return self.overdue_seconds(extra_deadline) > max(0.0, float(stall_minutes)) * 60.0


def utc_to_monotonic(when_utc, now_utc, now_monotonic):
    """Map a UTC deadline onto the monotonic clock used by ``LoopProgress``."""
    if when_utc is None:
        return None
    return now_monotonic + (when_utc - now_utc).total_seconds()


def known_wait_deadline_utc(*, owner_state, owner_deadline_utc=None, next_claim_reset_at_utc=None,
                            roll_reset_at_utc=None, manual_sync_at_utc=None,
                            timing_wait_until_utc=None):
    """The latest deadline the loop is legitimately, and quietly, waiting for.

    A pending action waits for its own start time, an action waiting for a
    claim waits for the claim reset, and a sealed roll window waits for the roll
    reset. An executing action has no quiet wait: its batch reports each roll.
    """
    candidates = [manual_sync_at_utc, timing_wait_until_utc]
    if owner_state == "pending":
        candidates.append(owner_deadline_utc)
    elif owner_state == "waiting_claim":
        candidates.extend((owner_deadline_utc, next_claim_reset_at_utc))
    elif owner_state == "deferred_window":
        candidates.append(roll_reset_at_utc)
    candidates = [c for c in candidates if isinstance(c, datetime.datetime)]
    return max(candidates) if candidates else None


def stall_warning(overdue_seconds):
    """The one WARN line logged when the loop is restarted."""
    minutes = max(1, int(round(float(overdue_seconds) / 60.0)))
    return ("Main roll loop made no progress for {}m past its own deadline; "
            "restarting this account's loop.").format(minutes)
