"""Persistent per-account sections keyed by the Discord user ID."""

import json
import os
import threading

from .config import atomic_write_json

STATE_FILE_NAME = "account_state.json"
_STATE_VERSION = 1


def default_state_path(base_dir):
    base = os.environ.get("MUDAREMOTE_RUNTIME_HOME") or base_dir
    return os.path.join(base, STATE_FILE_NAME)


class AccountStateStore:
    """Thread-safe JSON store for account sections."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._data = None

    def _load_locked(self):
        if self._data is None:
            accounts = {}
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict) and isinstance(loaded.get("accounts"), dict):
                    accounts = {
                        key: value for key, value in loaded["accounts"].items() if isinstance(value, dict)
                    }
            except (OSError, ValueError):
                pass
            self._data = {"version": _STATE_VERSION, "accounts": accounts}
        return self._data

    def get(self, key, section):
        with self._lock:
            value = self._load_locked()["accounts"].get(str(key), {}).get(section)
            return json.loads(json.dumps(value)) if value is not None else None

    def put(self, key, section, value):
        with self._lock:
            key = str(key)
            accounts = self._load_locked()["accounts"].copy()
            entry = accounts.get(key, {}).copy()
            if value is None:
                entry.pop(section, None)
            else:
                entry[section] = json.loads(json.dumps(value))
            if entry:
                accounts[key] = entry
            else:
                accounts.pop(key, None)
            data = {"version": _STATE_VERSION, "accounts": accounts}
            atomic_write_json(self.path, data, indent=2)
            self._data = data

    def reload(self):
        with self._lock:
            self._data = None
            self._load_locked()
