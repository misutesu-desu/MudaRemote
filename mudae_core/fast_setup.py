"""Send and record the one-time Mudae layout setup for each Discord account.

A round is three commands sent in this order: the $ta message, $setfooter and
$perstogglebutton 2. Each command has its own mark inside the round's record,
so a run cut short sends only what is still missing and no command is sent
twice in one round. A record without step marks counts as a finished round.
"""

import asyncio
from concurrent.futures import Future
import datetime
import threading


DEFAULT_FAST_SETUP_MESSAGE = (
    "$ta claim rolls daily jump kakerareact kakerapower kakerainfo kakerastock "
    "jump rt dk vote jump oh spherestock perk9b perk8 perk8b perk9 omegakeys shop6"
)
# (step id, command after the prefix); None is the $ta message.
FAST_SETUP_STEPS = (
    ("ta", None),
    ("setfooter", "setfooter"),
    ("perstogglebutton", "perstogglebutton 2"),
)
FAST_SETUP_STEP_DELAY_SECONDS = 2.5
FAST_SETUP_SECTION = "fast_setup"
_state_lock = threading.Lock()
_in_flight = {}


def fast_setup_message(text="", prefix="$"):
    message = str(text or "").strip() or DEFAULT_FAST_SETUP_MESSAGE
    if message.startswith("$"):
        return str(prefix or "$") + message[1:]
    return message


def fast_setup_commands(text="", prefix="$"):
    """``[(step id, command)]`` of every Fast setup command with the account's prefix."""
    return [
        (step, fast_setup_message(text, prefix) if command is None else str(prefix or "$") + command)
        for step, command in FAST_SETUP_STEPS
    ]


def setup_round(value) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def validate_fast_setup_settings(data):
    data = data or {}
    errors = []
    if not isinstance(data.get("fast_setup", False), bool):
        errors.append("Fast setup must be on or off.")
    value = data.get("fast_setup_round", 0)
    try:
        if isinstance(value, bool) or int(str(value).strip()) < 0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("Fast setup round must be a whole number of 0 or more.")

    value = data.get("fast_setup_message", "")
    if not isinstance(value, str):
        errors.append("Fast setup message must be text.")
    elif value.strip():
        message = value.strip()
        if value.splitlines() != [value] or len(message) > 1900:
            errors.append("Fast setup message must be one line of at most 1900 characters.")
        if not message.startswith(("$ta ", "$tuarrange ")):
            errors.append("Fast setup message must start with $ta or $tuarrange followed by a space.")
    return errors


class FastSetup:
    def __init__(self, store, key):
        self.store = store
        self.key = str(key)

    def record(self):
        return self.store.get(self.key, FAST_SETUP_SECTION)

    def _round_steps(self, record, round_number):
        """Step marks of ``round_number`` (None for a record without marks: the round is finished)."""
        if not record or setup_round(record.get("round")) < setup_round(round_number):
            return {}
        steps = record.get("steps")
        return dict(steps) if isinstance(steps, dict) else None

    def is_done(self, round_number) -> bool:
        record = self.record()
        if not record or setup_round(record.get("round")) < setup_round(round_number):
            return False
        if record.get("state") in ("sending", "uncertain"):
            return True  # an unknown outcome is never risked twice; Send again starts a new round
        steps = self._round_steps(record, round_number)
        return steps is None or all(steps.get(step) == "sent" for step, _ in FAST_SETUP_STEPS)

    def is_due(self, enabled, round_number) -> bool:
        return bool(enabled) and not self.is_done(round_number)

    def effective_enabled(self, enabled, round_number) -> bool:
        return self.is_due(enabled, round_number)

    def mark(self, round_number, state="sent", when=None, steps=None):
        when = when or datetime.datetime.now(datetime.timezone.utc)
        record = {"round": setup_round(round_number), "state": state, "at": when.isoformat()}
        if steps is not None:
            record["steps"] = dict(steps)
        self.store.put(self.key, FAST_SETUP_SECTION, record)

    def clear(self):
        self.store.put(self.key, FAST_SETUP_SECTION, None)

    async def run(self, enabled, round_number, send, channel, prefix="$", message="", log=None, wait=None):
        """Send every command of the round still due; return True when the round is complete.

        Each command is marked before it is sent, so an unknown outcome is never
        sent twice. ``wait(seconds)`` paces the commands and returns False to stop.
        """
        account = (self.store, self.key)
        while True:
            with _state_lock:
                if not self.is_due(enabled, round_number):
                    return False
                pending = _in_flight.get(account)
                if pending is None:
                    previous = self.record()
                    steps = self._round_steps(previous, round_number) or {}
                    steps = {step: mark for step, mark in steps.items() if mark == "sent"}
                    commands = [(step, text) for step, text in fast_setup_commands(message, prefix)
                                if step not in steps]
                    _in_flight[account] = Future()
                    break
            # A new round must wait for the previous round's final record.
            await asyncio.shield(asyncio.wrap_future(pending))

        if wait is None:
            wait = _sleep
        try:
            for index, (step, text) in enumerate(commands):
                if index and not await wait(FAST_SETUP_STEP_DELAY_SECONDS):
                    return False
                before = dict(steps)
                steps[step] = "sending"
                self.mark(round_number, state="sending", steps=steps)
                try:
                    sent = await send(channel, text)
                except (Exception, asyncio.CancelledError) as exc:
                    steps[step] = "uncertain"
                    self.mark(round_number, state="uncertain", steps=steps)
                    if log:
                        error = type(exc).__name__.encode("ascii", "backslashreplace").decode("ascii")
                        log("Fast setup: sending {} failed ({}). Use Send again only if it did not arrive.".format(
                            text.split(" ", 1)[0].encode("ascii", "backslashreplace").decode("ascii"), error), "WARN")
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    return False

                if not sent:
                    if before:
                        self.mark(round_number, state="partial", steps=before)
                    elif previous is None:
                        self.clear()
                    else:
                        self.store.put(self.key, FAST_SETUP_SECTION, previous)
                    if log:
                        log("Fast setup was not sent and is still due.", "INFO")
                    return False
                steps[step] = "sent"
                done = len(steps) == len(FAST_SETUP_STEPS)
                self.mark(round_number, state="sent" if done else "partial", steps=steps)
            if log:
                log("Fast setup sent in the command channel.", "INFO")
            return True
        finally:
            with _state_lock:
                finished = _in_flight.pop(account)
            finished.set_result(None)


async def _sleep(seconds):
    await asyncio.sleep(seconds)
    return True


def rearm(preset_data):
    """Advance the preset round and enable Fast setup."""
    preset_data["fast_setup_round"] = setup_round(preset_data.get("fast_setup_round", 0)) + 1
    preset_data["fast_setup"] = True
    return preset_data
