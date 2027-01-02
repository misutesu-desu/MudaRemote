"""Local dashboard. Tk owns preset storage, processes, and native dialogs."""

import base64
import hashlib
import json
import copy
import multiprocessing
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from .account_state import AccountStateStore, default_state_path
from .config import validate_preset
from . import player_stats
from .fast_setup import rearm, setup_round
from .shop_upgrade import STATE_SECTION as SHOP_STATE, shop_facts

BUNDLE = Path(__file__).with_name("player.json")
PRIVATE = {"token", "tokens", "additional_tokens", "webhook_url"}
OPTIONAL = {"claim_emojis", "kakera_emojis", "chaos_emojis", "sphere_perk_emojis",
            "mk_kakera_emojis", "op5_kakera_emojis"}
PRO_PAGE = "https://mudaremote.misutesu.com/pro.html"
UNSAFE_IN_NAME = '<>:"/\\|?*%&^\r\n'


def token_key(token):
    """Names a saved token in requests, so the page can point at one without holding it."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def crystal_icons(*folders):
    """Pictures of the kakera and spheres by lower-case name; a later folder wins."""
    icons = {}
    for folder in folders:
        for path in sorted(Path(folder).glob("*.png")):
            name = path.stem.lower()
            if not name.startswith(("kakera", "sp")):
                continue
            try:
                data = path.read_bytes() if path.stat().st_size <= 200000 else b""
            except OSError:
                continue
            if data.startswith(b"\x89PNG"):
                icons[name] = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return icons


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
        folders = [Path(__file__).resolve().parents[1]] + ([Path(directory)] if directory else [])
        self.icons = crystal_icons(*[folder / "mudae_emoji_assets" for folder in folders])
        self.directory = directory
        self.db = player_stats.connect(str(Path(directory) / "player.sqlite3") if directory else ":memory:")

    def _tokens(self, name):
        source = self.editor.presets[name]
        return self.editor.secret_store.get_tokens(name, source.get("tokens") or source.get("token", ""))

    def _accounts(self, name):
        """The saved accounts in order, without their tokens."""
        names = dict(self.db.execute("SELECT id,name FROM names"))
        return [dict(key=token_key(token), name=names.get(player_stats.account_id(token), ""))
                for token in self._tokens(name)]

    def _shops(self, name):
        """What the bots know of ``$shop`` on each account of the preset, in the order of its tokens."""
        if not self.directory:
            return []
        # Read anew each time: the running bots write this file.
        store = AccountStateStore(default_state_path(self.directory))
        names = dict(self.db.execute("SELECT id,name FROM names"))
        ids = [player_stats.account_id(token) for token in self._tokens(name)]
        return [dict(shop_facts(store.get(user, SHOP_STATE)), name=names.get(user, "")) for user in ids if user]

    def _set_token(self, name, key, value):
        """Replace or remove the token ``key`` points at; without a key, add the given ones."""
        tokens = self._tokens(name)
        new = [part.strip() for part in value.replace(",", "\n").splitlines() if part.strip()]
        if key:
            index = next((i for i, token in enumerate(tokens) if token_key(token) == key), None)
            if index is None:
                raise ValueError("The saved tokens changed. Open the preset again.")
            if len(new) > 1:
                raise ValueError("Paste one token here. Add the others below.")
            if not new and not index and len(tokens) > 1:
                raise ValueError("Remove the additional accounts before the main one.")
            others = tokens[:index] + tokens[index + 1:]
            updated = tokens[:index] + new + tokens[index + 1:]
        else:
            if not new:
                raise ValueError("Paste a token first.")
            others, updated = tokens, tokens + new
        if set(new) & set(others) or len(set(new)) < len(new):
            raise ValueError("This preset already has that token.")
        self._store_tokens(name, tokens, updated)

    def _store_tokens(self, name, previous, tokens):
        editor = self.editor
        old = editor.presets[name]
        editor.secret_store.set_tokens(name, tokens)
        editor.presets[name] = {k: v for k, v in old.items() if k not in ("tokens", "additional_tokens")}
        editor.presets[name]["token"] = ""
        if not editor.save_presets():
            editor.presets[name] = old
            editor.secret_store.set_tokens(name, previous)
            raise ValueError("Could not update account.")

    def _edited(self, *names):
        """Remember when settings were changed in this window."""
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO edited VALUES(?,?)", [(name, time.time()) for name in names])

    def _copy(self, name, target):
        presets = self.editor.presets
        tokens = self._tokens(name)
        if tokens:
            self.editor.secret_store.set_tokens(target, tokens)
        presets[target] = copy.deepcopy(presets[name])
        presets[target].pop("tokens", None)
        presets[target].pop("additional_tokens", None)
        presets[target]["token"] = ""

    def _forget(self, name):
        """Remove what a deleted preset leaves behind."""
        self.editor._manage_autostart(name, False)
        self.editor.secret_store.delete_token(name)
        with self.db:
            for table in ("events", "rolls", "pictures", "placed", "archived", "edited"):
                self.db.execute("DELETE FROM " + table + " WHERE profile=?", (name,))

    def _copy_name(self, name):
        """A free name such as "Main copy" or "Main copy 2"."""
        base = "".join("-" if c in UNSAFE_IN_NAME else c for c in name)
        number, suffix = 1, " copy"
        while base[:80 - len(suffix)] + suffix in self.editor.presets:
            number += 1
            suffix = " copy {}".format(number)
        return base[:80 - len(suffix)] + suffix

    def _selected(self, command, names):
        """Run one command on every selected preset, in the order of the list."""
        editor = self.editor
        if not names or any(name not in editor.presets for name in names):
            raise ValueError("The list changed. Select the presets again.")
        names = [name for name in editor.presets if name in names]
        if command == "export":
            editor.share_presets(names)
        elif command == "start":
            started, problems = editor.start_presets(names)
            self._log(started, "Started")
            if problems:
                raise ValueError("Not started:\n" + "\n".join("{}: {}".format(*item) for item in problems.items()))
        elif command == "stop":
            names = [name for name in names if editor.is_running(name)]
            editor._stop_processes(*names)
            self._log(names, "Stop requested")
        elif command in ("duplicate", "delete"):
            old, current, copies = dict(editor.presets), editor.current_preset, []
            try:
                if command == "duplicate":
                    for name in names:
                        copies.append(self._copy_name(name))
                        self._copy(name, copies[-1])
                else:
                    running = [name for name in names if editor.is_running(name)]
                    if running:
                        raise ValueError("Stop these presets before deleting them: " + ", ".join(running))
                    for name in names:
                        del editor.presets[name]
                if not editor.save_presets():
                    raise ValueError("Could not save presets.")
            except Exception:
                editor.presets = old
                for name in copies:
                    editor.secret_store.delete_token(name)
                raise
            for name, target in zip(names, copies):
                self._place_beside(name, target)
            self._edited(*copies)
            if command == "delete":
                for name in names:
                    self._forget(name)
            editor.refresh_preset_list()
            name = current if current in editor.presets else next(iter(editor.presets), None)
            if name:
                editor.select_preset(name)
            else:
                editor.current_preset = None
            self._log(copies or names, "Duplicated" if copies else "Deleted")
        else:
            raise ValueError("Unknown action")
        return self._state()

    def _log(self, names, event):
        now = datetime.now().strftime("%H:%M:%S")
        self.history = ([dict(name=name, title=event, time=now) for name in names] + self.history)[:100]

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
            if any(c in target for c in UNSAFE_IN_NAME):
                raise ValueError("Use a preset name without file or command separators.")
            if action == "create":
                presets[target] = editor.new_profile()
            else:
                self._copy(name, target)
            name = target
        elif action == "delete":
            if editor.is_running(name):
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
            self._edited(name)
        elif action == "applyAll":
            self._edited(*(key for key in presets if key != name))
        if action == "delete":
            self._forget(name)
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
        """The settings the page may show. IDs go as text: JavaScript rounds numbers that long."""
        return {key: str(value) if type(value) is int and isinstance(self.fields[key]["default"], str) else value
                for key, value in self.editor.presets[name].items()
                if key in self.fields and key not in PRIVATE}

    def _offers_pro(self):
        """The Overview mentions Pro until the user hides it. Pro is only made for Windows."""
        return (sys.platform == "win32" and not self.editor.extensions and
                not self.db.execute("SELECT 1 FROM view WHERE name='pro_hidden'").fetchone())

    def _state(self):
        editor = self.editor
        profiles = []
        found = editor.running_bots()
        placed = dict(self.db.execute("SELECT profile,folder FROM placed"))
        archived = {row[0] for row in self.db.execute("SELECT profile FROM archived")}
        used = player_stats.last_used(self.directory) if self.directory else {}
        edited = dict(self.db.execute("SELECT profile,seen FROM edited"))
        for name in editor.presets:
            process = editor.bot_processes.get(name)
            bots = found.get(name, [])
            running = bool(bots) or (process is not None and process.poll() is None)
            stats = player_stats.summary(self.db, name, bots[0].pid if bots else process.pid if running else None)
            # One process can run several presets; stopping one of them stops them all.
            together = sorted({other for bot in bots for other in bot.presets} - {name})
            profiles.append(dict(name=name, running=running, together=together, folder=placed.get(name, ""),
                                 archived=name in archived, used=used.get(player_stats.log_stem(name)),
                                 edited=edited.get(name), stats=stats, values=self._values(name),
                                 webhook=bool(editor.presets[name].get("webhook_url"))))
        panels = {x.title: x.dashboard_panel() for x in editor.extensions if hasattr(x, "dashboard_panel")}
        chosen = self.db.execute("SELECT value FROM view WHERE name='sort'").fetchone()
        return dict(profiles=profiles, folders=self._folders(), sort=chosen[0] if chosen else "",
                    history=self.history, views=[x.title for x in editor.extensions],
                    panels=panels, pro=self._offers_pro(), updates={} if editor.extensions else {
                        key: bool(getattr(editor, attr).get()) for key, attr in
                        (("startup", "startup_update_check_var"), ("beta", "beta_channel_var"))
                        if hasattr(editor, attr)})

    def _restart(self, names):
        restarted, problems = self.editor.restart_presets([name for name in self.editor.presets if name in names])
        now = datetime.now().strftime("%H:%M:%S")
        self.history = ([dict(name=name, title="Restart requested", time=now) for name in restarted] + self.history)[:100]
        if problems:
            raise ValueError("Not restarted:\n" + "\n".join("{}: {}".format(*item) for item in problems.items()))
        if not restarted:
            raise ValueError("It is no longer running. Use Start instead.")
        return self._state()

    def request(self, action, payload):
        editor = self.editor
        if action == "init":
            return dict(self._state(), fields=self.fields, private=list(PRIVATE), optional=list(OPTIONAL),
                        icons=self.icons)
        if action == "state":
            return self._state()
        if action == "refresh":
            for extension in editor.extensions:
                if extension.title == payload.get("title") and hasattr(extension, "dashboard_panel"):
                    extension.refresh()
            return self._state()
        if action == "sort":
            # Only how the list is shown; presets keep their own order and start in it.
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO view VALUES('sort',?)", (str(payload.get("by") or ""),))
            return self._state()
        if action == "pro":
            if payload.get("command") == "open":
                webbrowser.open(PRO_PAGE)
            elif payload.get("command") == "hide":
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO view VALUES('pro_hidden','1')")
            else:
                raise ValueError("Unknown action")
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
        if action == "selected":
            return self._selected(payload.get("command"), payload.get("names"))
        if action == "restart":
            return self._restart(payload.get("names") or [])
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
        if action == "accounts":
            return {"accounts": self._accounts(name)}
        if action == "shops":
            return {"shops": self._shops(name)}
        if action == "reveal":
            for token in self._tokens(name):
                if token_key(token) == payload["key"]:
                    return {"token": token}
            raise ValueError("The saved tokens changed. Open the preset again.")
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
            elif field == "token":
                self._set_token(name, payload.get("key"), value)
            else:
                raise ValueError("Unknown field.")
            self._edited(name)
            editor.select_preset(name)
            return self._state()
        if action in ("rearm", "perk", "shop"):
            source = editor.presets[name]
            updated = dict(source)
            if action == "rearm":
                rearm(updated)
            else:
                key = "perk10_now_round" if action == "perk" else "shop_now_round"
                updated[key] = setup_round(source.get(key, 0)) + 1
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
            self._edited(name)
            if "autostart" in patch:
                editor._manage_autostart(name, updated["autostart"])
            if editor.current_preset == name:
                editor.select_preset(name)
            event = "Saved {} settings".format(len(patch))
        elif action in ("start", "stop"):
            editor.select_preset(name)
            if action == "start":
                if editor.is_running(name):
                    raise ValueError(name + " is already running.")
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
        self._log([name], event)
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
