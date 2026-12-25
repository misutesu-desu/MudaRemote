"""What is known about one account, and the one ``$tu`` an hour it may cost.

``$tu`` is asked once for each hourly rolls reset. Its answer is the hour's
truth; everything after it is counted from what Mudae shows. Three parts, all
pure (no Discord, no files, the clock is handed in):

* ``HourlyQuestion``  the hard ceiling every ``$tu`` of the app goes through.
* ``StatusKeeper``    the known values of an account: what, how it is known,
  since when and how sure, moved by every event; and the rules that settle a
  doubt without asking (a lost picture, a lost tick, a refused ``$us``).
* ``ServerClock``     when rolls and claims reset on a server, read from every
  word of Mudae that holds a time, shared by the accounts of that server.

Times are UNIX seconds; ``$tu`` timers are whole minutes.
"""

import math
from dataclasses import dataclass

SECTION = "status_keeper"

HOUR = 3600.0

# ------------------------------------------------------------ the one question

MAX_TRIES = 2                 # the question, and one more when nobody answered it
RETRY_AFTER_HEARD = 60.0      # Mudae talks again: the lost question may be repeated
# Mudae stays silent: the longer it lasts, the later the second try comes.
RETRY_WHEN_SILENT = (120.0, 300.0, 600.0, 1200.0)
# Backstop for a server clock that makes no sense at all (every answer «0 min left»).
MAX_SENDS_PER_HOUR = 4
SPREAD_SECONDS = 40.0         # accounts of one server never ask in one wave
SETTLE_SECONDS = 5.0          # after a reset, before Mudae is asked about it

OPEN = "open"
ANSWERED = "answered"
WAITING = "waiting"
SPENT = "spent"

WHY_START = "first check since the start"
WHY_RESET = "the rolls have reset, one check an hour"
WHY_AGAIN = "the hour's check got no answer, one more try"
WHY_HAND = "you asked for it"
WHY_CLAIM = "the claim has reset"


@dataclass(frozen=True)
class Verdict:
    """Whether a ``$tu`` may go out now, and when the next one may."""

    state: str
    next_at: float
    why: str = ""

    @property
    def allowed(self):
        return self.state == OPEN

    @property
    def settled(self):
        """No answer will come any more this hour: go on with what is known."""
        return self.state in (ANSWERED, SPENT)


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class HourlyQuestion:
    """One ``$tu`` for each hourly reset, a second only when nobody answered the first.

    The hour ends at the reset the last answer spoke of, not at a clock hour: an
    answer that says «35 min left» opens the next question in 35 minutes, so a
    moved reset minute is followed by itself.
    """

    def __init__(self, record=None):
        record = record if isinstance(record, dict) else {}
        self.window_end = _number(record.get("window_end"))
        self.sends = max(0, int(_number(record.get("sends")) or 0))
        self.sent_at = _number(record.get("sent_at"))
        self.answered_at = _number(record.get("answered_at"))
        self.answered = bool(record.get("answered", False))
        self.silent_hours = max(0, int(_number(record.get("silent_hours")) or 0))
        self.recent = [at for at in map(_number, record.get("recent") or []) if at is not None][-8:]
        self.days = {str(day): int(_number(count) or 0) for day, count in (record.get("days") or {}).items()}
        self.heard_at = None
        self.asked_before = self.sent_at is not None

    def to_record(self):
        return {
            "window_end": self.window_end, "sends": self.sends, "sent_at": self.sent_at,
            "answered": self.answered, "answered_at": self.answered_at,
            "silent_hours": self.silent_hours, "recent": list(self.recent), "days": dict(self.days),
        }

    def _roll_over(self, now):
        # A phone clock set back must not lock the account out for days.
        far = self.window_end is not None and self.window_end - now > 2 * HOUR
        if self.window_end is not None and (now >= self.window_end or far):
            if self.sends and not self.answered:
                self.silent_hours += 1
            self.window_end, self.sends, self.answered, self.heard_at = None, 0, False, None

    def verdict(self, now):
        self._roll_over(now)
        end = self.window_end if self.window_end is not None else now + HOUR
        if self.answered:
            return Verdict(ANSWERED, end)
        recent = [at for at in self.recent if 0 <= now - at < HOUR]
        if len(recent) >= MAX_SENDS_PER_HOUR:
            return Verdict(SPENT, max(end, min(recent) + HOUR))
        if self.sends <= 0:
            return Verdict(OPEN, now, WHY_RESET if self.asked_before else WHY_START)
        if self.sends >= MAX_TRIES:
            return Verdict(SPENT, end)
        if self.heard_at is not None:
            retry_at = max(self.sent_at + RETRY_AFTER_HEARD, self.heard_at)
        else:
            retry_at = self.sent_at + RETRY_WHEN_SILENT[min(self.silent_hours, len(RETRY_WHEN_SILENT) - 1)]
        if now < retry_at:
            return Verdict(WAITING, min(retry_at, end))
        return Verdict(OPEN, now, WHY_AGAIN)

    def note_sent(self, now, reset_at=None, *, by_hand=False, day=None):
        """One ``$tu`` leaves this account; ``reset_at``: the next reset as believed now.

        Returns whether it counts for the hour: ``unsend`` takes back only that.
        """
        self._roll_over(now)
        self.asked_before = True
        if day is not None:
            self.days[str(day)] = self.days.get(str(day), 0) + 1
        if by_hand and (self.answered or self.sends >= MAX_TRIES):
            return False  # a check by hand is on top: it neither opens nor spends the hour
        if not by_hand:
            self.recent = [at for at in self.recent if 0 <= now - at < HOUR][-7:] + [now]
        self.sends += 1
        self.sent_at = now
        self.heard_at = None
        if self.window_end is None:
            reset_at = _number(reset_at)
            self.window_end = reset_at if reset_at is not None and now < reset_at <= now + HOUR + 120 else now + HOUR
        return True

    def unsend(self):
        """Discord refused the command: Mudae never saw it."""
        if self.sends <= 0:
            return
        self.sends -= 1
        if self.recent:
            self.recent.pop()
        if self.sends == 0:
            self.window_end = None

    def note_heard(self, now):
        """Any message of Mudae: it is up, so a question without an answer was lost."""
        if self.sends and not self.answered and self.sent_at is not None and now > self.sent_at + 5.0:
            self.heard_at = now if self.heard_at is None else self.heard_at
        self.silent_hours = 0

    def note_answered(self, now, reset_at=None):
        """A whole ``$tu`` answer for this account, whoever asked for it."""
        self._roll_over(now)
        self.answered, self.answered_at, self.asked_before = True, now, True
        self.silent_hours = 0
        reset_at = _number(reset_at)
        if reset_at is not None and now < reset_at <= now + HOUR + 120:
            self.window_end = reset_at
        elif self.window_end is None:
            self.window_end = now + HOUR

    def note_clock(self, now, reset_at):
        """The server's reset moved: the hour ends at the new one.

        When a reset came since the last ``$tu``, the hour it belonged to is over already.
        """
        reset_at = _number(reset_at)
        if self.window_end is None or reset_at is None or not now < reset_at <= now + HOUR + 120:
            return
        begun = reset_at - HOUR
        last = max((at for at in (self.sent_at, self.answered_at) if at is not None), default=None)
        self.window_end = begun if last is not None and last < begun - 60 else reset_at

    def finished_day(self, today):
        """``(day, count)`` of a day that is over and not told yet, else None."""
        for day in sorted(self.days):
            if day < str(today):
                return day, self.days.pop(day)
        return None


def spread_seconds(seed_fraction, accounts_ahead=0):
    """How long after a reset an account waits before it asks."""
    fraction = min(1.0, max(0.0, float(seed_fraction or 0.0)))
    return SETTLE_SECONDS + fraction * SPREAD_SECONDS + 3.0 * max(0, int(accounts_ahead or 0))


# ----------------------------------------------------------- what is known

BY_TU = "$tu"              # told by the hour's check
BY_MUDAE = "Mudae"         # told by another message of Mudae
COUNTED = "counted"        # counted from what the account itself did
BY_CLOCK = "clock"         # foreseen: a reset passed, power grew back

SURE, LIKELY, GUESS, UNKNOWN = 1.0, 0.8, 0.4, 0.0

# What a $tu can tell. The record holds more: what the account counts for itself.
FIELDS = (
    "claim", "claim_reset", "rolls", "roll_reset", "rolls_an_hour", "mk",
    "rt", "rt_ready_at", "power", "dk", "dk_ready_at", "p_ready_at", "daily", "games",
)

# A refused $rolls rests until the next hour's batch: a vote on the website adds one unseen,
# and trying costs one short command. Less than the hour, or that batch comes too early.
ITEM_REFUSED_SECONDS = 0.75 * HOUR
SILENT_BATCH_ROLLS = 3                  # this many rolls without any picture: Mudae is not there
MAX_REPEAT_ROUNDS = 2                   # rolls without a picture are rolled again this often
MAX_SILENT_ROUNDS = 6                   # an hour: she talks, but never to these rolls


@dataclass
class Known:
    value: object = None
    how: str = COUNTED
    since: float = 0.0
    sure: float = UNKNOWN


@dataclass(frozen=True)
class BatchResult:
    """What a finished batch of rolls leaves."""

    remaining: int
    silent: bool = False   # Mudae answered nothing at all: stop, nothing was used up
    again: bool = False    # the rolls without a picture are still there: roll them now


class StatusKeeper:
    """The known values of one account, and the rules that settle a doubt without ``$tu``."""

    def __init__(self, record=None):
        record = record if isinstance(record, dict) else {}
        self.question = HourlyQuestion(record.get("question"))
        self.values = {}
        for name, entry in (record.get("values") or {}).items():
            if isinstance(entry, dict):
                self.values[name] = Known(
                    entry.get("value"), str(entry.get("how") or COUNTED),
                    _number(entry.get("since")) or 0.0, _number(entry.get("sure")) or 0.0,
                )
        self.not_told = set(record.get("not_told") or ()) & set(FIELDS)
        self.item_refused_until = _number(record.get("item_refused_until")) or 0.0
        self.repeat_rounds = 0
        self.silent_rounds = 0
        self._seen_before = 0   # pictures there were when the missing rolls went out again

    def to_record(self):
        return {
            "question": self.question.to_record(),
            "values": {name: {"value": known.value, "how": known.how, "since": known.since, "sure": known.sure}
                       for name, known in self.values.items()},
            "not_told": sorted(self.not_told),
            "item_refused_until": self.item_refused_until,
        }

    # -- values ----------------------------------------------------------
    def tell(self, name, value, how, now, sure=SURE):
        self.values[name] = Known(value, how, float(now), float(sure))
        if how == BY_TU:
            self.not_told.discard(name)

    def doubt(self, name, now, sure=GUESS):
        known = self.values.get(name)
        if known is not None:
            known.sure = min(known.sure, sure)

    def known(self, name):
        return self.values.get(name) or Known()

    def value(self, name, default=None):
        known = self.values.get(name)
        return default if known is None or known.value is None else known.value

    def sure(self, name):
        return self.known(name).sure

    def told(self, now, values):
        """What the hour's answer held; the rest is «not told by $tu»."""
        for name, value in values.items():
            if name in FIELDS:
                self.tell(name, value, BY_TU, now)
        self.not_told = {name for name in FIELDS if name not in values}
        self.repeat_rounds = self.silent_rounds = 0

    # -- what an action says instead of a $tu ------------------------------
    def batch_done(self, now, sent, seen, *, limit=False, unsent=0):
        """Rolls left after a batch.

        A roll without a picture was mostly never taken by Mudae, so it is still
        there: rolling it again asks Mudae without a ``$tu``, and «limited» is the
        answer when it was used after all. A repeated round that brings neither is
        silence, and silence uses nothing up.
        """
        sent, seen = max(0, int(sent or 0)), max(0, int(seen or 0))
        missing = max(0, sent - seen)
        if limit:
            self.repeat_rounds = 0
            self.tell("rolls", 0, BY_MUDAE, now)
            return BatchResult(0)
        if missing == 0:
            self.repeat_rounds = 0
            self.tell("rolls", max(0, int(unsent)), COUNTED, now, LIKELY)
            return BatchResult(max(0, int(unsent)))
        unanswered = self.repeat_rounds > 0 and seen <= self._seen_before
        if sent >= SILENT_BATCH_ROLLS and seen == 0 or unanswered and self.silent_rounds < MAX_SILENT_ROUNDS:
            self.silent_rounds += unanswered
            self.repeat_rounds, self._seen_before = 1, 0  # the next batch is these rolls once more
            self.tell("rolls", missing + unsent, COUNTED, now, GUESS)
            return BatchResult(missing + unsent, silent=True)
        self.repeat_rounds += 1
        self._seen_before = seen
        if self.repeat_rounds > MAX_REPEAT_ROUNDS:
            self.tell("rolls", 0, COUNTED, now, GUESS)
            return BatchResult(0)
        self.tell("rolls", missing + unsent, COUNTED, now, GUESS)
        return BatchResult(missing + unsent, again=True)

    def item_answer(self, now, taken):
        """The answer to ``$rolls``. A refusal is remembered: the stock grows once a day or by a vote."""
        self.item_refused_until = 0.0 if taken else now + ITEM_REFUSED_SECONDS

    def item_blocked(self, now):
        # A refusal further away than its own length is one from a wrong phone clock.
        return now < self.item_refused_until <= now + ITEM_REFUSED_SECONDS

    def item_may_have_come(self):
        """``$daily``, a vote or the person's own ``$rolls``: the stock may have changed."""
        self.item_refused_until = 0.0


# ----------------------------------------------------------- the server's clock

CLEAR_MINUTES = 2.1            # timers are whole minutes: less than this is rounding, not a move
TIMELY_SECONDS = 45.0          # an answer read later than this says nothing about now
CLAIM_MIN, CLAIM_MAX = 60, 600  # what $setclaim allows
SKEW_SAMPLES = 5
SKEW_LIMIT = 86400.0           # with a clock further off than this no connection stands
SKEW_FLOOR = 5.0


def off_by_minutes(believed_at, told_at, interval_minutes):
    """Distance between two reset times, whole intervals apart being the same schedule."""
    step = max(1.0, float(interval_minutes)) * 60.0
    off = (float(told_at) - float(believed_at)) % step
    return min(off, step - off) / 60.0


@dataclass(frozen=True)
class Moved:
    """A schedule that is not where it was believed to be: its next reset."""

    kind: str        # "rolls" or "claims"
    next_at: float


class ServerClock:
    """The resets of one server, as every word of Mudae tells them.

    A reading is compared with what is believed. A clear contradiction by an own,
    whole, timely answer is followed at once; one by somebody else's answer needs a
    second person's that says the same, unless an admin's command already put it in doubt.
    """

    def __init__(self):
        self.unsure = set()
        self._claim_told = None  # the last claim reset Mudae named
        self._claim_moved = False
        self._said = {}
        self._odd = {}
        self._skew = []
        self.skew = 0.0
        self.rounds_up = False  # does Mudae round «N min left» up? A 60 or a 0 tells

    def doubt(self, kinds=("rolls", "claims")):
        """An admin changed the server's timers: the next reading settles it."""
        self.unsure.update(kinds)

    def read(self, kind, read_at, minutes, believed_at, interval_minutes, *, own=True, whole=True, age=0.0,
             source=None):
        """One «N min left»; returns ``Moved`` when the schedule has to follow it, else None.

        ``source``: who the answer was for, so that nobody is his own second witness.
        """
        minutes = _number(minutes)
        if minutes is None or minutes < 0 or abs(age) > TIMELY_SECONDS:
            return None
        if kind == "rolls" and minutes > interval_minutes + 1:
            return None  # longer than from one reset to the next: another timer, read by mistake
        told_at = float(read_at) + minutes * 60.0
        if believed_at is None:
            return None
        off = off_by_minutes(believed_at, told_at, interval_minutes)
        if minutes > interval_minutes + 1 and abs(told_at - believed_at) / 60.0 >= CLEAR_MINUTES:
            off = max(off, CLEAR_MINUTES + 1)  # further away than the believed interval allows
        if off < CLEAR_MINUTES:
            self._odd.pop(kind, None)
            if own or kind in self.unsure:
                self.unsure.discard(kind)
            return None
        if own and whole:
            self._odd.pop(kind, None)
            self.unsure.discard(kind)
            return Moved(kind, told_at)
        if kind in self.unsure and whole:
            self.unsure.discard(kind)
            self._odd.pop(kind, None)
            return Moved(kind, told_at)
        seen = self._odd.get(kind)
        if (seen is not None and None not in (source, seen[1]) and seen[1] != source
                and off_by_minutes(seen[0], told_at, 60) < CLEAR_MINUTES):
            self._odd.pop(kind, None)
            return Moved(kind, told_at)
        self._odd[kind] = (told_at, source)
        return None

    def claim_interval(self, reset_at, moved, now):
        """Minutes between claims, when this reading of the claim reset tells them, else None.

        Only from two resets of the new schedule: the first after a move still follows one of the old.
        """
        told, self._claim_told = self._claim_told, reset_at
        if told is not None and abs(told - reset_at) < CLEAR_MINUTES * 60.0:
            return None
        learnt = learnt_claim_interval(told, reset_at, now) if moved and self._claim_moved else None
        self._claim_moved = moved or told is None
        return learnt

    def is_news(self, kind, value):
        """One line for the server, not one for each of its accounts."""
        if self._said.get(kind) == value:
            return False
        self._said[kind] = value
        return True

    # -- the phone's clock against Discord's ------------------------------
    def note_stamp(self, stamped_at, now):
        """A live message: Discord's time stamp against the phone's clock."""
        off = float(stamped_at) - float(now)
        if abs(off) > SKEW_LIMIT:
            return self.skew
        self._skew = [*self._skew, off][-SKEW_SAMPLES:]
        if len(self._skew) < SKEW_SAMPLES:
            return self.skew
        # A message is only ever late, never early: the largest offset is the closest to the truth.
        skew = max(self._skew)
        self.skew = 0.0 if abs(skew) < SKEW_FLOOR else skew
        return self.skew


def whole_minute(reset_at, skew=0.0, rounds_up=False):
    """The reset behind «N min left»: it falls on a whole minute of Discord's clock."""
    told = float(reset_at) + skew
    minute = math.floor(told / 60.0) if rounds_up else math.ceil((told - 3.0) / 60.0)
    return minute * 60.0 - skew


def learnt_claim_interval(previous_reset, next_reset, now):
    """Minutes between claims from two resets read in a row, or None.

    Only the first hour after a reset counts: later another one may lie between.
    """
    if previous_reset is None or next_reset is None or not -90 <= now - previous_reset < HOUR:
        return None
    minutes = (next_reset - previous_reset) / 60.0
    rounded = int(round(minutes / 5.0) * 5)
    if abs(minutes - rounded) > CLEAR_MINUTES or not CLAIM_MIN <= rounded <= CLAIM_MAX:
        rounded = int(round(minutes))
    return rounded if CLAIM_MIN <= rounded <= CLAIM_MAX else None


__all__ = [
    "SECTION", "HourlyQuestion", "StatusKeeper", "ServerClock", "Known", "BatchResult", "Verdict", "Moved",
    "OPEN", "ANSWERED", "WAITING", "SPENT", "WHY_START", "WHY_RESET", "WHY_AGAIN", "WHY_HAND", "WHY_CLAIM",
    "BY_TU", "BY_MUDAE", "COUNTED", "BY_CLOCK", "SURE", "LIKELY", "GUESS", "UNKNOWN",
    "MAX_TRIES", "MAX_SENDS_PER_HOUR", "spread_seconds", "off_by_minutes", "learnt_claim_interval", "whole_minute",
]
