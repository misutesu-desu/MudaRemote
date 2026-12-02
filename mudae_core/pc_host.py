"""PC host of the ``muda-bridge/1`` contract: the web interface in a desktop window.

A loopback HTTP server (127.0.0.1, OS-chosen port, a fresh key per launch)
serves the page files under ``ui/shared`` and ``ui/pc`` and the same bridge
the Android app serves (mudae_core.ui_bridge):

* ``POST /api/call`` - one ``{v,id,method,params}`` request -> the reply JSON.
* ``GET /api/events`` - NDJSON, one ``{v,event,data}`` per line, open until
  the page or the host goes away.

Both need the launch key in ``X-Muda-Key`` and a ``Host`` of
``127.0.0.1:<port>`` or ``localhost:<port>`` (DNS-rebinding guard); no CORS
headers are ever sent. The page gets the key once, in the URL fragment.

Here the host gives UiBridge what the Android app gives it: profiles in
``presets.json`` with tokens in the desktop secret store (mudae_core.secrets,
keyed by the preset name, exactly as the classic editor stores them),
start/stop through mudae_core.bot_runtime.RuntimeManager, and the PC side of
the page's native methods (window, clipboard, file import, TXT export,
updates through mudae_core.updater and the original's release source).

``python mudae_app.py`` (or the MudaRemote exe) opens this interface;
``--classic`` opens the classic editor; ``--preset``, ``--all`` and
``--stagger-index`` keep running presets headless as before.
"""

import argparse
import datetime
import hmac
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import logs as log_tools
from .account_roles import account_run_note
from .ui_bridge import API_VERSION, BridgeError, UiBridge, all_tokens

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_IMPORT_BYTES = 4 * 1024 * 1024
POLL_SECONDS = 0.5
IDLE_PING_SECONDS = 15.0
MAX_EVENT_CLIENTS = 4
LOG_ROTATE_BYTES = 8 * 1024 * 1024
# The file the page tails, in the logs folder beside the per-preset files of BotLogger.
INTERFACE_LOG_NAME = "interface.log"
STATIC_FOLDERS = ("shared", "pc")
# Development only (the fake bridge and its fixture): never served, never packed.
DEV_ONLY_FILES = frozenset({"bridge.fake.js", "fixture.schema.js"})
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}
# Same policy as the Android WebView host (WebUiActivity.CSP).
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECRET_FIELDS = ("token", "tokens", "additional_tokens")
# The page's names for methods whose engine side takes text (the host reads the file).
IMPORT_METHODS = {"presets.import": "presets.import_text", "secrets.import": "secrets.import_text"}


def base_path():
    """Where presets.json, settings.json and the logs live: the exe's folder, or the project folder."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_root():
    """Where the packed ui/ folder is: the PyInstaller bundle, or the project folder."""
    return getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_schema(root=None):
    """The page schema: the copy packed at build time, else generated from the editor source."""
    root = root or resource_root()
    packed = os.path.join(root, "ui_schema", "android_schema.json")
    try:
        if os.path.isfile(packed):
            with open(packed, "r", encoding="utf-8") as handle:
                return json.load(handle, object_pairs_hook=OrderedDict)
        generator = os.path.join(root, "android", "generate_schema.py")
        if os.path.isfile(generator):
            import importlib.util
            import tempfile
            spec = importlib.util.spec_from_file_location("_muda_generate_schema", generator)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            with tempfile.TemporaryDirectory() as folder:
                module.main(root, folder)
                with open(os.path.join(folder, "android_schema.json"), "r", encoding="utf-8") as handle:
                    return json.load(handle, object_pairs_hook=OrderedDict)
    except Exception:
        pass
    return {}


def _error_reply(request_id, code, message):
    return json.dumps({"v": API_VERSION, "id": request_id, "ok": False,
                       "error": {"code": code, "message": message}}, ensure_ascii=False)


# ------------------------------------------------------------------ storage

class PresetsStore:
    """UiBridge ``store``: profiles in presets.json (no tokens), tokens in the desktop secret store.

    The layout UiBridge expects: the main token in ``tokens[name]``, alts in
    ``data["tokens"]``. On disk the file keeps no token; the secret store holds
    each preset's list (main first) under the preset NAME, exactly as the
    classic editor stores it (``SecretStore.get_tokens/set_tokens``). A token
    still written in presets.json by an old version is read once and moved
    to the secret store at the next save.
    """

    def __init__(self, presets_path, secret_store):
        self.path = presets_path
        self.secrets = secret_store
        self.known = {}      # preset name -> the token list last read or written
        self.extra = OrderedDict()  # top-level entries that are not presets, written back untouched
        self.lock = threading.Lock()

    def load(self):
        with self.lock:
            raw = OrderedDict()
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as handle:
                    raw = json.load(handle, object_pairs_hook=OrderedDict)
            if not isinstance(raw, dict):
                raise ValueError("presets.json is not an object")
            profiles, tokens, known, extra = OrderedDict(), {}, {}, OrderedDict()
            for name, data in raw.items():
                if not isinstance(data, dict):
                    extra[name] = data
                    continue
                data = OrderedDict(data)
                legacy = all_tokens(name, data, {})
                for key in SECRET_FIELDS:
                    data.pop(key, None)
                values = list(self.secrets.get_tokens(name, legacy or None) or [])
                # A token found only in the file is not in the secret store yet: the next save moves it.
                known[name] = [] if (legacy and values == legacy) else values
                if values:
                    tokens[name] = values[0]
                data["tokens"] = values[1:]
                profiles[name] = data
            self.known, self.extra = known, extra
            return profiles, tokens

    def save(self, profiles, tokens):
        from .config import atomic_write_json
        with self.lock:
            out, known = OrderedDict(), {}
            for name, data in profiles.items():
                values = all_tokens(name, data, tokens)
                clean = OrderedDict((k, v) for k, v in data.items() if k not in SECRET_FIELDS)
                if self.known.get(name, []) != values:
                    self.secrets.set_tokens(name, values)
                known[name] = values
                # The classic editor keeps an empty "token" key; so does this file.
                clean["token"] = ""
                out[name] = clean
            for name in set(self.known) - set(known):
                if self.known[name]:
                    self.secrets.set_tokens(name, [])
            for name, value in self.extra.items():
                out.setdefault(name, value)
            # Secrets first: when the secret store fails, the file is left as it was.
            atomic_write_json(self.path, out)
            self.known = known


# ------------------------------------------------------------------ runtime

class PcRuntime:
    """UiBridge ``runtime`` over RuntimeManager (one instance per account, in this process)."""

    LIVE = ("starting", "running", "stopping")

    def __init__(self, log_path=None, manager=None):
        self.log_path = log_path
        self._manager = manager
        self.instances = {}  # profile name -> {account index: instance id}
        self.counts = {}     # profile name -> how many tokens it had at its last start
        self.lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.stoppers = []

    @property
    def manager(self):
        if self._manager is None:
            from .bot_runtime import RuntimeManager
            self._manager = RuntimeManager(event_callback=self._on_event)
        return self._manager

    # ---- log file the page tails (same line shape as every engine log)
    def write_log(self, who, level, message):
        if not self.log_path:
            return
        try:
            line = log_tools.build_line(datetime.datetime.now(), who or "MudaRemote", level or "INFO", str(message))
            folder = os.path.dirname(self.log_path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with self.log_lock, open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(line.replace("\n", " ") + "\n")
        except Exception:
            pass

    def _on_event(self, event):
        try:
            data = event.data or {}
            if event.event_type == "log":
                self.write_log(data.get("preset_name"), data.get("level"), data.get("message", ""))
            elif event.event_type == "state_change" and data.get("error"):
                self.write_log(event.instance_id, "ERROR", data.get("error"))
        except Exception:
            pass

    # ---- helpers
    def _statuses(self):
        if self._manager is None:
            return {}
        try:
            return self.manager.get_all_statuses()
        except Exception:
            return {}

    def _live_indexes(self, name, statuses=None):
        statuses = self._statuses() if statuses is None else statuses
        return {index for index, iid in self.instances.get(name, {}).items()
                if (statuses.get(iid) or {}).get("state") in self.LIVE}

    def _forget(self, iid):
        try:
            return self.manager.remove_instance(iid)
        except KeyError:
            return True

    def _start_one(self, name, data, values, index, live_count):
        """One account (``index``: 1 = the main) as its own instance, as start_instances_from_preset does."""
        from .runtime import active_stagger_seconds
        iid = "{}-{}".format(name.replace(" ", "-"), index)
        if not self._forget(iid):
            self.write_log(name, "WARN", "Could not start account {}: its previous run has not ended yet; "
                                         "press Start again in a moment.".format(index))
            return
        payload = dict(data, _source_preset_name=name, _account_index=index, _account_count=len(values),
                       persistent_stagger_seconds=active_stagger_seconds(live_count))
        self.instances.setdefault(name, {})[index] = self.manager.start_instance(
            preset_name=name if index == 1 else "{} #{}".format(name, index), preset_data=payload,
            credentials={"token": values[index - 1]}, instance_id=iid, block=False)

    # ---- the contract
    def start(self, profiles, tokens):
        """Start profiles; a profile with ``_run_accounts`` starts only those accounts (the rest keep their state)."""
        with self.lock:
            for name, data in profiles.items():
                try:
                    data = dict(data)
                    wanted = data.pop("_run_accounts", None)
                    values = tokens.get(name)
                    values = json.loads(values) if isinstance(values, str) else list(values or [])
                    statuses = self._statuses()
                    live = self._live_indexes(name, statuses)
                    if wanted is None and not live:
                        for old in self.instances.pop(name, {}).values():
                            self._forget(old)
                        ids = self.manager.start_instances_from_preset(name, data, {"tokens": values}, block=False)
                        self.instances[name] = {index: iid for index, iid in enumerate(ids, 1)}
                    else:
                        wanted = range(1, len(values) + 1) if wanted is None else wanted
                        live_count = sum(1 for st in statuses.values() if (st or {}).get("state") in self.LIVE)
                        for index in sorted({int(i) for i in wanted}):
                            if 1 <= index <= len(values) and index not in live:
                                self._start_one(name, data, values, index, live_count)
                                live_count += 1
                    self.counts[name] = len(values)
                except Exception as error:
                    self.write_log(name, "ERROR", "Could not start: {}".format(
                        log_tools.redact_text(str(error) or error.__class__.__name__)))

    def stop(self, names):
        with self.lock:
            wanted = list(self.instances) if names is None else [n for n in names if n in self.instances]
            ids = [iid for name in wanted for iid in self.instances.get(name, {}).values()]
        self._stop_later(ids)

    def stop_accounts(self, name, indexes):
        """Stop some accounts of one profile; its other accounts keep running."""
        with self.lock:
            mine = self.instances.get(name, {})
            chosen = sorted({int(i) for i in indexes or ()} & set(mine))
            ids = [mine[i] for i in chosen]
            still = sorted(self._live_indexes(name) - set(chosen))
        note = account_run_note(chosen, still)
        if note:
            self.write_log(name, "INFO", note)
        self._stop_later(ids)

    def _stop_later(self, ids):
        if not ids:
            return
        worker = threading.Thread(target=self._stop_ids, args=(ids,), name="muda-stop", daemon=True)
        self.stoppers.append(worker)
        worker.start()

    def _stop_ids(self, ids, timeout=12.0):
        for iid in ids:
            try:
                self.manager.stop_instance(iid, timeout=timeout)
            except Exception:
                pass

    def apply_live(self, name, data, tokens):
        with self.lock:
            accounts = dict(self.instances.get(name, {}))
            count = self.counts.get(name, len(accounts))
        if not accounts or count != len(tokens):
            return False  # a token was added or removed: that needs a start
        queued = False
        for index, iid in sorted(accounts.items()):
            try:
                status = self.manager.get_status(iid)
                if status.get("state") != "running":
                    continue
                stagger = (status.get("active_preset") or {}).get("persistent_stagger_seconds")
                payload = dict(data, _source_preset_name=name, _account_index=index, _account_count=len(tokens))
                if stagger is not None:
                    payload["persistent_stagger_seconds"] = stagger
                queued = self.manager.apply_preset(iid, payload).get("status") == "queued" or queued
            except Exception:
                continue
        return queued

    def snapshot(self):
        with self.lock:
            instances = {name: dict(ids) for name, ids in self.instances.items()}
        statuses = self.manager.get_all_statuses() if (self._manager is not None and instances) else {}
        active, accounts, states = {}, {}, set()
        for name, ids in instances.items():
            live = {index: statuses[iid]["state"] for index, iid in ids.items()
                    if iid in statuses and statuses[iid].get("state") in self.LIVE}
            if live:
                active[name] = len(live)
                accounts[name] = sorted(live)
                states.update(live.values())
        service = ("RUNNING" if "running" in states else "STARTING" if "starting" in states
                   else "STOPPING" if "stopping" in states else "STOPPED")
        return {"service": service, "active": active, "accounts": accounts}

    def shutdown(self, timeout=12.0):
        """Stop every account and wait (the window was closed)."""
        if self._manager is not None:
            try:
                self._manager.shutdown_all(timeout=timeout)
            except Exception:
                pass
        for worker in self.stoppers:
            worker.join(timeout)


# ------------------------------------------------------------------ updates

class PcUpdates:
    """``updates.*`` on PC: the exe (or the source folder) updates as one program."""

    def __init__(self, base, frozen=None, session=None, on_restart=None, emit=None):
        self.base = base
        self.frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
        self._session = session
        self.on_restart = on_restart
        self.emit = emit
        self.lock = threading.Lock()
        self.offer = None      # {"version", "notes"}
        self.manifest = None
        self.phase = "idle"
        self.message = ""
        self.last_check = 0

    @property
    def session(self):
        if self._session is None:
            import requests
            self._session = requests
        return self._session

    def handlers(self):
        return {
            "updates.state": lambda p: {"app": self.state()},
            "updates.check": self.check,
            "updates.install": self.install,
            "updates.set": self.set,
            "updates.versions": self.versions,
        }

    def state(self):
        from .versioning import CURRENT_VERSION, load_startup_update_check_setting, resolve_update_channel
        try:
            channel = resolve_update_channel(None, CURRENT_VERSION, self.base)
        except ValueError:
            channel = "main"
        return {"installed": CURRENT_VERSION, "phase": self.phase, "message": self.message,
                "auto_check": load_startup_update_check_setting(self.base), "beta": channel == "beta",
                "channel": channel, "last_check": self.last_check, "offer": self.offer,
                "frozen": self.frozen, "git": os.path.isdir(os.path.join(self.base, ".git"))}

    def _changed(self):
        if self.emit:
            try:
                self.emit("updates", self.state())
            except Exception:
                pass

    def check(self, params):
        from .updater import discover_update_manifest, format_update_changelog
        from .versioning import CURRENT_VERSION, resolve_update_channel
        with self.lock:
            channel = resolve_update_channel(None, CURRENT_VERSION, self.base)
            found = discover_update_manifest(self.session, current_version=CURRENT_VERSION, channel=channel,
                                             frozen=self.frozen)
            self.last_check = int(time.time() * 1000)
            status = found.get("status")
            if status == "available":
                self.manifest = found.get("manifest")
                self.offer = {"version": found.get("version"), "notes": format_update_changelog(self.manifest or {})}
                self.phase, self.message, result = "offer", "", "available"
            elif status == "current":
                self.manifest, self.offer = None, None
                self.phase, self.message, result = "idle", "", "up_to_date"
            else:
                self.phase, self.message, result = "failed", str(found.get("error") or "check failed"), "failed"
        self._changed()
        out = {"result": result, "app": self.state()}
        if result == "available":
            out["version"] = self.offer["version"]
        if result == "failed":
            out["kind"] = self.message
        return out

    def install(self, params):
        from .updater import apply_update, install_specific_version
        from .versioning import CURRENT_VERSION
        tag = str(params.get("tag") or "").strip()
        with self.lock:
            if not tag and not self.manifest:
                raise BridgeError("invalid", "No update is offered; check first.")
            self.phase, self.message = "installing", ""
        self._changed()
        try:
            if tag:
                status, manifest = install_specific_version(self.session, tag, CURRENT_VERSION, self.base,
                                                            frozen=self.frozen, executable=sys.executable)
            else:
                manifest = self.manifest
                status = apply_update(self.session, manifest, CURRENT_VERSION, self.base,
                                      frozen=self.frozen, executable=sys.executable)
            version = str((manifest or {}).get("version") or "")
        except Exception as error:
            with self.lock:
                self.phase, self.message = "failed", str(error) or error.__class__.__name__
            self._changed()
            return {"status": "error", "error": self.message, "app": self.state()}
        with self.lock:
            self.phase = {"frozen": "restarting", "source": "restart_needed"}.get(status, "idle")
            if status in ("frozen", "source", "current"):
                self.offer, self.manifest = None, None
        self._changed()
        if status == "frozen" and self.on_restart:
            # The staged helper swaps MudaRemote.exe once this process has exited.
            threading.Timer(1.5, self.on_restart).start()
        return {"status": status, "version": version, "app": self.state()}

    def set(self, params):
        from .versioning import save_startup_update_check_setting, save_update_channel_setting
        if "app_beta" in params:
            save_update_channel_setting("beta" if params.get("app_beta") else "main", self.base)
        if "engine_channel" in params:
            save_update_channel_setting(str(params.get("engine_channel") or "main"), self.base)
        if "app_auto_check" in params:
            save_startup_update_check_setting(bool(params.get("app_auto_check")), self.base)
        return self.state()

    def versions(self, params):
        from .versioning import CURRENT_VERSION, fetch_available_releases, resolve_update_channel
        try:
            channel = params.get("channel") or resolve_update_channel(None, CURRENT_VERSION, self.base)
            releases = fetch_available_releases(self.session, platform="pc", channel=channel)
        except Exception as error:
            return {"status": "error", "error": str(error) or error.__class__.__name__}
        return {"status": "ok", "releases": [
            {"tag": r.get("tag"), "version": r.get("version"), "name": r.get("name"),
             "prerelease": bool(r.get("prerelease"))} for r in releases]}


# ------------------------------------------------------------------ the host

def _write_clipboard(text):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        data = (str(text) + "\0").encode("utf-16-le")
        if not user32.OpenClipboard(None):
            raise OSError("The clipboard is busy.")
        try:
            user32.EmptyClipboard()
            handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
            pointer = kernel32.GlobalLock(handle)
            ctypes.memmove(pointer, data, len(data))
            kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(13, handle):  # CF_UNICODETEXT
                raise OSError("The clipboard could not be written.")
        finally:
            user32.CloseClipboard()
        return
    for command in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        try:
            subprocess.run(command, input=str(text).encode("utf-8"), check=True, timeout=5)
            return
        except (OSError, subprocess.SubprocessError):
            continue
    raise BridgeError("unsupported", "No clipboard is available here.")


def classic_command():
    """The command that opens the classic (tkinter) editor."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--classic"]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, os.path.join(root, "mudae_preset_editor.py")]


class PcHost:
    """UiBridge plus the PC answers to the page's native methods."""

    def __init__(self, store, runtime, base, schema=None, logs_path=None, updates=None,
                 clipboard=_write_clipboard, open_url=webbrowser.open, launch_classic=None):
        from .versioning import CURRENT_VERSION
        self.base = base
        self.runtime = runtime
        self.clipboard = clipboard
        self.open_url = open_url
        self.launch_classic = launch_classic or (lambda: subprocess.Popen(classic_command(), cwd=base))
        self.exit_callback = None   # set by main(): closes the window / ends the wait
        self.pick_file = None       # set by main() when a native window can show a file dialog
        self.save_file = None       # set by main(): a save dialog, (suggested name) -> path or None
        self.dark = True
        self.updates = updates if updates is not None else PcUpdates(base, on_restart=self.request_exit)
        handlers = {
            "app.exit": self._app_exit,
            "app.open_url": self._app_open_url,
            "app.theme": self._app_theme,
            "app.classic": self._app_classic,
            "clipboard.write": self._clipboard_write,
            "presets.import": lambda p: self._import("presets.import", p),
            "secrets.import": lambda p: self._import("secrets.import", p),
            "logs.export": self._logs_export,
            "presets.export": self._presets_export,
        }
        handlers.update(self.updates.handlers())
        self.bridge = UiBridge(store, runtime, schema=schema, platform="pc", app_version=CURRENT_VERSION,
                               engine_version=CURRENT_VERSION, logs_path=logs_path, state_dir=base,
                               handlers=handlers)
        if updates is None:
            self.updates.emit = self.bridge.emit

    # ---- transport
    def call(self, text):
        """Request JSON text -> reply JSON text. Never raises."""
        try:
            request = json.loads(text)
        except ValueError:
            request = None
        if isinstance(request, dict):
            method = str(request.get("method") or "")
            if method.startswith("keepalive."):
                return _error_reply(request.get("id"), "unsupported",
                                    "Keep running is an Android setting; not on this platform (PC).")
        return self.bridge.call(text)

    def poll(self):
        return self.bridge.poll()

    def request_exit(self):
        if self.exit_callback:
            self.exit_callback()

    def _later(self, fn, delay=0.3):
        timer = threading.Timer(delay, fn)
        timer.daemon = True
        timer.start()

    # ---- native methods
    def _app_exit(self, params):
        self._later(self.request_exit)
        return {}

    def _app_open_url(self, params):
        url = str(params.get("url") or "").strip()
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise BridgeError("invalid", "Only http and https links open.")
        return {"opened": bool(self.open_url(url))}

    def _app_theme(self, params):
        self.dark = bool(params.get("dark", True))
        return {}

    def _app_classic(self, params):
        try:
            self.launch_classic()
        except Exception as error:
            raise BridgeError("unavailable", "The classic editor could not start: {}".format(error.__class__.__name__))
        self._later(self.request_exit, 0.5)
        return {"started": True}

    def _clipboard_write(self, params):
        self.clipboard(str(params.get("text") or ""))
        return {"copied": True}

    def _import(self, method, params):
        text = params.get("text")
        if text is None:
            if self.pick_file is None:
                raise BridgeError("unsupported", "No file dialog here; paste the file's text instead.")
            path = self.pick_file()
            if not path:
                return {"cancelled": True}
            if os.path.getsize(path) > MAX_IMPORT_BYTES:
                raise BridgeError("invalid", "The file is too large.")
            with open(path, "r", encoding="utf-8-sig") as handle:
                text = handle.read()
        return self.bridge.handle(IMPORT_METHODS[method], {"text": str(text)})

    def _logs_export(self, params):
        made = self.bridge.handle("logs.export_text", params)
        folder = os.path.join(self.base, log_tools.LOGS_FOLDER_NAME)
        os.makedirs(folder, exist_ok=True)
        stem, ext = os.path.splitext(os.path.basename(made.get("name") or log_tools.export_file_name()))
        path, n = os.path.join(folder, stem + (ext or ".txt")), 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(folder, "{}-{}{}".format(stem, n, ext or ".txt"))
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(made.get("text") or "")
        return {"saved": True, "count": int(made.get("count") or 0), "name": os.path.basename(path)}


    def _presets_export(self, params):
        """Presets as a .txt file (no tokens): the save dialog when the window has one, else beside the exe."""
        made = self.bridge.handle("presets.export_text", {"id": params.get("id")} if params.get("id") else {})
        suggested = os.path.basename(made.get("name") or "MudaRemote-presets.txt")
        if self.save_file is not None:
            path = self.save_file(suggested)
            if not path:
                return {"saved": False, "count": 0}
        else:
            folder = os.path.join(self.base, "exports")
            os.makedirs(folder, exist_ok=True)
            stem, ext = os.path.splitext(suggested)
            path, n = os.path.join(folder, stem + (ext or ".txt")), 1
            while os.path.exists(path):
                n += 1
                path = os.path.join(folder, "{}-{}{}".format(stem, n, ext or ".txt"))
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(made.get("text") or "")
        return {"saved": True, "count": int(made.get("count") or 0), "name": os.path.basename(path)}


# ------------------------------------------------------------------ the server

class _Handler(BaseHTTPRequestHandler):
    server_version = "MudaRemote"
    sys_version = ""
    protocol_version = "HTTP/1.0"  # one request per connection; the event stream ends at close

    def log_message(self, format, *args):  # no request log (nothing to show, nothing to leak)
        return

    @property
    def app(self):
        return self.server.app

    # ---- helpers
    def _send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._common_headers()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _common_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)

    def _json_error(self, status, code, message):
        self._send(status, _error_reply(None, code, message))

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.app.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.strip().lower() in self.app.allowed_origins

    def _key_ok(self):
        given = self.headers.get("X-Muda-Key")
        if not given:
            self._json_error(401, "unauthorized", "The launch key is missing.")
            return False
        if not hmac.compare_digest(given.encode("utf-8", "replace"), self.app.key.encode("utf-8")):
            self._json_error(403, "forbidden", "The launch key is wrong.")
            return False
        return True

    # ---- methods
    def do_GET(self):
        if not self._host_ok():
            self._json_error(403, "forbidden", "Wrong host.")
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/events":
            if self._key_ok():
                self._events()
            return
        if path.startswith("/api/"):
            self._json_error(405 if path == "/api/call" else 404, "not_found", "No such endpoint.")
            return
        self._static(path)

    do_HEAD = do_GET

    def do_POST(self):
        if not self._host_ok():
            self._json_error(403, "forbidden", "Wrong host.")
            return
        if urllib.parse.urlsplit(self.path).path != "/api/call":
            self._json_error(404, "not_found", "No such endpoint.")
            return
        if not self._key_ok():
            return
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self._json_error(411, "invalid", "Content-Length is required.")
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._json_error(413, "too_large", "The request is too large.")
            return
        body = self.rfile.read(length).decode("utf-8", "replace")
        self._send(200, self.app.host.call(body))

    def do_PUT(self):
        self._json_error(405, "invalid", "Method not allowed.")

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def _static(self, raw_path):
        path = urllib.parse.unquote(raw_path)
        parts = path.lstrip("/").split("/")
        bad = ("\\" in path or "\x00" in path or ":" in path or len(parts) < 3 or parts[0] != "ui"
               or parts[1] not in STATIC_FOLDERS or any(p in ("", ".", "..") for p in parts)
               or parts[-1] in DEV_ONLY_FILES)
        content_type = CONTENT_TYPES.get(os.path.splitext(parts[-1])[1].lower()) if not bad else None
        full = None
        if content_type:
            folder = os.path.realpath(os.path.join(self.app.root, "ui", parts[1]))
            full = os.path.realpath(os.path.join(folder, *parts[2:]))
            try:
                inside = os.path.commonpath([folder, full]) == folder
            except ValueError:  # another drive (Windows)
                inside = False
            if not inside or not os.path.isfile(full):
                full = None
        if full is None:
            self._json_error(404, "not_found", "Not found.")
            return
        with open(full, "rb") as handle:
            data = handle.read()
        self._send(200, data, content_type)

    def _events(self):
        client = self.app.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self._common_headers()
            self.end_headers()
            self.wfile.flush()
            idle = 0.0
            while not self.app.stopping.is_set() and not client["closed"]:
                try:
                    batch = client["queue"].get(timeout=POLL_SECONDS)
                except queue.Empty:
                    idle += POLL_SECONDS
                    if idle >= IDLE_PING_SECONDS:
                        idle = 0.0
                        self.wfile.write(b"\n")  # finds a page that went away
                        self.wfile.flush()
                    continue
                idle = 0.0
                text = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in batch)
                self.wfile.write(text.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.app.unsubscribe(client)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class PcServer:
    """The loopback server: static page files, /api/call and the /api/events stream."""

    def __init__(self, host, port=0, root=None):
        self.host = host
        self.root = root or resource_root()
        self.key = secrets.token_urlsafe(32)
        self.stopping = threading.Event()
        self.clients = []
        self.clients_lock = threading.Lock()
        self.httpd = _Server(("127.0.0.1", int(port or 0)), _Handler)
        self.httpd.app = self
        self.port = self.httpd.server_address[1]
        self.allowed_hosts = {"127.0.0.1:{}".format(self.port), "localhost:{}".format(self.port)}
        self.allowed_origins = {"http://" + h for h in self.allowed_hosts}
        self._threads = []

    @property
    def url(self):
        return "http://127.0.0.1:{}/ui/pc/index.html#k={}".format(self.port, self.key)

    def start(self):
        for target, name in ((self.httpd.serve_forever, "muda-http"), (self._poll_loop, "muda-poll")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def subscribe(self):
        client = {"queue": queue.Queue(maxsize=200), "closed": False}
        with self.clients_lock:
            self.clients.append(client)
            while len(self.clients) > MAX_EVENT_CLIENTS:
                self.clients.pop(0)["closed"] = True  # the oldest stream ends
        # A new page needs the current status at once, even if it did not change.
        self.host.bridge.last_status = None
        return client

    def unsubscribe(self, client):
        client["closed"] = True
        with self.clients_lock:
            if client in self.clients:
                self.clients.remove(client)

    def _poll_loop(self):
        while not self.stopping.wait(POLL_SECONDS):
            with self.clients_lock:
                clients = list(self.clients)
            if not clients:
                continue  # nothing is drained while no page listens
            try:
                batch = self.host.poll()
            except Exception:
                batch = []
            if not batch:
                continue
            for client in clients:
                try:
                    client["queue"].put_nowait(batch)
                except queue.Full:
                    client["closed"] = True  # a page that stopped reading reconnects and catches up

    def close(self):
        self.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        for thread in self._threads:
            thread.join(5)


# ------------------------------------------------------------------ entry

def _hide_console():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        try:
            import ctypes
            console = ctypes.windll.kernel32.GetConsoleWindow()
            if console:
                ctypes.windll.user32.ShowWindow(console, 0)  # SW_HIDE
        except Exception:
            pass


def _prepare_updates(base):
    try:
        from .updater import cleanup_update_artifacts, recover_interrupted_update
        recover_interrupted_update(base)
        cleanup_update_artifacts(base, sys.executable if getattr(sys, "frozen", False) else None)
    except Exception:
        pass


def build_host(base=None):
    """The real PC host: presets.json + the desktop secret store + RuntimeManager."""
    from .secrets import SecretStore
    base = base or base_path()
    logs_path = os.path.join(base, log_tools.LOGS_FOLDER_NAME, INTERFACE_LOG_NAME)
    try:
        if os.path.getsize(logs_path) > LOG_ROTATE_BYTES:
            os.replace(logs_path, logs_path + ".1")
    except OSError:
        pass
    store = PresetsStore(os.path.join(base, "presets.json"), SecretStore(base))
    updates = PcUpdates(base)
    host = PcHost(store, PcRuntime(logs_path), base, schema=load_schema(), logs_path=logs_path, updates=updates)
    updates.on_restart = host.request_exit
    updates.emit = host.bridge.emit
    return host


def _run_window(server, host, done):
    """Blocks in a native window; returns False when pywebview is missing or cannot start."""
    try:
        import webview
    except Exception:
        return False
    try:
        window = webview.create_window("MudaRemote", server.url, width=1280, height=820, min_size=(960, 600))
        dialog = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or getattr(webview, "OPEN_DIALOG", 10)

        def pick_file():
            chosen = window.create_file_dialog(dialog, allow_multiple=False,
                                               file_types=("Presets (*.json;*.txt)", "All files (*.*)"))
            return chosen[0] if chosen else None

        save_kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or getattr(webview, "SAVE_DIALOG", 30)

        def save_file(suggested):
            chosen = window.create_file_dialog(save_kind, save_filename=suggested,
                                               file_types=("Text (*.txt)", "All files (*.*)"))
            if isinstance(chosen, (list, tuple)):
                chosen = chosen[0] if chosen else None
            return chosen or None

        host.pick_file = pick_file
        host.save_file = save_file
        host.exit_callback = window.destroy
        window.events.closed += lambda *a: done.set()
        _hide_console()
        webview.start()
        done.set()
        return True
    except Exception as error:
        host.pick_file = None
        host.save_file = None
        print("[MudaRemote] The window could not open ({}); using the browser.".format(error.__class__.__name__))
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(prog="MudaRemote", description="MudaRemote - the web interface")
    parser.add_argument("--classic", action="store_true", help="open the classic editor instead")
    parser.add_argument("--port", type=int, default=0, help="loopback port (default: any free port)")
    parser.add_argument("--no-window", action="store_true", help="serve only; print the page address")
    args = parser.parse_args(argv)
    if args.classic:
        import mudae_preset_editor
        sys.argv = [sys.argv[0]]
        return mudae_preset_editor.main()

    base = base_path()
    _prepare_updates(base)
    host = build_host(base)
    server = PcServer(host, port=args.port).start()
    done = threading.Event()
    host.exit_callback = done.set
    try:
        if args.no_window:
            print("[MudaRemote] Serving on 127.0.0.1:{} (Ctrl+C to stop).".format(server.port), flush=True)
        elif not _run_window(server, host, done):
            host.exit_callback = done.set
            webbrowser.open(server.url)
            print("[MudaRemote] Opened the interface in your browser. Keep this window open; Ctrl+C stops.", flush=True)
        while not done.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        host.runtime.shutdown()
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
