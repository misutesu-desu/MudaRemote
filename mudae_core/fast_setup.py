"""Send and record the one-time Mudae layout setup for each Discord account."""

import asyncio
from concurrent.futures import Future
import datetime
import threading


DEFAULT_FAST_SETUP_MESSAGE = (
    "$ta claim rolls daily jump kakerareact kakerapower kakerainfo kakerastock "
    "jump rt dk vote jump oh spherestock perk9b perk8 perk8b perk9 omegakeys shop6"
)
FAST_SETUP_SECTION = "fast_setup"
_state_lock = threading.Lock()
_in_flight = {}


def fast_setup_message(text="", prefix="$"):
    message = str(text or "").strip() or DEFAULT_FAST_SETUP_MESSAGE
    if message.startswith("$"):
        return str(prefix or "$") + message[1:]
    return message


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

    def is_done(self, round_number) -> bool:
        record = self.record()
        return bool(record) and setup_round(record.get("round")) >= setup_round(round_number)

    def is_due(self, enabled, round_number) -> bool:
        return bool(enabled) and not self.is_done(round_number)

    def effective_enabled(self, enabled, round_number) -> bool:
        return self.is_due(enabled, round_number)

    def mark(self, round_number, state="sent", when=None):
        when = when or datetime.datetime.now(datetime.timezone.utc)
        self.store.put(self.key, FAST_SETUP_SECTION, {
            "round": setup_round(round_number), "state": state, "at": when.isoformat(),
        })

    def clear(self):
        self.store.put(self.key, FAST_SETUP_SECTION, None)

    async def run(self, enabled, round_number, send, channel, prefix="$", message="", log=None):
        """Return True when sent and keep a durable mark for an unknown outcome."""
        account = (self.store, self.key)
        while True:
            with _state_lock:
                if not self.is_due(enabled, round_number):
                    return False
                pending = _in_flight.get(account)
                if pending is None:
                    previous = self.record()
                    self.mark(round_number, state="sending")
                    _in_flight[account] = Future()
                    break
            # A new round must wait for the previous round's final record.
            await asyncio.shield(asyncio.wrap_future(pending))

        try:
            try:
                sent = await send(channel, fast_setup_message(message, prefix))
            except (Exception, asyncio.CancelledError) as exc:
                self.mark(round_number, state="uncertain")
                if log:
                    error = type(exc).__name__.encode("ascii", "backslashreplace").decode("ascii")
                    log("Fast setup: sending failed ({}). Use Send again only if it did not arrive.".format(error), "WARN")
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return False

            if sent:
                self.mark(round_number)
                if log:
                    log("Fast setup sent in the command channel.", "INFO")
                return True
            if previous is None:
                self.clear()
            else:
                self.store.put(self.key, FAST_SETUP_SECTION, previous)
            if log:
                log("Fast setup was not sent and is still due.", "INFO")
            return False
        finally:
            with _state_lock:
                finished = _in_flight.pop(account)
            finished.set_result(None)


def rearm(preset_data):
    """Advance the preset round and enable Fast setup."""
    preset_data["fast_setup_round"] = setup_round(preset_data.get("fast_setup_round", 0)) + 1
    preset_data["fast_setup"] = True
    return preset_data
