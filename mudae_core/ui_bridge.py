"""Engine side of the ``muda-bridge/1`` contract (the web interface on PC and Android).

Pure logic: no Android, tkinter or discord imports. A host (the PC window in
mudae_core.pc_host, the Android WebView activity) passes JSON requests to
``UiBridge.call`` and drains events from ``UiBridge.poll``. The host gives
three small adapters:

* ``store``   - ``load() -> (profiles, tokens)`` and ``save(profiles, tokens)``.
  ``profiles`` is an ordered ``{name: data}`` map (alt tokens live in
  ``data["tokens"]``), ``tokens`` is ``{name: main token}``. On PC this is
  presets.json plus the secret store (``SecretStore.get_tokens/set_tokens``,
  keyed by the preset name); on Android the app's encrypted vault.
* ``runtime`` - ``start(profiles, tokens)``, ``stop(names or None)``,
  ``apply_live(name, data, tokens) -> bool`` and ``snapshot() ->
  {"service": "RUNNING|STARTING|STOPPING|STOPPED", "active": {name: accounts}}``.
  Per-account Run/Stop on Home (optional; the page sees ``runtime.start_account``
  only when the runtime has it): ``stop_accounts(name, indexes)``, ``snapshot()``
  adds ``"accounts": {name: [running account indexes]}`` and a profile given to
  ``start`` may carry ``"_run_accounts": [indexes]`` (absent = every account):
  the runtime makes sure those accounts run and leaves the others as they are.
* ``handlers`` - optional ``{method: fn(params) -> result}`` for what only the
  host can answer (updates, clipboard, file dialogs).

Profiles are named, as in presets.json: a profile's ``id`` on the page IS its
name. Renaming a profile therefore gives it a new id; the reply carries it.

Rules the page relies on:

* ``profile.save`` MERGES: stored values + patch - unset. A key the page never
  sent keeps its stored value, so sections that were never opened are safe.
  A stale ``revision`` is refused with ``conflict``.
* Tokens are write-only. ``secrets.set`` / ``secrets.remove`` /
  ``secrets.add_alts`` change them; the page sees «set» and the last 4
  characters only. Token keys never appear in the schema or in values.
  The ONE exception is ``secrets.reveal``: the main token of one profile,
  asked for only when the user taps the eye of the «Account token» bar.
  It is never logged, emitted, exported or put in an error text; alts are
  never revealed.
* Every log record carries ``profile``, ``account`` (#n), ``level`` and
  ``feature`` (mudae_core.logs).
"""

import copy
import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict, deque

from . import account_names
from .account_state import STATE_FILE_NAME
from . import logs as log_tools

API_VERSION = 1
SECRET_KEYS = frozenset({"token", "tokens", "additional_tokens"})
INHERITED_KAKERA_FIELDS = frozenset({"chaos_emojis", "sphere_perk_emojis", "mk_kakera_emojis", "op5_kakera_emojis"})
TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]{20,200}$")
DPAPI_PREFIX = "AQAAANCMnd8BFdER"
ANSI_RE = re.compile(r"\x1b\[[;\d]*m")
OLD_BRACKET_RE = re.compile(r"^\[([A-Z]+)\]\s+\[([^\]]*)\]\s*(.*)$")
MAX_LOG_RECORDS = 20000
LOG_READ_BYTES = 4 * 1024 * 1024
PENDING_SECONDS = 90.0
APP_NAME = "MudaRemote"
# android/generate_schema.py gives a field without its own description this line (the native screen shows it).
GENERATED_FILLER = "This setting is also available in the desktop preset editor."

# The page's buttons that raise a counter setting (the running account acts on it).
ACTION_FIELDS = OrderedDict((
    ("fast_setup_again", "fast_setup_round"),
    ("perk10_now", "perk10_now_round"),
))
# The text of those buttons (the schema label of a counter reads «Fast Setup Round»).
ACTION_LABELS = {
    "fast_setup_round": "Fast setup: Send again",
    "perk10_now_round": "Upgrade perk 10 now",
}

SECTION_DESCRIPTIONS = OrderedDict((
    ("Connection", "Channel, commands and how the bot connects."),
    ("Rolling", "When and how the bot rolls."),
    ("Claiming", "Which characters to claim and when."),
    ("Character Sniping", "Catching wished characters from other rolls."),
    ("Kakera Reactions", "Which kakera to react to."),
    ("Kakera Loot", "Spending and giving kakera with $kl and $givescrap."),
    ("Wishlist and Farming", "Wishes, series and farming rules."),
    ("Spheres and Emoji", "Spheres, perk 10, gives to the main account and the emoji the bot reads."),
    ("Timing and Humanization", "Delays and pacing that look human."),
    ("Advanced", "Everything else. Change with care."),
))


class BridgeError(Exception):
    def __init__(self, code, message, fields=None, extra=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = fields or None
        self.extra = extra or None


# ------------------------------------------------------------------ helpers

def section_id(title):
    text = str(title).lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def build_schema(raw):
    """The page schema from the generator's ``{"fields": …}`` (android/generate_schema.py).

    Token keys are dropped; choices keep the generator's order in ``choice_order``;
    ``visible_when``, ``min``/``max``/``integer`` and ``widget`` pass through.
    A counter with a ``widget`` gets the text of its button as its label.
    """
    fields = OrderedDict()
    for key, entry in ((raw or {}).get("fields") or {}).items():
        if key in SECRET_KEYS or not isinstance(entry, dict):
            continue
        field = copy.deepcopy(entry)
        if str(field.get("description") or "").strip() == GENERATED_FILLER:
            field["description"] = ""  # the page shows nothing rather than a line without content
        if isinstance(field.get("choices"), dict) and "choice_order" not in field:
            field["choice_order"] = list(field["choices"].keys())
        if field.get("widget") and key in ACTION_LABELS:
            field["label"] = ACTION_LABELS[key]
        if field.get("type") == "number" and not field.get("widget") and "min" not in field:
            field["min"] = 0
        fields[key] = field
    order = list(SECTION_DESCRIPTIONS)
    titles = []
    for field in fields.values():
        title = field.get("section") or "Advanced"
        if title not in titles:
            titles.append(title)
    titles.sort(key=lambda t: order.index(t) if t in order else len(order))
    sections = [{"id": section_id(t), "title": t, "description": SECTION_DESCRIPTIONS.get(t, ""), "order": i}
                for i, t in enumerate(titles)]
    digest = hashlib.sha1(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    return {"revision": digest, "sections": sections, "fields": fields}


def decode_token_values(raw):
    """A scalar, a JSON-array text or a list -> unique non-empty strings."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        text = str(raw).strip()
        if text.startswith("["):
            try:
                items = json.loads(text)
            except ValueError:
                items = []
            if not isinstance(items, list):
                items = []
        else:
            items = [text]
    out = []
    for item in items:
        if not isinstance(item, str):
            continue
        clean = item.strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def _decode_additional(raw):
    """The classic editor's «Additional Tokens» text: commas, spaces or a JSON list."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)) or (isinstance(raw, str) and raw.strip().startswith("[")):
        return decode_token_values(raw)
    if not isinstance(raw, str):
        return []
    out = []
    for part in re.split(r"[,\s]+", raw):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def all_tokens(name, data, tokens):
    """Main first, then the alts, without duplicates."""
    out = []
    for value in (decode_token_values(tokens.get(name)) + decode_token_values((data or {}).get("token"))
                  + decode_token_values((data or {}).get("tokens")) + _decode_additional((data or {}).get("additional_tokens"))):
        if value not in out:
            out.append(value)
    return out


def set_canonical_tokens(name, data, tokens, values):
    """Main token in ``tokens[name]``, alts in ``data["tokens"]``."""
    clean = []
    for value in values:
        value = str(value or "").strip()
        if value and value not in clean:
            clean.append(value)
    data.pop("token", None)
    data.pop("additional_tokens", None)
    if clean:
        tokens[name] = clean[0]
        data["tokens"] = clean[1:]
    else:
        tokens.pop(name, None)
        data["tokens"] = []


def token_info(value):
    value = str(value or "")
    return {"set": bool(value), "last4": value[-4:] if len(value) >= 8 else ""}


def profile_name_error(name, names, ignore=None):
    """Trimmed, 1-40 characters, no control characters, unique ignoring case."""
    if not name:
        return "Profile name cannot be empty."
    if len(name) > 40:
        return "Profile name must be at most 40 characters."
    if any(ord(ch) < 32 for ch in name):
        return "Profile name cannot contain control characters."
    for existing in names:
        if existing.casefold() == name.casefold() and (ignore is None or existing.casefold() != ignore.casefold()):
            return "A profile named '{}' already exists.".format(existing)
    return None


def public_values(data):
    return {k: copy.deepcopy(v) for k, v in (data or {}).items()
            if k not in SECRET_KEYS and k != account_names.PROFILE_KEY}


def values_revision(name, data):
    blob = json.dumps([name, public_values(data)], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_value(field, value):
    """None when ``value`` fits ``field``, else a short message."""
    kind = field.get("type")
    if kind == "boolean":
        return None if isinstance(value, bool) else "must be on or off"
    if field.get("choices"):
        return None if value in field["choices"] else "is not one of the choices"
    if kind == "number":
        if not _is_number(value):
            return "must be a number"
        if field.get("integer") and int(value) != value:
            return "must be a whole number"
        if "min" in field and value < field["min"]:
            return "must be at least {}".format(field["min"])
        if "max" in field and value > field["max"]:
            return "must be at most {}".format(field["max"])
        return None
    if kind == "json":
        return None if isinstance(value, (list, dict)) else "must be a list or an object"
    if kind == "text":
        return None if isinstance(value, str) else "must be text"
    return None


def split_bot_reply(message):
    """«… · bot: x» -> («…», «bot: x») for the page's detail line (mudae_core.logs.action_summary)."""
    text = str(message or "")
    index = text.find(" · bot: ")
    if index <= 0:
        return text, None
    return text[:index].rstrip(), text[index + 3:]


# ------------------------------------------------------------------ log tail

class LogTail:
    """Reads the host's log file incrementally and keeps the newest records.

    Records: ``{seq, ts, profile, account, level, feature, msg, detail?}``.
    """

    def __init__(self, path, state_path=None):
        self.path = path
        self.state_path = state_path
        self.records = deque(maxlen=MAX_LOG_RECORDS)
        self.seq = 0
        self.offset = None
        self.partial = ""
        self.clear_offset = self._load_clear_offset()
        self.lock = threading.Lock()

    def _load_clear_offset(self):
        if not self.state_path:
            return 0
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                return int(json.load(handle).get("logs_clear_offset", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0

    def _save_clear_offset(self):
        if not self.state_path:
            return
        try:
            data = {}
            if os.path.isfile(self.state_path):
                with open(self.state_path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    data = loaded
            data["logs_clear_offset"] = int(self.clear_offset)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, self.state_path)
        except (OSError, ValueError):
            pass

    def _size(self):
        try:
            return os.path.getsize(self.path) if self.path else 0
        except OSError:
            return 0

    def read_new(self):
        """New records since the last read (empty list when nothing changed)."""
        with self.lock:
            if not self.path:
                return []
            size = self._size()
            if self.clear_offset > size:
                self.clear_offset = 0
                self._save_clear_offset()
            if self.offset is None or size < self.offset:
                self.records.clear()
                self.partial = ""
                self.offset = max(self.clear_offset, size - LOG_READ_BYTES)
                skip_first = self.offset > self.clear_offset
            else:
                skip_first = False
            if size <= self.offset:
                return []
            try:
                with open(self.path, "rb") as handle:
                    handle.seek(self.offset)
                    data = handle.read(size - self.offset)
            except OSError:
                return []
            self.offset += len(data)
            text = self.partial + data.decode("utf-8", errors="replace")
            lines = text.split("\n")
            self.partial = lines.pop()
            if skip_first and lines:
                lines.pop(0)
            fresh = []
            for line in lines:
                record = self._record(line)
                if record is not None:
                    self.records.append(record)
                    fresh.append(record)
            return fresh

    def clear(self):
        with self.lock:
            self.clear_offset = self._size()
            self.offset = self.clear_offset
            self.partial = ""
            self.records.clear()
            self._save_clear_offset()

    def _record(self, raw):
        line = ANSI_RE.sub("", raw).replace("\r", "").strip()
        if not line:
            return None
        entry = log_tools.parse_line(line)
        if entry is not None:
            stamp, who, level, feature, message = (entry.stamp, entry.profile, entry.level,
                                                   entry.feature, entry.message)
        else:
            match = OLD_BRACKET_RE.match(line)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            if match:
                old_level, who, message = match.groups()
            else:
                old_level, who, message = "INFO", APP_NAME, line
            level = log_tools.level_of(old_level)
            message = log_tools.single_line(log_tools.redact_text(message))
            feature = log_tools.classify_feature(message, old_level, who)
        profile, account = log_tools.split_account(who)
        msg, detail = split_bot_reply(message)
        self.seq += 1
        record = {"seq": self.seq, "ts": stamp, "profile": profile, "account": account,
                  "level": level, "feature": feature, "msg": msg}
        if detail:
            record["detail"] = detail
        return record


def record_matches(record, filters):
    if filters.get("profile") and record["profile"] != filters["profile"]:
        return False
    if filters.get("account"):
        try:
            if record["account"] != int(filters["account"]):
                return False
        except (TypeError, ValueError):
            return False
    feature = filters.get("feature")
    if feature and not (record["feature"] == feature or record["feature"].startswith(feature + ".")):
        return False
    if filters.get("level") and record["level"] != filters["level"]:
        return False
    needle = str(filters.get("search") or "").strip().casefold()
    if needle and needle not in record["msg"].casefold() and needle not in str(record.get("detail") or "").casefold():
        return False
    return True


def record_txt_line(record):
    """One TXT line (same five columns as the engine's own files)."""
    who = record["profile"] if record["account"] <= 1 else "{} #{}".format(record["profile"], record["account"])
    message = record["msg"] + (" · " + record["detail"] if record.get("detail") else "")
    return log_tools.format_line(record["ts"], who, record["level"], record["feature"], message)


# ------------------------------------------------------------------ the bridge

class UiBridge:
    def __init__(self, store, runtime=None, schema=None, platform="android", app_version="",
                 engine_version="", logs_path=None, state_dir=None, handlers=None,
                 extra_capabilities=(), clock=time.time):
        self.store = store
        self.runtime = runtime
        self.schema = build_schema(schema or {})
        self.platform = platform
        self.app_version = str(app_version or "")
        self.engine_version = str(engine_version or "")
        self.state_dir = state_dir
        self.handlers = dict(handlers or {})
        self.extra_capabilities = list(extra_capabilities or ())
        self.clock = clock
        self.lock = threading.RLock()
        self.events = deque(maxlen=400)
        self.pending = {}          # profile name -> (state, since)
        self.account_pending = {}  # (profile name, account index) -> (state, since)
        self.last_status = None
        self._names_checked = None  # clock() of the last look for detected Discord usernames
        state_path = os.path.join(state_dir, "ui_bridge_state.json") if state_dir else None
        self.log_tail = LogTail(logs_path, state_path)
        self.methods = {
            "hello": self._hello,
            "schema.get": lambda p: copy.deepcopy(self.schema),
            "profiles.list": self._profiles_list_call,
            "profile.get": self._profile_get,
            "profile.save": self._profile_save,
            "profile.create": self._profile_create,
            "profile.duplicate": self._profile_duplicate,
            "profile.rename": self._profile_rename,
            "profile.delete": self._profile_delete,
            "profile.action": self._profile_action,
            "profile.export": self._profile_export,
            "presets.export_text": self._presets_export_text,
            "presets.import_text": self._presets_import_text,
            "secrets.set": self._secrets_set,
            "secrets.remove": self._secrets_remove,
            "secrets.add_alts": self._secrets_add_alts,
            "secrets.reveal": self._secrets_reveal,
            "secrets.import_text": self._secrets_import_text,
            "runtime.status": lambda p: self._status(),
            "runtime.start": self._runtime_start,
            "runtime.stop": self._runtime_stop,
            "logs.query": self._logs_query,
            "logs.export_text": self._logs_export_text,
            "logs.clear": self._logs_clear,
        }
        if self._per_account():
            self.methods["runtime.start_account"] = self._runtime_start_account
            self.methods["runtime.stop_account"] = self._runtime_stop_account

    # -------------------------------------------------------------- transport

    def call(self, text):
        """JSON request text -> JSON reply text. Never raises."""
        request_id = None
        try:
            request = json.loads(str(text))
            if not isinstance(request, dict):
                raise BridgeError("invalid", "A request is a JSON object.")
            request_id = request.get("id")
            result = self.handle(str(request.get("method") or ""), request.get("params") or {})
            reply = {"v": API_VERSION, "id": request_id, "ok": True, "result": result}
        except BridgeError as error:
            reply = {"v": API_VERSION, "id": request_id, "ok": False, "error": self._error(error)}
        except ValueError as error:
            reply = {"v": API_VERSION, "id": request_id, "ok": False,
                     "error": {"code": "invalid", "message": "Bad request: {}".format(error)}}
        except Exception as error:  # the page always gets an answer
            reply = {"v": API_VERSION, "id": request_id, "ok": False,
                     "error": {"code": "internal", "message": log_tools.redact_text(str(error) or error.__class__.__name__)}}
        return json.dumps(reply, ensure_ascii=False)

    @staticmethod
    def _error(error):
        out = {"code": error.code, "message": error.message}
        if error.fields:
            out["fields"] = error.fields
        if error.extra:
            out.update(error.extra)
        return out

    def handle(self, method, params):
        if not isinstance(params, dict):
            raise BridgeError("invalid", "params must be an object")
        fn = self.methods.get(method)
        if fn is None and method in self.handlers:
            return self.handlers[method](params)
        if fn is None:
            raise BridgeError("unknown_method", method)
        with self.lock:
            return fn(params)

    def capabilities(self):
        return sorted(set(self.methods) | set(self.handlers) | set(self.extra_capabilities))

    def emit(self, event, data):
        self.events.append({"v": API_VERSION, "event": event, "data": data})

    NAMES_CHECK_SECONDS = 10.0

    def _store_detected_names(self, force=False):
        """Copy the Discord usernames running accounts recorded (mudae_core.account_names) into the profiles."""
        if not self.state_dir:
            return False
        now = self.clock()
        if not force and self._names_checked is not None and now - self._names_checked < self.NAMES_CHECK_SECONDS:
            return False
        self._names_checked = now
        found = account_names.detected_names(os.path.join(self.state_dir, STATE_FILE_NAME))
        if not found:
            return False
        with self.lock:
            profiles, tokens = self._load()
            changed = False
            for name, data in profiles.items():
                if account_names.merge_into(data, found, all_tokens(name, data, tokens)):
                    changed = True
            if changed:
                self._save(profiles, tokens)
            return changed

    def _profiles_list_call(self, params):
        try:
            self._store_detected_names(force=True)
        except Exception:
            pass
        return self._profiles_list(self._load())

    def poll(self):
        """Events since the last poll: new log lines, a changed status, queued events."""
        try:
            if self._store_detected_names():
                self._emit_profiles(self._load())
        except Exception:
            pass
        out = []
        while self.events:
            out.append(self.events.popleft())
        try:
            fresh = self.log_tail.read_new()
        except Exception:
            fresh = []
        if fresh:
            out.append({"v": API_VERSION, "event": "log", "data": {"lines": fresh[-2000:]}})
        try:
            with self.lock:
                status = self._status()
        except Exception:
            status = None
        if status is not None:
            signature = json.dumps(status, sort_keys=True)
            if signature != self.last_status:
                self.last_status = signature
                out.append({"v": API_VERSION, "event": "status", "data": status})
        return out

    def poll_json(self):
        return json.dumps(self.poll(), ensure_ascii=False)

    # -------------------------------------------------------------- storage

    def _load(self):
        try:
            profiles, tokens = self.store.load()
        except Exception as error:
            raise BridgeError("storage", "Saved profiles could not be read; nothing was changed. ({})".format(
                error.__class__.__name__))
        profiles = OrderedDict((str(k), dict(v) if isinstance(v, dict) else {}) for k, v in (profiles or {}).items())
        tokens = {str(k): v for k, v in (tokens or {}).items() if isinstance(v, str)}
        if not profiles:
            # First run: one empty profile to fill in.
            profiles["MAIN"] = self._new_profile_data()
            self._save(profiles, tokens)
        return profiles, tokens

    def _save(self, profiles, tokens):
        try:
            self.store.save(profiles, tokens)
        except Exception as error:
            raise BridgeError("storage", "Saving failed: {}".format(error.__class__.__name__))

    def _new_profile_data(self):
        data = OrderedDict()
        for key, field in self.schema["fields"].items():
            if key in INHERITED_KAKERA_FIELDS:
                continue
            data[key] = copy.deepcopy(field.get("default", ""))
        data["channel_id"] = ""
        data["roll_command"] = "wa"
        data["rolling"] = True
        data["tokens"] = []
        return data

    @staticmethod
    def _find(profiles, pid):
        """A profile by its id, which is its name (exact first, then ignoring case)."""
        key = str(pid if pid is not None else "")
        if key in profiles:
            return key, profiles[key]
        for name, data in profiles.items():
            if name.casefold() == key.casefold():
                return name, data
        raise BridgeError("not_found", "No such profile.")

    # -------------------------------------------------------------- profiles

    def _hello(self, params):
        return {"api": API_VERSION, "platform": self.platform, "app_version": self.app_version,
                "engine_version": self.engine_version, "capabilities": self.capabilities()}

    def _public_profile(self, name, data, tokens):
        values = all_tokens(name, data, tokens)
        accounts = []
        for index, value in enumerate(values or [""], 1):
            info = token_info(value)
            discord_name = account_names.name_for(data, value) if value else ""
            label = discord_name or (("…" + info["last4"]) if info["last4"] else ("token set" if info["set"] else "not signed in"))
            account = {"index": index, "label": label, "token": info}
            if discord_name:
                account["name"] = discord_name  # the Discord username, detected at login; never the token
            accounts.append(account)
        role = "main_with_alts" if len(values) > 1 else "main"
        return {"id": name, "name": name, "role": role, "accounts": accounts}

    def _profiles_list(self, loaded):
        profiles, tokens = loaded
        return [self._public_profile(name, data, tokens) for name, data in profiles.items()]

    def _emit_profiles(self, loaded):
        self.emit("profiles", self._profiles_list(loaded))

    def _profile_get(self, params):
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("id"))
        return {"id": name, "name": name, "revision": values_revision(name, data),
                "values": public_values(data), "notes": {},
                "uses_alts": len(all_tokens(name, data, tokens)) > 1}

    def _profile_save(self, params):
        patch = params.get("patch") or {}
        unset = params.get("unset") or []
        if not isinstance(patch, dict) or not isinstance(unset, list):
            raise BridgeError("invalid", "patch must be an object and unset a list")
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("id"))
        current = values_revision(name, data)
        if params.get("revision") not in (None, current):
            raise BridgeError("conflict", "The profile changed elsewhere; reload it.",
                              extra={"revision": current, "values": public_values(data)})
        fields = self.schema["fields"]
        errors = {}
        for key, value in patch.items():
            if key in SECRET_KEYS:
                errors[key] = "tokens are set with secrets.set"
            elif key not in fields:
                errors[key] = "unknown setting"
            else:
                problem = validate_value(fields[key], value)
                if problem:
                    errors[key] = problem
        for key in unset:
            if key in SECRET_KEYS or key not in fields:
                errors[str(key)] = "cannot be reset"
        if errors:
            raise BridgeError("invalid", "Some values are not valid.", fields=errors)
        for key, value in patch.items():
            data[key] = copy.deepcopy(value)
        for key in unset:
            data.pop(key, None)
        profiles[name] = data
        self._save(profiles, tokens)
        applied = "stored"
        if self._is_active(name):
            applied = "live" if self._apply_live(name, data, tokens) else "stored"
        return {"revision": values_revision(name, data), "applied": applied, "restart_required": [], "errors": []}

    @staticmethod
    def _clean_for_runtime(data):
        clean = copy.deepcopy(data)
        for key in SECRET_KEYS | {account_names.PROFILE_KEY}:
            clean.pop(key, None)
        return clean

    def _apply_live(self, name, data, tokens):
        if self.runtime is None:
            return False
        try:
            return bool(self.runtime.apply_live(name, self._clean_for_runtime(data), all_tokens(name, data, tokens)))
        except Exception:
            return False

    @staticmethod
    def _clean_name(params):
        return str(params.get("name") or "").strip()

    def _profile_create(self, params):
        profiles, tokens = self._load()
        name = self._clean_name(params)
        problem = profile_name_error(name, list(profiles))
        if problem:
            raise BridgeError("invalid", problem, fields={"name": problem})
        profiles[name] = self._new_profile_data()
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return self._public_profile(name, profiles[name], tokens)

    def _profile_duplicate(self, params):
        profiles, tokens = self._load()
        source_name, source = self._find(profiles, params.get("id"))
        name = self._clean_name(params)
        problem = profile_name_error(name, list(profiles))
        if problem:
            raise BridgeError("invalid", problem, fields={"name": problem})
        clone = copy.deepcopy(source)
        profiles[name] = clone
        if source_name in tokens:
            tokens[name] = tokens[source_name]
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return self._public_profile(name, clone, tokens)

    def _profile_rename(self, params):
        """Renames in place (same position); the tokens move with it. The new name is the new id."""
        profiles, tokens = self._load()
        old, data = self._find(profiles, params.get("id"))
        name = self._clean_name(params)
        if name == old:
            return self._public_profile(old, data, tokens)
        if self._is_active(old):
            raise BridgeError("busy", "Stop '{}' before renaming it.".format(old))
        problem = profile_name_error(name, list(profiles), ignore=old)
        if problem:
            raise BridgeError("invalid", problem, fields={"name": problem})
        renamed = OrderedDict((name if k == old else k, v) for k, v in profiles.items())
        renamed_tokens = {(name if k == old else k): v for k, v in tokens.items()}
        self._save(renamed, renamed_tokens)
        self.pending.pop(old, None)
        for key in [k for k in self.account_pending if k[0] == old]:
            self.account_pending.pop(key, None)
        self._emit_profiles((renamed, renamed_tokens))
        result = self._public_profile(name, data, renamed_tokens)
        result["previous_id"] = old
        return result

    def _profile_delete(self, params):
        profiles, tokens = self._load()
        name, _data = self._find(profiles, params.get("id"))
        if len(profiles) <= 1:
            raise BridgeError("invalid", "The last profile cannot be deleted.")
        if self._is_active(name):
            raise BridgeError("busy", "Stop '{}' before deleting it.".format(name))
        profiles.pop(name)
        tokens.pop(name, None)
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {}

    def _profile_action(self, params):
        action = str(params.get("action") or "")
        field_key = ACTION_FIELDS.get(action)
        if field_key is None:
            raise BridgeError("invalid", "Unknown action.")
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("id"))
        try:
            data[field_key] = int(data.get(field_key) or 0) + 1
        except (TypeError, ValueError):
            data[field_key] = 1
        if action == "fast_setup_again":
            data["fast_setup"] = True
        profiles[name] = data
        self._save(profiles, tokens)
        live = self._is_active(name) and self._apply_live(name, data, tokens)
        return {"queued": True, "action": action, "applied": "live" if live else "stored",
                "revision": values_revision(name, data)}

    def _profile_export(self, params):
        profiles, _tokens = self._load()
        name, data = self._find(profiles, params.get("id"))
        clean = self._clean_for_runtime(data)
        return {"name": name, "json": json.dumps({name: clean}, ensure_ascii=False, indent=2)}

    def _presets_export_text(self, params):
        """One profile (``id``) or every profile as presets text for a .txt file; never a token.

        The text is the same named map presets.import_text reads back (and presets.json holds).
        """
        profiles, _tokens = self._load()
        if params.get("id"):
            name, data = self._find(profiles, params.get("id"))
            chosen = OrderedDict([(name, self._clean_for_runtime(data))])
            stem = re.sub(r"[^A-Za-z0-9 _.-]+", "", name).strip(" .") or "profile"
            file_name = "{}-preset-{}.txt".format(APP_NAME, stem)
        else:
            chosen = OrderedDict((n, self._clean_for_runtime(d)) for n, d in profiles.items())
            file_name = "{}-presets.txt".format(APP_NAME)
        text = json.dumps(chosen, ensure_ascii=False, indent=2) + "\n"
        return {"text": text, "count": len(chosen), "name": file_name}

    def _presets_import_text(self, params):
        """A presets file (named map, ``{"presets": {…}}`` or one flat preset) -> profiles; tokens go to the store."""
        try:
            root = json.loads(str(params.get("text") or ""), object_pairs_hook=OrderedDict)
        except ValueError as error:
            raise BridgeError("invalid", "The file is not valid JSON ({}).".format(error))
        if not isinstance(root, dict):
            raise BridgeError("invalid", "The file must hold a JSON object.")
        profiles, tokens = self._load()
        if isinstance(root.get("presets"), dict):
            staged = root["presets"]
        elif any(key in root and not isinstance(root[key], dict) for key in self.schema["fields"]):
            counter = len(profiles) + 1
            while "profile-{}".format(counter) in profiles:
                counter += 1
            staged = {str(params.get("name") or "profile-{}".format(counter)): root}
        else:
            staged = root
        imported = []
        for name, data in staged.items():
            if not isinstance(data, dict):
                raise BridgeError("invalid", "Value for profile '{}' is not a preset object.".format(name))
            name = str(name).strip()
            existing_name = next((k for k in profiles if k.casefold() == name.casefold()), None)
            target = existing_name or name
            problem = None if existing_name else profile_name_error(name, list(profiles))
            if problem:
                raise BridgeError("invalid", problem)
            data = dict(data)
            imported_tokens = (decode_token_values(data.get("token")) + decode_token_values(data.get("tokens"))
                               + _decode_additional(data.get("additional_tokens")))
            previous = all_tokens(target, profiles.get(target) or {}, tokens)
            for key in SECRET_KEYS:
                data.pop(key, None)
            for key, field in self.schema["fields"].items():
                if key not in data and key not in INHERITED_KAKERA_FIELDS:
                    data[key] = copy.deepcopy(field.get("default", ""))
            profiles[target] = data
            set_canonical_tokens(target, data, tokens, (imported_tokens or []) + previous)
            imported.append(target)
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {"imported": imported}

    # -------------------------------------------------------------- secrets (write-only)

    @staticmethod
    def _valid_token(token):
        return bool(TOKEN_RE.match(token)) and not token.startswith(DPAPI_PREFIX)

    def _secrets_set(self, params):
        token = str(params.get("token") or "").strip()
        if not self._valid_token(token):
            raise BridgeError("invalid", "That does not look like a token.", fields={"token": "not a token"})
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("profile_id"))
        values = all_tokens(name, data, tokens)
        slot = params.get("slot")
        index = params.get("index")
        if slot == "main" or index == 1:
            # The bar replaces the main: the old main is dropped, not kept as an alt (it used to be
            # pushed to alt 1, so clearing the new main brought the old one back).
            old_main = values[0] if values else None
            if token in values:
                values.remove(token)
            if old_main is not None and old_main in values:
                values.remove(old_main)
            values.insert(0, token)
            new_index = 1
        elif isinstance(index, int) and 2 <= index <= len(values):
            if token in values and values.index(token) != index - 1:
                raise BridgeError("invalid", "That token is already another account of this profile.", fields={"token": "duplicate"})
            values[index - 1] = token
            new_index = index
        else:
            if token in values:
                raise BridgeError("invalid", "That token is already an account of this profile.", fields={"token": "duplicate"})
            values.append(token)
            new_index = len(values)
        set_canonical_tokens(name, data, tokens, values)
        profiles[name] = data
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {"index": new_index, "token": token_info(token), "restart_needed": self._is_active(name)}

    def _secrets_remove(self, params):
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("profile_id"))
        values = all_tokens(name, data, tokens)
        index = params.get("index")
        if not isinstance(index, int) or not 1 <= index <= len(values):
            raise BridgeError("not_found", "No such account.")
        # Removing the main makes the first alt the main (the runtime already treats the first token so).
        values.pop(index - 1)
        set_canonical_tokens(name, data, tokens, values)
        profiles[name] = data
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {"restart_needed": self._is_active(name)}

    def _secrets_add_alts(self, params):
        """«Account Tokens (multi-account)» + Add: one or more alts, appended in order, all or none.

        ``tokens`` is a list, or ``text`` holds tokens separated by spaces, commas or new lines.
        Refused as a whole (with the entry's position, never its text): not a token, given twice,
        already the main or an alt of this profile.
        """
        raw = params.get("tokens")
        if raw is None:
            raw = re.split(r"[\s,]+", str(params.get("text") or ""))
        if not isinstance(raw, list):
            raise BridgeError("invalid", "tokens must be a list.")
        wanted = [str(item or "").strip() for item in raw]
        wanted = [item for item in wanted if item]
        if not wanted:
            raise BridgeError("invalid", "Paste at least one token.", fields={"tokens": "empty"})
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("profile_id"))
        values = all_tokens(name, data, tokens)
        seen = set()
        for position, token in enumerate(wanted, 1):
            label = "Entry {}".format(position) if len(wanted) > 1 else "That entry"
            if not self._valid_token(token):
                raise BridgeError("invalid", "{} does not look like a token.".format(label), fields={"tokens": "not a token"})
            if token in seen:
                raise BridgeError("invalid", "{} is pasted twice.".format(label), fields={"tokens": "duplicate"})
            if values and token == values[0]:
                raise BridgeError("invalid", "{} is the main token of this profile.".format(label), fields={"tokens": "duplicate"})
            if token in values:
                raise BridgeError("invalid", "{} is already an alt of this profile.".format(label), fields={"tokens": "duplicate"})
            seen.add(token)
        if not values:
            raise BridgeError("invalid", "Set the account token (the main) first.", fields={"tokens": "no main"})
        set_canonical_tokens(name, data, tokens, values + wanted)
        profiles[name] = data
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {"added": len(wanted), "accounts": len(values) + len(wanted), "restart_needed": self._is_active(name)}

    def _secrets_reveal(self, params):
        """The main token of one profile, for the eye of the «Account token» bar only (user gesture).

        Never cached, logged or emitted here; an unknown profile is refused. Alts are not revealed.
        """
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("profile_id"))
        values = all_tokens(name, data, tokens)
        return {"index": 1, "token": values[0] if values else ""}

    def _secrets_import_text(self, params):
        """A .mudae-secrets.json style file: {preset name: token or [tokens]}. Answers counts only."""
        try:
            root = json.loads(str(params.get("text") or ""))
        except ValueError as error:
            raise BridgeError("invalid", "The file is not valid JSON ({}).".format(error))
        if not isinstance(root, dict):
            raise BridgeError("invalid", "The file must hold a JSON object.")
        profiles, tokens = self._load()
        imported = encrypted = invalid = 0
        for key, raw in root.items():
            if isinstance(raw, list):
                invalid += sum(1 for item in raw if not isinstance(item, str))
            elif not isinstance(raw, (str, type(None))):
                invalid += 1
            values = decode_token_values(raw)
            # Windows DPAPI values only open on the PC that wrote them.
            portable = [v for v in values if not v.upper().startswith(DPAPI_PREFIX.upper())]
            encrypted += len(values) - len(portable)
            target = str(key)
            if not portable:
                continue
            data = profiles.get(target)
            if data is None:
                data = self._new_profile_data()
                profiles[target] = data
            set_canonical_tokens(target, data, tokens, portable)
            imported += len(portable)
        self._save(profiles, tokens)
        self._emit_profiles((profiles, tokens))
        return {"imported": imported, "encrypted_skipped": encrypted, "invalid": invalid}

    # -------------------------------------------------------------- runtime

    def _per_account(self):
        return self.runtime is not None and callable(getattr(self.runtime, "stop_accounts", None))

    def _snapshot(self):
        if self.runtime is None:
            return {"service": "STOPPED", "active": {}, "accounts": None}
        try:
            snap = self.runtime.snapshot() or {}
        except Exception:
            snap = {}
        accounts = snap.get("accounts")
        if isinstance(accounts, dict):
            clean = {}
            for name, indexes in accounts.items():
                try:
                    clean[str(name)] = sorted({int(i) for i in (indexes or ()) if int(i) >= 1})
                except (TypeError, ValueError):
                    continue
            accounts = clean
        else:
            accounts = None  # a runtime that knows only a count per profile
        return {"service": str(snap.get("service") or "STOPPED").upper(), "active": dict(snap.get("active") or {}),
                "accounts": accounts}

    def _is_active(self, name):
        return name in self._snapshot()["active"]

    @staticmethod
    def _running_indexes(name, snap, count):
        """The account indexes of ``name`` that run now (1 = the main)."""
        if name not in snap["active"]:
            return set()
        if snap.get("accounts") is not None and name in snap["accounts"]:
            return set(snap["accounts"][name])
        running = int(snap["active"].get(name) or 0)
        return set(range(1, max(running, 1) + 1)) if count else set()

    def _fresh_pending(self, store, key, now):
        pending = store.get(key)
        if pending and now - pending[1] > PENDING_SECONDS:
            store.pop(key, None)
            return None
        return pending

    def _account_state(self, name, index, value, state, running_set, snap, now):
        key = (name, index)
        mine = self._fresh_pending(self.account_pending, key, now)
        if not value:
            return "no_token"
        if index in running_set and state != "starting":
            if mine and mine[0] == "starting":
                self.account_pending.pop(key, None)
                mine = None
            return "stopping" if (state == "stopping" or (mine and mine[0] == "stopping")) else "running"
        if mine and mine[0] == "starting" and (snap["service"] != "STOPPED" or now - mine[1] < 5.0):
            # A first start on Android: the service is still STOPPED for a moment.
            return "starting"
        if state == "starting" and (snap["accounts"] is None or name not in snap["active"]):
            return "starting"
        if mine and mine[0] == "stopping":
            self.account_pending.pop(key, None)
        return "stopped"

    def _status(self):
        profiles, tokens = self._load()
        snap = self._snapshot()
        now = self.clock()
        out = {"state": "stopped", "service": snap["service"].lower(), "profiles": {}}
        any_running = False
        for name, data in profiles.items():
            active = name in snap["active"]
            pending = self._fresh_pending(self.pending, name, now)
            if active:
                state = "stopping" if (snap["service"] == "STOPPING" or (pending and pending[0] == "stopping")) else "running"
                if pending and pending[0] == "starting":
                    self.pending.pop(name, None)
            elif pending and pending[0] == "starting" and snap["service"] != "STOPPED":
                state = "starting"
            else:
                state = "stopped"
                if pending and pending[0] == "stopping":
                    self.pending.pop(name, None)
            values = all_tokens(name, data, tokens)
            running_set = self._running_indexes(name, snap, len(values))
            accounts = []
            for index, value in enumerate(values or [""], 1):
                account_state = self._account_state(name, index, value, state, running_set, snap, now)
                accounts.append({"index": index, "state": account_state, "claim": "unknown", "rolls": None, "next": []})
            states = [a["state"] for a in accounts]
            if state == "stopped" and "starting" in states:
                state = "starting"
            elif state == "running" and "running" not in states and "stopping" in states:
                state = "stopping"
            any_running = any_running or state in ("running", "starting")
            out["profiles"][name] = {"state": state, "accounts": accounts,
                                     "running": states.count("running"),
                                     "total": sum(1 for v in values if v)}
        if any_running:
            out["state"] = "running"
        return out

    def _runtime_start(self, params):
        ids = params.get("ids") or []
        if not isinstance(ids, list):
            raise BridgeError("invalid", "ids must be a list")
        if self.runtime is None:
            raise BridgeError("unavailable", "This host cannot run profiles.")
        profiles, tokens = self._load()
        selected, selected_tokens, accepted, skipped = OrderedDict(), OrderedDict(), [], []
        snap = self._snapshot()
        for pid in ids:
            try:
                name, data = self._find(profiles, pid)
            except BridgeError:
                skipped.append({"id": pid, "reason": "not_found"})
                continue
            values = all_tokens(name, data, tokens)
            if not values:
                skipped.append({"id": name, "reason": "no_token"})
                continue
            clean = self._clean_for_runtime(data)
            if name in snap["active"]:
                extra = self._start_missing_accounts(name, clean, values, snap)
                if extra is None:
                    skipped.append({"id": name, "reason": "already_running"})
                    continue
            selected[name] = clean
            # The runtime's payload: a JSON-array text per profile (main first).
            selected_tokens[name] = json.dumps(values)
            accepted.append(name)
        if selected:
            self.runtime.start(selected, selected_tokens)
            for name in accepted:
                if name not in snap["active"]:
                    self.pending[name] = ("starting", self.clock())
        return {"accepted": accepted, "skipped": skipped}

    def _start_missing_accounts(self, name, clean, values, snap):
        """A profile that runs only some of its accounts: Start (or Start all) adds the others.

        Returns the indexes put in ``clean["_run_accounts"]``, or None when nothing is missing
        (or the runtime cannot run single accounts).
        """
        missing = sorted(set(range(1, len(values) + 1)) - self._running_indexes(name, snap, len(values)))
        if not self._per_account() or snap.get("accounts") is None or not missing:
            return None
        clean["_run_accounts"] = missing
        for index in missing:
            self.account_pending[(name, index)] = ("starting", self.clock())
        return missing

    def _runtime_stop(self, params):
        if self.runtime is None:
            raise BridgeError("unavailable", "This host cannot run profiles.")
        profiles, _tokens = self._load()
        if params.get("all"):
            self.runtime.stop(None)
            ids = list(profiles)
            for name in ids:
                self.pending[name] = ("stopping", self.clock())
            return {"accepted": ids, "skipped": []}
        ids = params.get("ids") or []
        if not isinstance(ids, list):
            raise BridgeError("invalid", "ids must be a list")
        active = self._snapshot()["active"]
        names, skipped = [], []
        for pid in ids:
            try:
                name, _data = self._find(profiles, pid)
            except BridgeError:
                skipped.append({"id": pid, "reason": "not_found"})
                continue
            if name not in active:
                self.pending.pop(name, None)
                skipped.append({"id": name, "reason": "not_running"})
                continue
            names.append(name)
        if names:
            # Stopping every running profile is a full stop.
            self.runtime.stop(None if set(names) >= set(active) else names)
            for name in names:
                self.pending[name] = ("stopping", self.clock())
        return {"accepted": names, "skipped": skipped}

    def _account_params(self, params):
        index = params.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 1:
            raise BridgeError("invalid", "index must be an account number (1 = the main).")
        profiles, tokens = self._load()
        name, data = self._find(profiles, params.get("id"))
        values = all_tokens(name, data, tokens)
        if index > max(len(values), 1):
            raise BridgeError("not_found", "No such account.")
        return name, data, values, index

    def _runtime_start_account(self, params):
        """Home: run ONE account of a profile (the main or one alt); the others keep their state.

        Starts the runtime when nothing runs. A second tap while it starts or runs changes nothing.
        """
        name, data, values, index = self._account_params(params)
        if not values or not values[index - 1]:
            return {"accepted": False, "reason": "no_token", "id": name, "index": index}
        snap = self._snapshot()
        if index in self._running_indexes(name, snap, len(values)):
            return {"accepted": False, "reason": "already_running", "id": name, "index": index}
        clean = self._clean_for_runtime(data)
        clean["_run_accounts"] = [index]
        self.runtime.start(OrderedDict([(name, clean)]), OrderedDict([(name, json.dumps(values))]))
        self.account_pending[(name, index)] = ("starting", self.clock())
        if self.pending.get(name, ("",))[0] == "stopping":
            self.pending.pop(name, None)
        return {"accepted": True, "id": name, "index": index}

    def _runtime_stop_account(self, params):
        """Home: stop ONE account of a profile; the profile's other accounts keep running.

        Stopping the last running account of the profile is the profile's Stop (and the last
        running profile's Stop is the full stop, as ``runtime.stop``).
        """
        name, _data, values, index = self._account_params(params)
        snap = self._snapshot()
        running = self._running_indexes(name, snap, len(values))
        if index not in running:
            self.account_pending.pop((name, index), None)
            return {"accepted": False, "reason": "not_running", "id": name, "index": index}
        if running <= {index}:
            self.runtime.stop(None if set(snap["active"]) <= {name} else [name])
            self.pending[name] = ("stopping", self.clock())
        else:
            self.runtime.stop_accounts(name, [index])
        self.account_pending[(name, index)] = ("stopping", self.clock())
        return {"accepted": True, "id": name, "index": index}

    # -------------------------------------------------------------- logs

    def _filtered(self, params):
        self.log_tail.read_new()
        filters = {k: params.get(k) for k in ("profile", "account", "feature", "level", "search")}
        records = [r for r in self.log_tail.records if record_matches(r, filters)]
        after = params.get("after_seq")
        before = params.get("before_seq")
        if isinstance(after, int):
            records = [r for r in records if r["seq"] > after]
        if isinstance(before, int):
            records = [r for r in records if r["seq"] < before]
        return records

    def _logs_query(self, params):
        try:
            limit = max(1, min(MAX_LOG_RECORDS, int(params.get("limit") or 2000)))
        except (TypeError, ValueError):
            limit = 2000
        records = self._filtered(params)
        return {"lines": [dict(r) for r in records[-limit:]], "last_seq": self.log_tail.seq}

    def _logs_export_text(self, params):
        records = self._filtered(params)
        text = log_tools.export_text([record_txt_line(r) for r in records])
        return {"text": text, "count": len(records), "name": log_tools.export_file_name()}

    def _logs_clear(self, params):
        self.log_tail.clear()
        return {}
