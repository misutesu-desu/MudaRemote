"""Roll-reset minute («Server Reset Minute») detected from the app's own ``$tu`` replies.

Rolls refill every hour at the same minute XX. A ``$tu`` reply states
«Next rolls reset in N min»; Mudae shows whole minutes, so one reading only
says that the reset instant lies within one minute after (reply time + N min)
when Mudae truncates, or within one minute before it when it rounds up. The
reset itself falls on a whole minute (the same model as
``status.snap_to_reset_minute``), so one reading gives one or two candidate
minutes and successive readings are intersected.

Which way Mudae rounds is learnt from the readings themselves: a roll timer of
60 min cannot be shown by a truncating clock and a timer of 0 min cannot be
shown by a rounding-up one. Until either is seen, truncation is assumed.

The claim-reset line is used as a reading too, but only on a server where it
has been seen to share the roll minute (two user-posted Portuguese replies in
tests/test_kakera_cooldown_locale.py show «2h 51»/«51» and «2h 59»/«59»), and
only when the roll line is absent.

Pure: no Discord. ``ResetMinuteDetector`` is the arithmetic;
``ResetMinuteTracker`` adds the account policy (adopt, save once, the manual
value and its 3-reading correction rule) through injected callbacks, and
``save_minute_to_presets_file`` stores the result in presets.json.
"""

import datetime
import threading

READING_SLACK_SECONDS = 3.0      # Mudae computes the timer a moment before Discord stamps the reply
MANUAL_DISAGREE_READINGS = 3     # a hand-set minute is only questioned after this many readings
SAVE_AFTER_AGREEING_READINGS = 2

MODEL_TRUNCATE = "truncate"
MODEL_CEIL = "ceil"


def _minute_instants(start, end):
    """Whole-minute instants in ``[start, end)``."""
    first = start.replace(second=0, microsecond=0)
    if first < start:
        first += datetime.timedelta(minutes=1)
    out = []
    while first < end:
        out.append(first)
        first += datetime.timedelta(minutes=1)
    return out


def reading_candidates(reply_at_utc, minutes, model=MODEL_TRUNCATE, slack_seconds=READING_SLACK_SECONDS):
    """Candidate reset minutes (0-59) for one «reset in N min» seen at ``reply_at_utc``."""
    if reply_at_utc is None or minutes is None:
        return frozenset()
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return frozenset()
    if minutes < 0:
        return frozenset()
    base = reply_at_utc + datetime.timedelta(minutes=minutes)
    slack = datetime.timedelta(seconds=float(slack_seconds))
    one = datetime.timedelta(minutes=1)
    if model == MODEL_CEIL:
        # Shown N while N-1 < remaining <= N: the reset is in (base - 1 min, base].
        window = (base - one - slack + datetime.timedelta(microseconds=1), base + datetime.timedelta(microseconds=1))
    else:
        # Shown N while N <= remaining < N+1: the reset is in [base, base + 1 min).
        window = (base - slack, base + one)
    return frozenset(instant.minute for instant in _minute_instants(*window))


class ResetMinuteDetector:
    """Narrows the reset minute over successive readings (intersection of candidate minutes)."""

    def __init__(self):
        self.candidates = None
        self.agree = 0
        self.readings = 0
        self.model = MODEL_TRUNCATE
        self.model_known = False
        self.claim_shares = None
        self._last_detected = None

    @property
    def detected(self):
        if self.candidates is not None and len(self.candidates) == 1:
            return next(iter(self.candidates))
        return None

    @property
    def confirmed(self):
        return self.detected is not None and self.agree >= SAVE_AFTER_AGREEING_READINGS

    def _learn_model(self, roll_minutes):
        if roll_minutes is None or self.model_known:
            return False
        if int(roll_minutes) >= 60:
            changed = self.model != MODEL_CEIL
            self.model, self.model_known = MODEL_CEIL, True
            return changed
        if int(roll_minutes) == 0:
            changed = self.model != MODEL_TRUNCATE
            self.model, self.model_known = MODEL_TRUNCATE, True
            return changed
        return False

    def observe(self, reply_at_utc, roll_minutes=None, claim_minutes=None):
        """Feed one authoritative ``$tu`` reply; returns the reading's candidates (empty when unusable)."""
        if reply_at_utc is None:
            return frozenset()
        if self._learn_model(roll_minutes):
            # Every earlier reading was read with the other model.
            self.candidates, self.agree, self._last_detected = None, 0, None
        roll = reading_candidates(reply_at_utc, roll_minutes, self.model) if roll_minutes is not None else frozenset()
        claim = reading_candidates(reply_at_utc, claim_minutes, self.model) if claim_minutes is not None else frozenset()
        if roll and claim:
            # Same reply: does the claim timer end on the roll minute on this server?
            if roll & claim:
                if self.claim_shares is None:
                    self.claim_shares = True
            else:
                self.claim_shares = False
        reading = roll or (claim if self.claim_shares else frozenset())
        if not reading:
            return frozenset()
        self.readings += 1
        narrowed = reading if self.candidates is None else (self.candidates & reading)
        if not narrowed:
            # The readings disagree (the minute moved, or a clock jumped): start again from this one.
            narrowed, self.agree, self._last_detected = reading, 0, None
        self.candidates = frozenset(narrowed)
        detected = self.detected
        if detected is None:
            self.agree = 0
        elif detected == self._last_detected:
            self.agree = min(self.agree + 1, 99)
        else:
            self.agree = 1
        self._last_detected = detected
        return reading


def format_minute(minute):
    return "XX:{:02d}".format(int(minute))


def detected_line(minute):
    return "Roll reset minute detected: {} past each hour (saved).".format(format_minute(minute))


def normalize_minute(value):
    """A preset's ``server_reset_minute`` as an int 0-59, or None (empty / unset / invalid)."""
    if value is None or (isinstance(value, str) and not value.strip()) or isinstance(value, bool):
        return None
    try:
        minute = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return minute if 0 <= minute <= 59 else None


class ResetMinuteTracker:
    """Account policy around the detector.

    * Preset value empty: the detected minute is adopted at once (``adopt``),
      and saved into the preset once two readings agree (``save``, called
      once; ``detected_line`` is logged).
    * Preset value set by hand: kept. When detection disagrees on
      ``MANUAL_DISAGREE_READINGS`` consecutive readings, one WARN; with
      ``auto_correct`` on the detected minute is adopted and saved in its place.

    ``adopt(minute, correction)`` and ``save(minute, expected)`` are callbacks
    (``correction``: a hand-set minute is being replaced); ``save`` returns
    True when it stored ``minute``, ``"already"`` when the preset already held
    it (another account of the profile saved it: no log line), else False.
    """

    def __init__(self, manual_minute, auto_correct=True, *, adopt=None, save=None, log=None):
        self.detector = ResetMinuteDetector()
        self.manual_minute = normalize_minute(manual_minute)
        self.auto_correct = bool(auto_correct)
        self.saved_minute = None
        self.disagree = 0
        self.warned = False
        self.adopted = None
        self._save_tried = None
        self._adopt = adopt or (lambda minute, correction: None)
        self._save = save or (lambda minute, expected: False)
        self._log = log or (lambda message, level: None)

    def observe(self, reply_at_utc, roll_minutes=None, claim_minutes=None):
        """One authoritative ``$tu`` reply. Returns the minute adopted by this call, or None."""
        before = self.detector.detected
        reading = self.detector.observe(reply_at_utc, roll_minutes, claim_minutes)
        if not reading:
            return None
        detected = self.detector.detected
        self._log("Reset minute candidates: {} (reading {}, agree {}).".format(
            ",".join(str(m) for m in sorted(self.detector.candidates or ())) or "-",
            ",".join(str(m) for m in sorted(reading)), self.detector.agree), "DEBUG")
        if self.manual_minute is None:
            return self._observe_unset(detected, before)
        return self._observe_manual(detected)

    def _observe_unset(self, detected, before):
        if detected is None:
            return None
        adopted = None
        if detected != self.adopted:
            self._adopt(detected, False)
            self.adopted = adopted = detected
        if self.detector.confirmed and self.saved_minute != detected and self._save_tried != detected:
            self._save_tried = detected  # once per minute value, never on every $tu
            if self._store(detected, self.saved_minute) is True:
                self._log(detected_line(detected), "INFO")
        return adopted

    def _store(self, minute, expected):
        result = self._save(minute, expected)
        if not result:
            return False
        self.saved_minute = minute
        return result

    def _observe_manual(self, detected):
        if detected is None or not self.detector.confirmed:
            return None
        if detected == self.manual_minute:
            self.disagree = 0
            self.warned = False
            return None
        self.disagree += 1
        if self.disagree < MANUAL_DISAGREE_READINGS or self.warned:
            return None
        self.warned = True
        if not self.auto_correct:
            self._log("Server Reset Minute is set to {} but the last {} $tu replies say {}; "
                      "keeping your value («Detect automatically» is off).".format(
                          format_minute(self.manual_minute), self.disagree, format_minute(detected)), "WARN")
            return None
        self._log("Server Reset Minute was {} but the last {} $tu replies say {}; corrected to {}.".format(
            format_minute(self.manual_minute), self.disagree, format_minute(detected),
            format_minute(detected)), "WARN")
        previous = self.manual_minute
        self._adopt(detected, True)
        self.adopted = detected
        self.manual_minute = detected
        self.disagree = 0
        self.warned = False
        self._save_tried = detected
        self._store(detected, previous)
        return detected


# ------------------------------------------------------------------ saving

_FILE_LOCK = threading.Lock()


def save_minute_to_presets_file(path, preset_name, minute, expected):
    """Compare-and-set ``server_reset_minute`` of one profile in presets.json.

    Re-reads the file right before writing and changes only this key, and only
    while it still holds ``expected`` (None = empty): a concurrent edit of the
    same key wins and nothing else in the file is touched. True when written,
    ``"already"`` when the profile already held ``minute``, else False.
    """
    from .config import atomic_write_json, read_json_file

    if not path or not preset_name:
        return False
    with _FILE_LOCK:
        try:
            presets = read_json_file(path)
        except (OSError, ValueError):
            return False
        if not isinstance(presets, dict) or not isinstance(presets.get(preset_name), dict):
            return False
        current = normalize_minute(presets[preset_name].get("server_reset_minute"))
        if current == minute:
            return "already"
        if current != normalize_minute(expected):
            return False
        presets[preset_name]["server_reset_minute"] = int(minute)
        try:
            atomic_write_json(path, presets)
        except Exception:
            return False
        return True


__all__ = [
    "ResetMinuteDetector", "ResetMinuteTracker", "reading_candidates", "detected_line", "format_minute",
    "normalize_minute", "save_minute_to_presets_file", "MODEL_TRUNCATE", "MODEL_CEIL",
]
