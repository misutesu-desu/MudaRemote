"""Local dashboard. Tk owns preset storage, processes, and native dialogs."""

import json
import copy
import multiprocessing
import threading
from datetime import datetime
from pathlib import Path

from .config import validate_preset
from . import player_stats
from .fast_setup import rearm, setup_round

BUNDLE = Path(__file__).with_name("player.json")
PRIVATE = {"token", "tokens", "additional_tokens", "webhook_url"}
OPTIONAL = {"claim_emojis", "kakera_emojis", "chaos_emojis", "sphere_perk_emojis",
            "mk_kakera_emojis", "op5_kakera_emojis"}


def _window(pipe):
    import webview
    lock = threading.Lock()

    class Bridge:
        def request(self, action, payload):
            with lock:
                pipe.send((action, payload))
                return pipe.recv()

    html = json.loads(BUNDLE.read_text(encoding="utf-8"))["html"]
    window = webview.create_window("MudaRemote", html=html, js_api=Bridge(), width=1220,
                                   height=810, min_size=(820, 600), background_color="#0d0f16")
    window.events.loaded += lambda: pipe.send(("ready", {}))
    webview.start()


class Dashboard:
    def __init__(self, editor, directory=None):
        self.editor = editor
        self.fields = json.loads(BUNDLE.read_text(encoding="utf-8"))["fields"]
        self.history = []
        self.db = player_stats.connect(str(Path(directory) / "player.sqlite3") if directory else ":memory:")

    def _tokens(self, name):
        source = self.editor.presets[name]
        return self.editor.secret_store.get_tokens(name, source.get("tokens") or source.get("token", ""))

    def _folders(self):
        rows = self.db.execute("SELECT name,closed FROM folders").fetchall()
        return [dict(name=name, closed=bool(closed)) for name, closed in sorted(rows, key=lambda row: row[0].casefold())]

    def _folder(self, command, name, payload):
        """Folders only sort the list; presets never notice them."""
        existing = [folder["name"] for folder in self._folders()]
        if command != "create" and name not in existing:
            raise ValueError("This folder no longer exists.")
        target = str(payload.get("target") or "").strip()
        if command in ("create", "rename"):
            if not target or len(target) > 80 or any(
                    other.casefold() == target.casefold() for other in existing if command == "create" or other != name):
                raise ValueError("Use a unique folder name of 1–80 characters.")
        with self.db:
            if command == "create":
                self.db.execute("INSERT INTO folders VALUES(?,0)", (target,))
            elif command == "rename":
                self.db.execute("UPDATE folders SET name=? WHERE name=?", (target, name))
                self.db.execute("UPDATE placed SET folder=? WHERE folder=?", (target, name))
            elif command == "delete":
                self.db.execute("DELETE FROM folders WHERE name=?", (name,))
                self.db.execute("DELETE FROM placed WHERE folder=?", (name,))
            elif command == "fold":
                self.db.execute("UPDATE folders SET closed=? WHERE name=?", (bool(payload.get("closed")), name))
            else:
                raise ValueError("Unknown action")
        return self._state()

    def _move(self, name, folder):
        if folder and folder not in [other["name"] for other in self._folders()]:
            raise ValueError("This folder no longer exists.")
        with self.db:
            self.db.execute("DELETE FROM placed WHERE profile=?", (name,))
            if folder:
                self.db.execute("INSERT INTO placed VALUES(?,?)", (name, folder))
        return self._state()

    def _archive(self, name, archived):
        """Leave a preset out of the main list. It keeps its settings and keeps running."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO archived VALUES(?)" if archived
                            else "DELETE FROM archived WHERE profile=?", (name,))
        return self._state()

    def _place_beside(self, source, name):
        """Show a copy in the folder and list of its original; a new preset starts on the main list."""
        with self.db:
            for table in ("placed", "archived"):
                self.db.execute("DELETE FROM " + table + " WHERE profile=?", (name,))
            self.db.execute("INSERT INTO archived SELECT ? FROM archived WHERE profile=?", (name, source))
            self.db.execute("INSERT INTO placed SELECT ?,folder FROM placed WHERE profile=?", (name, source))

    def _manage(self, action, name, payload):
        editor = self.editor
        presets = editor.presets
        old = copy.deepcopy(presets)
        source = name if action == "duplicate" else None
        if action in ("create", "duplicate"):
            target = payload.get("target", "").strip()
            if not target or target in presets or len(target) > 80:
                raise ValueError("Use a unique preset name of 1–80 characters.")
            if any(c in target for c in '<>:"/\\|?*%&^\r\n'):
                raise ValueError("Use a preset name without file or command separators.")
            if action == "create":
                presets[target] = editor.new_profile()
            else:
                tokens = self._tokens(name)
                if tokens:
                    editor.secret_store.set_tokens(target, tokens)
                presets[target] = copy.deepcopy(presets[name])
                presets[target].pop("tokens", None)
                presets[target].pop("additional_tokens", None)
                presets[target]["token"] = ""
            name = target
        elif action == "delete":
            process = editor.bot_processes.get(name)
            if process and process.poll() is None:
                raise ValueError("Stop this preset before deleting it.")
            del presets[name]
        elif action == "applyAll":
            keep = set(PRIVATE)
            if not payload.get("includeIdentity"):
                keep.update({"channel_id", "command_channel_id", "forcedivorce_channel_id",
                             "prefix", "mudae_prefix", "main_account_id", "autostart"})
            for key, preset in presets.items():
                if key != name:
                    for field in OPTIONAL - presets[name].keys():
                        preset.pop(field, None)
                    preset.update(copy.deepcopy({k: v for k, v in self._values(name).items() if k not in keep}))
                    if validate_preset(preset, resolved_token=[], require_runtime=False):
                        editor.presets = old
                        raise ValueError("Cannot apply to " + key + ". No changes saved.")
        if not editor.save_presets():
            editor.presets = old
            if action == "duplicate":
                editor.secret_store.delete_token(name)
            raise ValueError("Could not save presets.")
        if action in ("create", "duplicate"):
            self._place_beside(source, name)
        if action == "delete":
            editor._manage_autostart(name, False)
            editor.secret_store.delete_token(name)
            with self.db:
                for table in ("events", "rolls", "pictures", "placed", "archived"):
                    self.db.execute("DELETE FROM " + table + " WHERE profile=?", (name,))
            name = next(iter(presets), None)
        elif action == "applyAll" and payload.get("includeIdentity"):
            for key, preset in presets.items():
                if key != name:
                    editor._manage_autostart(key, preset.get("autostart", False))
        editor.refresh_preset_list()
        if name:
            editor.select_preset(name)
        else:
            editor.current_preset = None
        return self._state()

    def _values(self, name):
        return {key: value for key, value in self.editor.presets[name].items()
                if key in self.fields and key not in PRIVATE}

    def _state(self):
        editor = self.editor
        profiles = []
        placed = dict(self.db.execute("SELECT profile,folder FROM placed"))
        archived = {row[0] for row in self.db.execute("SELECT profile FROM archived")}
        for name in editor.presets:
            process = editor.bot_processes.get(name)
            running = process is not None and process.poll() is None
            stats = player_stats.summary(self.db, name, process.pid if running else None)
            profiles.append(dict(name=name, running=running, folder=placed.get(name, ""), archived=name in archived,
                                 stats=stats, values=self._values(name),
                                 webhook=bool(editor.presets[name].get("webhook_url"))))
        panels = {x.title: x.dashboard_panel() for x in editor.extensions if hasattr(x, "dashboard_panel")}
        return dict(profiles=profiles, folders=self._folders(), history=self.history, views=[x.title for x in editor.extensions],
                    panels=panels, updates={} if editor.extensions else {
                        key: bool(getattr(editor, attr).get()) for key, attr in
                        (("startup", "startup_update_check_var"), ("beta", "beta_channel_var"))
                        if hasattr(editor, attr)})

    def request(self, action, payload):
        editor = self.editor
        if action == "init":
            return dict(self._state(), fields=self.fields, private=list(PRIVATE), optional=list(OPTIONAL))
        if action == "state":
            return self._state()
        if action == "refresh":
            for extension in editor.extensions:
                if extension.title == payload.get("title") and hasattr(extension, "dashboard_panel"):
                    extension.refresh()
            return self._state()
        name = payload.get("name")
        if action == "extension":
            for extension in editor.extensions:
                if extension.title == payload.get("title") and hasattr(extension, "dashboard_action"):
                    extension.dashboard_action(payload["command"], payload)
                    return self._state()
            raise ValueError("Unavailable service.")
        if action == "updates":
            if editor.extensions:
                raise ValueError("Use Versions for this installation.")
            editor.dashboard_updates(payload)
            return self._state()
        if editor.is_dirty:
            raise ValueError("Another operation is still in progress.")
        if action == "create":
            return self._manage(action, name, payload)
        if action == "folder":
            return self._folder(payload.get("command"), name, payload)
        if name not in editor.presets:
            raise ValueError("Select a saved preset.")
        if action == "move":
            return self._move(name, payload.get("folder"))
        if action == "archive":
            return self._archive(name, bool(payload.get("archived")))
        if action in ("duplicate", "delete", "applyAll"):
            return self._manage(action, name, payload)
        if action == "export":
            editor.select_preset(name)
            editor.share_preset()
            return self._state()
        if action == "pictures":
            keys = {str(k).strip().casefold(): str(k).strip().lower() for k in payload["keys"][:60]}
            return {"pictures": {keys[k]: src for k, src in self.db.execute(
                "SELECT character,src FROM pictures WHERE profile=? AND character IN (" +
                ",".join("?" for _ in keys) + ")", [name] + list(keys))}}
        if action == "picture":
            with self.db:
                player_stats.picture(self.db, name, payload["character"], payload["src"], True)
            return self._state()
        if action == "credentials":
            old = editor.presets[name]
            field = payload["field"]
            value = payload["value"].strip()
            if field == "webhook_url":
                updated = dict(old, webhook_url=value)
                if validate_preset(updated, resolved_token=[], require_runtime=False):
                    raise ValueError("Check your webhook URL and preset settings.")
                editor.presets[name] = updated
                if not editor.save_presets():
                    editor.presets[name] = old
                    raise ValueError("Could not save the webhook.")
            elif field in ("token", "tokens", "additional_tokens"):
                previous = self._tokens(name)
                if field == "token":
                    if not value and len(previous) > 1:
                        raise ValueError("Clear additional accounts before removing the primary account.")
                    tokens = [value] + previous[1:] if value else []
                else:
                    if value and not previous:
                        raise ValueError("Set the primary account first.")
                    tokens = previous[:1] + [s.strip() for s in value.replace(",", "\n").splitlines() if s.strip()]
                editor.secret_store.set_tokens(name, tokens)
                editor.presets[name] = {k: v for k, v in old.items() if k not in ("tokens", "additional_tokens")}
                editor.presets[name]["token"] = ""
                if not editor.save_presets():
                    editor.presets[name] = old
                    editor.secret_store.set_tokens(name, previous)
                    raise ValueError("Could not update account.")
            else:
                raise ValueError("Unknown field.")
            editor.select_preset(name)
            return self._state()
        if action in ("rearm", "perk"):
            source = editor.presets[name]
            updated = dict(source)
            if action == "rearm":
                rearm(updated)
            else:
                updated["perk10_now_round"] = setup_round(source.get("perk10_now_round", 0)) + 1
            payload = dict(changes={k: v for k, v in updated.items() if source.get(k) != v},
                           before=self._values(name))
            action = "save"
        if action == "save":
            patch = payload["changes"]
            if not isinstance(patch, dict) or any(k not in self.fields or k in PRIVATE for k in patch):
                raise ValueError("Use the account controls for protected fields.")
            current = self._values(name)
            if any(current.get(k) != payload["before"].get(k) for k in patch):
                raise ValueError("This preset changed. Discard your draft and reload.")
            original = editor.presets[name]
            for key, value in patch.items():
                field = self.fields[key]
                expected = field["default"]
                if key in OPTIONAL and value is None:
                    continue
                if key == "server_reset_minute":
                    valid = value is None or (type(value) is int and 0 <= value <= 59)
                elif isinstance(expected, bool):
                    valid = isinstance(value, bool)
                elif isinstance(expected, (float, int)):
                    valid = type(value) in (int, float)
                else:
                    valid = isinstance(value, type(expected))
                if not valid or ("choices" in field and value not in field["choices"]):
                    raise ValueError("Invalid value for " + field["label"])
            updated = dict(original, **patch)
            for key in OPTIONAL.intersection(patch):
                if patch[key] is None:
                    updated.pop(key, None)
            errors = validate_preset(updated, resolved_token=[], require_runtime=False)
            if errors:
                raise ValueError("\n".join(errors))
            editor.presets[name] = updated
            if not editor.save_presets():
                editor.presets[name] = original
                raise ValueError("Saving failed.")
            if "autostart" in patch:
                editor._manage_autostart(name, updated["autostart"])
            if editor.current_preset == name:
                editor.select_preset(name)
            event = "Saved {} settings".format(len(patch))
        elif action in ("start", "stop"):
            editor.select_preset(name)
            if action == "start":
                editor.run_bot(saved=True)
                process = editor.bot_processes.get(name)
                if process is None or process.poll() is not None:
                    raise ValueError("Start failed. Check your connection settings.")
                event = "Started"
            else:
                editor.stop_bot()
                event = "Stop requested"
        else:
            raise ValueError("Unknown action")
        self.history = [dict(name=name, title=event, time=datetime.now().strftime("%H:%M:%S"))] + self.history[:99]
        return self._state()


def launch(editor, directory=None, fallback=None):
    """Keep both GUI event loops on their own main threads.

    ``fallback`` runs when the window closes before it could show anything, for
    example on a computer without the WebView2 runtime.
    """
    if not BUNDLE.exists():
        return False
    from importlib.util import find_spec
    if not find_spec("webview"):
        return False
    dashboard = Dashboard(editor, directory)
    root = editor.root
    context = multiprocessing.get_context("spawn")
    pipe, client = context.Pipe()
    process = context.Process(target=_window, args=(client,), daemon=True)
    process.start()
    client.close()
    ready = False

    def poll():
        nonlocal ready
        try:
            if not process.is_alive():
                raise EOFError
            if pipe.poll():
                action, payload = pipe.recv()
                if action == "ready":
                    ready = True
                else:
                    try:
                        result = dashboard.request(action, payload)
                        pipe.send({"data": result})
                    except ValueError as error:
                        pipe.send({"error": str(error)})
                    except Exception:
                        pipe.send({"error": "Action unavailable. Check your settings and try again."})
            root.after(40, poll)
        except (EOFError, OSError):
            pipe.close()
            root.protocol("WM_DELETE_WINDOW", editor.on_close)
            dashboard.db.close()
            if not ready and fallback:
                print("[MudaRemote] The new interface could not start; opening the old window.")
                root.attributes("-topmost", False)
                fallback()
                return
            if not ready or process.exitcode:
                from tkinter import messagebox
                messagebox.showerror("MudaRemote", "Dashboard closed unexpectedly.", parent=root)
            editor.on_close()

    root.protocol("WM_DELETE_WINDOW", root.withdraw)
    # Questions and file pickers belong to this hidden window. They inherit its
    # place in the stack, so they would open behind the dashboard otherwise.
    root.attributes("-topmost", True)
    root.after(40, poll)
    def cleanup():
        dashboard.db.close()
        pipe.close()
        process.join(timeout=0.5)
        if process.is_alive():
            process.terminate()
            process.join(timeout=1)

    return cleanup
