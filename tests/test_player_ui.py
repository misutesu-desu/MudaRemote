import base64
import json
import os
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from android.generate_schema import main as generate_schema
from mudae_core.account_state import AccountStateStore, default_state_path
from mudae_core.player_ui import BUNDLE, PRO_PAGE, Dashboard, PRIVATE, crystal_icons, token_key
from mudae_core import player_stats, player_ui
from mudae_core.running_bots import RunningBot
from mudae_preset_editor import build_recommended_preset


class PlayerDashboardTests(unittest.TestCase):
    def setUp(self):
        self.original = dict(build_recommended_preset(), channel_id="123456789012345678",
                             wishlist=["A"], token="private-value", tokens=["private-value"],
                             custom_setting={"nested": [1, 2]})
        self.editor = Mock(presets={"Main": self.original}, extensions=[], bot_processes={},
                           current_preset="Main", is_dirty=False)
        self.editor.save_presets.return_value = True
        self.editor.running_bots.return_value = {}
        self.editor.is_running.return_value = False
        self.dashboard = Dashboard(self.editor)
        self.addCleanup(self.dashboard.db.close)

    def set_token(self, value, key=None):
        return self.dashboard.request("credentials", dict(name="Main", field="token", key=key, value=value))

    def test_the_now_buttons_count_up_their_own_request(self):
        for action, key in (("perk", "perk10_now_round"), ("shop", "shop_now_round")):
            with self.subTest(action=action):
                before = {k: self.editor.presets["Main"].get(k, 0) for k in ("perk10_now_round", "shop_now_round")}
                self.dashboard.request(action, {"name": "Main"})
                after = {k: self.editor.presets["Main"].get(k, 0) for k in before}
                self.assertEqual(after, dict(before, **{key: before[key] + 1}))

    def test_the_shop_facts_of_each_account_reach_the_page(self):
        def token(user):
            return base64.b64encode(user.encode()).decode().rstrip("=") + ".a.b"
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            os.environ.pop("MUDAREMOTE_RUNTIME_HOME", None)
            bot = AccountStateStore(default_state_path(directory))
            bot.put("123456789012345678", "shop", {"levels": {"5": 6, "1": 10}, "unread": [1], "stock": 50000})
            self.editor.secret_store.get_tokens.return_value = [
                token("123456789012345678"), token("223456789012345678"), "odd-token"]
            dashboard = Dashboard(self.editor, directory)
            self.addCleanup(dashboard.db.close)
            player_stats.write(dashboard.db, "Main", "Main", "name", 123456789012345678, "alice", time.time())
            known, unread = dashboard.request("shops", {"name": "Main"})["shops"]
            self.assertEqual((known["name"], known["stock"], known["order"][0]), ("alice", 50000, 5))
            self.assertEqual(known["perks"]["5"], {"level": 6, "next": 28000, "left": 136000, "unread": False})
            self.assertEqual(known["perks"]["1"], {"level": 10, "next": 0, "left": 0, "unread": True})
            self.assertEqual((unread["name"], unread["stock"], unread["perks"]), ("", None, {}))
            bot.put("123456789012345678", "shop", {"levels": {"5": 7}, "stock": 22000})
            again = dashboard.request("shops", {"name": "Main"})["shops"][0]
            self.assertEqual((again["stock"], again["perks"]["5"]["level"]), (22000, 7))
            dashboard.db.close()

    def test_one_token_changes_without_touching_the_others(self):
        self.editor.secret_store.get_tokens.return_value = ["first", "second", "third"]
        for key, value, expected in ((token_key("second"), "new", ["first", "new", "third"]),
                                     (token_key("second"), "", ["first", "third"]),
                                     (token_key("first"), "new", ["new", "second", "third"]),
                                     (token_key("third"), " third ", ["first", "second", "third"]),
                                     (None, "fourth, fifth", ["first", "second", "third", "fourth", "fifth"])):
            with self.subTest(key=key, value=value):
                state = json.dumps(self.set_token(value, key))
                self.editor.secret_store.set_tokens.assert_called_with("Main", expected)
                for token in expected:
                    self.assertNotIn(token, json.loads(state)["profiles"][0]["values"].values())

    def test_a_token_edit_that_would_lose_an_account_is_refused(self):
        self.editor.secret_store.get_tokens.return_value = ["first", "second"]
        for key, value, message in ((token_key("gone"), "", "changed"), (token_key("first"), "", "additional"),
                                    (token_key("first"), "second", "already"), (None, "first", "already"),
                                    (None, "x,x", "already"), (None, " ", "Paste"),
                                    (token_key("first"), "a,b", "one token")):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, message):
                self.set_token(value, key)
        self.editor.secret_store.set_tokens.assert_not_called()

    def test_the_last_token_can_be_removed(self):
        self.editor.secret_store.get_tokens.return_value = ["only"]
        self.set_token("", token_key("only"))
        self.editor.secret_store.set_tokens.assert_called_once_with("Main", [])

    def test_a_failed_save_puts_the_old_tokens_back(self):
        self.editor.secret_store.get_tokens.return_value = ["first", "second"]
        self.editor.save_presets.return_value = False
        with self.assertRaises(ValueError):
            self.set_token("", token_key("second"))
        self.editor.secret_store.set_tokens.assert_called_with("Main", ["first", "second"])
        self.assertIs(self.editor.presets["Main"], self.original)

    def test_accounts_show_names_and_only_reveal_hands_out_a_token(self):
        known = base64.b64encode(b"123456789012345678").decode().rstrip("=") + ".abc.def"
        self.editor.secret_store.get_tokens.return_value = [known, "odd-token"]
        player_stats.write(self.dashboard.db, "Main", "Main", "name", 123456789012345678, "hyni", time.time())
        accounts = self.dashboard.request("accounts", {"name": "Main"})
        self.assertEqual([a["name"] for a in accounts["accounts"]], ["hyni", ""])
        for shown in (accounts, self.dashboard.request("state", {}), self.dashboard.request("init", {})):
            self.assertNotIn(known, json.dumps(shown))
            self.assertNotIn("odd-token", json.dumps(shown))
        key = accounts["accounts"][1]["key"]
        self.assertEqual(self.dashboard.request("reveal", {"name": "Main", "key": key}), {"token": "odd-token"})
        with self.assertRaisesRegex(ValueError, "changed"):
            self.dashboard.request("reveal", {"name": "Main", "key": "missing"})

    def test_account_id_is_read_only_from_a_real_token_start(self):
        self.assertEqual(player_stats.account_id("MTIzNDU2Nzg5MDEyMzQ1Njc4.x.y"), "123456789012345678")
        for token in ("", None, "abc", "private-value", "bm90LWFuLWlk.x.y", "\u0131\u0131\u0131\u0131.x"):
            self.assertEqual(player_stats.account_id(token), "")

    def test_a_saved_webhook_is_never_returned(self):
        self.editor.presets["Main"]["webhook_url"] = "hidden-webhook"
        self.assertNotIn("hidden-webhook", json.dumps(self.dashboard.request("state", {})))
        self.dashboard.request("credentials", dict(name="Main", field="webhook_url", value=""))
        self.assertFalse(self.editor.presets["Main"]["webhook_url"])

    def test_a_bot_started_outside_the_app_shows_as_running(self):
        bot = RunningBot(77, ["Main", "Other"])
        self.editor.running_bots.return_value = {"Main": [bot], "Other": [bot]}
        self.editor.is_running.return_value = True
        player_stats.write(self.dashboard.db, "Main", "Main", "remaining", "", 4, time.time())
        self.dashboard.db.execute("UPDATE rolls SET pid=77")
        profile = self.dashboard.request("state", {})["profiles"][0]
        self.assertEqual((profile["running"], profile["together"], profile["stats"]["live"]), (True, ["Other"], {"Main": 4}))
        for action, message in (("start", "already running"), ("delete", "Stop this preset")):
            with self.assertRaisesRegex(ValueError, message):
                self.dashboard.request(action, {"name": "Main"})
        self.editor.run_bot.assert_not_called()
        self.dashboard.request("stop", {"name": "Main"})
        self.editor.stop_bot.assert_called_once()

    def test_live_rolls_and_unique_confirmations(self):
        db = self.dashboard.db
        now = time.time()
        for account, remaining, seen in (("Main", 0, now), ("Main #2", 3, now), ("Old", 9, now-20)):
            player_stats.write(db, "Main", account, "remaining", "", remaining, seen)
        for _ in range(2):
            player_stats.write(db, "Main", "Main", "kakera", 123, 50, now)
        player_stats.write(db, "Other", "Other", "kakera", 123, 100, now)
        player_stats.write(db, "Main", "Main", "divorce", 234, 10, now-172800)
        stats = player_stats.summary(db, "Main", os.getpid())
        self.assertEqual(stats["live"], {"Main": 0, "Main #2": 3})
        self.assertEqual(stats["today"], {"kakera": 50})
        self.assertEqual(stats["totals"], {"kakera": 50, "divorce": 10})
        self.assertFalse(player_stats.summary(db, "Main", None)["live"])

    def test_crystal_pictures_reach_the_window_and_cached_ones_win(self):
        icons = self.dashboard.request("init", {})["icons"]
        self.assertTrue({"kakera", "kakerap", "spu"} <= set(icons))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "kakeraP.png").write_bytes(b"\x89PNG new")
            Path(folder, "spU.png").write_bytes(b"not a picture")
            Path(folder, "other.png").write_bytes(b"\x89PNG")
            self.assertEqual(crystal_icons(folder), {"kakerap": "data:image/png;base64,iVBORyBuZXc="})

    def test_picture_precedence_and_origin(self):
        db = self.dashboard.db
        payload = dict(name="Main", keys=["Rem"])
        player_stats.picture(db, "Main", "Rem", "https://other.invalid/file.png", False)
        self.assertEqual(self.dashboard.request("pictures", payload)["pictures"], {})
        custom = "data:image/jpeg;base64,/9j/"
        self.dashboard.request("picture", dict(name="Main", character="Rem", src=custom))
        player_stats.picture(db, "Main", "REM", "https://cdn.discordapp.com/portrait.png", False)
        self.assertEqual(self.dashboard.request("pictures", payload)["pictures"], {"rem": custom})

    def test_optional_override_reset_and_server_reset_minute(self):
        self.original["chaos_emojis"] = ["custom"]
        self.save({"chaos_emojis": None, "server_reset_minute": 0})
        self.assertNotIn("chaos_emojis", self.editor.presets["Main"])
        self.assertEqual(self.editor.presets["Main"]["server_reset_minute"], 0)

    def test_create_duplicate_delete_in_dashboard(self):
        self.editor.new_profile.side_effect = build_recommended_preset
        self.editor.secret_store.get_tokens.return_value = ["primary"]
        self.dashboard.request("create", dict(target="Second"))
        self.dashboard.request("duplicate", dict(name="Main", target="Copy"))
        self.editor.secret_store.set_tokens.assert_called_once_with("Copy", ["primary"])
        self.dashboard.request("delete", dict(name="Copy"))
        self.assertEqual(set(self.editor.presets), {"Main", "Second"})

    def select(self, command, *names):
        return self.dashboard.request("selected", dict(command=command, names=list(names)))

    def three(self):
        for name in ("Alt", "Night/Shift"):
            self.editor.presets[name] = dict(self.original, wishlist=[name])

    def test_selected_presets_are_duplicated_in_list_order(self):
        self.three()
        self.editor.secret_store.get_tokens.return_value = ["primary"]
        self.select("duplicate", "Night/Shift", "Main")
        self.assertEqual(list(self.editor.presets), ["Main", "Alt", "Night/Shift", "Main copy", "Night-Shift copy"])
        self.assertEqual(self.editor.presets["Night-Shift copy"]["wishlist"], ["Night/Shift"])
        self.assertEqual(self.editor.presets["Main copy"]["token"], "")
        self.editor.secret_store.set_tokens.assert_any_call("Main copy", ["primary"])
        self.editor.save_presets.assert_called_once()
        self.select("duplicate", "Main")
        self.assertIn("Main copy 2", self.editor.presets)
        self.editor.presets["x" * 80] = dict(self.original)
        self.select("duplicate", "x" * 80)
        self.assertIn("x" * 75 + " copy", self.editor.presets)

    def test_a_failed_save_undoes_every_selected_change(self):
        self.three()
        before = dict(self.editor.presets)
        self.editor.secret_store.get_tokens.return_value = ["primary"]
        self.editor.save_presets.return_value = False
        for command in ("duplicate", "delete"):
            with self.assertRaisesRegex(ValueError, "Could not save"):
                self.select(command, "Main", "Alt")
            self.assertEqual(self.editor.presets, before)
        self.assertEqual([call.args for call in self.editor.secret_store.delete_token.call_args_list],
                         [("Main copy",), ("Alt copy",)])
        self.editor._manage_autostart.assert_not_called()

    def test_selected_presets_are_deleted_only_when_all_are_stopped(self):
        self.three()
        self.editor.is_running.side_effect = lambda name: name == "Alt"
        with self.assertRaisesRegex(ValueError, "before deleting them: Alt"):
            self.select("delete", "Main", "Alt")
        self.assertEqual(len(self.editor.presets), 3)
        state = self.select("delete", "Main", "Night/Shift")
        self.assertEqual([p["name"] for p in state["profiles"]], ["Alt"])
        self.assertEqual([call.args for call in self.editor.secret_store.delete_token.call_args_list],
                         [("Main",), ("Night/Shift",)])
        self.editor.select_preset.assert_called_with("Alt")

    def test_stop_ignores_selected_presets_that_are_not_running(self):
        self.three()
        self.editor.is_running.side_effect = lambda name: name != "Main"
        state = self.select("stop", "Main", "Alt", "Night/Shift")
        self.editor._stop_processes.assert_called_once_with("Alt", "Night/Shift")
        self.assertEqual([h["name"] for h in state["history"]], ["Alt", "Night/Shift"])

    def test_start_names_the_ones_that_could_not_start(self):
        self.three()
        self.editor.start_presets.return_value = (["Main"], {"Alt": "Token is missing."})
        with self.assertRaisesRegex(ValueError, "Not started:\nAlt: Token is missing."):
            self.select("start", "Alt", "Main")
        self.editor.start_presets.assert_called_once_with(["Main", "Alt"])
        self.assertEqual([h["name"] for h in self.dashboard.request("state", {})["history"]], ["Main"])

    def test_an_outdated_selection_changes_nothing(self):
        for names in ((), ("Main", "Gone")):
            with self.assertRaisesRegex(ValueError, "Select the presets again"):
                self.select("delete", *names)
        self.assertEqual(list(self.editor.presets), ["Main"])

    def test_restart_reports_what_could_not_restart(self):
        self.editor.presets["Alt"] = dict(self.original)
        self.editor.restart_presets.return_value = (["Main"], {})
        state = self.dashboard.request("restart", dict(names=["Alt", "Main", "Gone"]))
        self.editor.restart_presets.assert_called_once_with(["Main", "Alt"])
        self.assertEqual([(h["name"], h["title"]) for h in state["history"]], [("Main", "Restart requested")])
        self.editor.restart_presets.return_value = (["Main"], {"Alt": "Token is missing."})
        with self.assertRaisesRegex(ValueError, "Not restarted:\nAlt: Token is missing."):
            self.dashboard.request("restart", dict(names=["Main", "Alt"]))
        self.editor.restart_presets.return_value = ([], {})
        with self.assertRaisesRegex(ValueError, "no longer running"):
            self.dashboard.request("restart", dict(names=["Main"]))

    def folder(self, command, name=None, **payload):
        return self.dashboard.request("folder", dict(payload, command=command, name=name))

    def move(self, name, folder):
        return self.dashboard.request("move", dict(name=name, folder=folder))

    def test_folders_sort_presets_without_changing_them(self):
        self.editor.presets["Alt"] = dict(self.original)
        before = dict(self.editor.presets)
        self.folder("create", target=" work ")
        state = self.folder("create", target="Alts")
        self.assertEqual(state["folders"], [dict(name="Alts", closed=False), dict(name="work", closed=False)])
        where = lambda state: {p["name"]: p["folder"] for p in state["profiles"]}
        self.move("Main", "Alts")
        self.move("Alt", "Alts")
        self.assertEqual(where(self.move("Main", "work")), {"Main": "work", "Alt": "Alts"})
        state = self.folder("rename", "work", target="Work")
        self.assertEqual((where(state)["Main"], self.folder("fold", "Work", closed=True)["folders"][1]["closed"]), ("Work", True))
        self.assertEqual(where(self.move("Alt", None))["Alt"], "")
        self.assertEqual(self.editor.presets, before)
        self.editor.save_presets.assert_not_called()
        self.editor.secret_store.get_tokens.return_value = []
        self.editor.new_profile.side_effect = build_recommended_preset
        self.assertEqual(where(self.dashboard.request("duplicate", dict(name="Main", target="Copy")))["Copy"], "Work")
        self.assertEqual(where(self.dashboard.request("create", dict(name="Main", target="New")))["New"], "")
        self.dashboard.request("delete", dict(name="Copy"))
        self.assertEqual(where(self.dashboard.request("create", dict(target="Copy")))["Copy"], "")
        state = self.folder("delete", "Work")
        self.assertEqual((set(where(state).values()), len(state["profiles"])), ({""}, 4))

    def test_selected_copies_stay_in_the_folder_of_their_original(self):
        self.three()
        self.folder("create", target="Work")
        self.move("Alt", "Work")
        state = self.select("duplicate", "Main", "Alt")
        self.assertEqual({p["name"]: p["folder"] for p in state["profiles"]},
                         {"Main": "", "Alt": "Work", "Night/Shift": "", "Main copy": "", "Alt copy": "Work"})
        self.editor.is_running.return_value = False
        self.select("delete", "Alt copy")
        self.editor.presets["Alt copy"] = dict(self.original)
        self.assertEqual(self.dashboard.request("state", {})["profiles"][-1]["folder"], "")

    def test_archived_presets_only_change_list(self):
        self.editor.presets["Alt"] = dict(self.original)
        before = dict(self.editor.presets)
        self.folder("create", target="Work")
        self.move("Main", "Work")
        archive = lambda name, archived: self.dashboard.request("archive", dict(name=name, archived=archived))
        hidden = lambda state: [p["name"] for p in state["profiles"] if p["archived"]]
        archive("Main", True)
        self.assertEqual(hidden(archive("Main", True)), ["Main"])
        self.assertEqual(self.editor.presets, before)
        self.editor.save_presets.assert_not_called()
        self.editor._manage_autostart.assert_not_called()
        self.editor.secret_store.get_tokens.return_value = []
        self.editor.new_profile.side_effect = build_recommended_preset
        self.assertEqual(hidden(self.dashboard.request("duplicate", dict(name="Main", target="Copy"))), ["Main", "Copy"])
        self.assertEqual(hidden(self.dashboard.request("create", dict(name="Main", target="New"))), ["Main", "Copy"])
        state = archive("Main", False)
        self.assertEqual((hidden(state), state["profiles"][0]["folder"]), (["Copy"], "Work"))
        self.dashboard.request("delete", dict(name="Copy"))
        self.assertEqual(hidden(self.dashboard.request("create", dict(target="Copy"))), [])

    def test_folder_names_are_checked(self):
        self.folder("create", target="Work")
        for target in ("WORK", " ", "x" * 81):
            with self.assertRaisesRegex(ValueError, "unique folder name"):
                self.folder("create", target=target)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.folder("rename", "Gone", target="New")
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.move("Main", "Gone")

    def test_the_chosen_order_is_kept_and_only_changes_the_view(self):
        self.editor.presets["Alt"] = dict(self.original)
        self.assertEqual(self.dashboard.request("state", {})["sort"], "")
        self.dashboard.request("sort", dict(by="used"))
        state = self.dashboard.request("state", {})
        self.assertEqual((state["sort"], [p["name"] for p in state["profiles"]]), ("used", ["Main", "Alt"]))
        self.editor.save_presets.assert_not_called()
        self.editor._manage_autostart.assert_not_called()

    def test_the_pro_line_stays_hidden_once_it_is_closed(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(player_ui, "sys", Mock(platform="win32")):
            first = Dashboard(self.editor, folder)
            try:
                self.assertTrue(first.request("init", {})["pro"])
                with patch.object(player_ui.webbrowser, "open") as opened:
                    self.assertTrue(first.request("pro", {"command": "open"})["pro"])
                opened.assert_called_once_with(PRO_PAGE)
                self.assertFalse(first.request("pro", {"command": "hide"})["pro"])
                with self.assertRaisesRegex(ValueError, "Unknown action"):
                    first.request("pro", {"command": "other"})
            finally:
                first.db.close()
            again = Dashboard(self.editor, folder)
            try:
                self.assertFalse(again.request("state", {})["pro"])
            finally:
                again.db.close()

    def test_the_pro_line_is_only_for_the_free_app_on_windows(self):
        with patch.object(player_ui, "sys", Mock(platform="linux")):
            self.assertFalse(self.dashboard.request("state", {})["pro"])
        with patch.object(player_ui, "sys", Mock(platform="win32")):
            self.assertTrue(self.dashboard.request("state", {})["pro"])
            self.editor.extensions = [Mock(title="Cloud", spec=["title"])]
            self.assertFalse(self.dashboard.request("state", {})["pro"])

    def test_last_used_comes_from_the_logs(self):
        with tempfile.TemporaryDirectory() as base:
            logs = Path(base, "logs")
            logs.mkdir()
            for name, seen in (("Main-2026-01-01_10-00-00", 100), ("Main-2026-01-02_10-00-00", 300),
                               ("Main #2-2026-01-03_10-00-00", 900), ("a_b-2026-01-03_10-00-00", 500), ("Main-notes", 999)):
                path = logs / (name + "_log.txt")
                path.write_text("x")
                os.utime(path, (seen, seen))
            self.dashboard.directory = base
            self.editor.presets["a/b"] = dict(self.original)
            self.editor.presets["New"] = dict(self.original)
            used = {p["name"]: p["used"] for p in self.dashboard.request("state", {})["profiles"]}
        self.assertEqual(used, {"Main": 300, "a/b": 500, "New": None})

    def test_log_names_match_the_bot(self):
        from mudae_bot import BotLogger
        for name in ("Main", "a/b:c?", "  dots.. ", "x" * 90, "レム"):
            self.assertEqual(player_stats.log_stem(name), BotLogger._log_file_stem(name))

    def test_last_edited_follows_saved_changes_only(self):
        self.editor.presets["Alt"] = dict(self.original)
        edited = lambda: {p["name"]: bool(p["edited"]) for p in self.dashboard.request("state", {})["profiles"]}
        self.assertEqual(edited(), {"Main": False, "Alt": False})
        change = dict(name="Main", changes=dict(min_kakera=321), before=self.dashboard._values("Main"))
        self.editor.save_presets.return_value = False
        with self.assertRaises(ValueError):
            self.dashboard.request("save", change)
        self.assertEqual(edited(), {"Main": False, "Alt": False})
        self.editor.save_presets.return_value = True
        self.dashboard.request("save", change)
        self.assertEqual(edited(), {"Main": True, "Alt": False})
        self.editor.secret_store.get_tokens.return_value = []
        self.dashboard.request("duplicate", dict(name="Alt", target="Copy"))
        self.assertEqual(edited(), {"Main": True, "Alt": False, "Copy": True})
        self.select("duplicate", "Alt")
        self.assertEqual(edited(), {"Main": True, "Alt": False, "Copy": True, "Alt copy": True})

    def test_bundle_covers_all_generated_settings_and_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            generate_schema(str(Path(__file__).resolve().parents[1]), directory)
            expected = json.loads((Path(directory) / "android_schema.json").read_text(encoding="utf-8"))["fields"]
        actual = json.loads(BUNDLE.read_text(encoding="utf-8"))["fields"]
        self.assertEqual(set(actual), set(expected) | {"inactive_hours"})
        for key, field in expected.items():
            with self.subTest(key=key):
                self.assertEqual(actual[key].get("choices"), field.get("choices"))
                if key == "kakera_power_thresholds":
                    self.assertEqual(actual[key]["default"], {})
                else:
                    self.assertEqual(actual[key]["default"], field["default"])
                    self.assertEqual(actual[key]["type"], field["type"])

    def save(self, changes):
        return self.dashboard.request("save", {"name": "Main", "before": self.original, "changes": changes})

    def test_no_secrets_and_only_explicit_changes_persist(self):
        state = self.dashboard.request("init", {})
        self.assertNotIn("private-value", json.dumps(state))
        self.assertFalse(PRIVATE.intersection(state["profiles"][0]["values"]))
        self.save({"wishlist": ["B"]})
        self.assertEqual(self.editor.presets["Main"], dict(self.original, wishlist=["B"]))
        self.editor.secret_store.set_tokens.assert_not_called()
        self.assertRaises(ValueError, self.save, {"wishlist": ["C"]})

    def test_a_channel_id_saved_as_a_number_can_be_changed_on_a_copy(self):
        """The classic editor stores numbers, and the page rounds numbers this long."""
        self.editor.presets["Main"] = dict(self.original, channel_id=1234567890123456789)
        self.editor.secret_store.get_tokens.return_value = []
        state = self.dashboard.request("duplicate", dict(name="Main", target="Copy"))
        page = json.loads(json.dumps(state), parse_int=lambda digits: int(float(digits)))
        shown = next(p for p in page["profiles"] if p["name"] == "Copy")["values"]
        self.assertEqual(shown["channel_id"], "1234567890123456789")
        self.dashboard.request("save", dict(name="Copy", before=shown, changes=dict(channel_id="1234567890123456700")))
        self.assertEqual(self.editor.presets["Copy"]["channel_id"], "1234567890123456700")
        self.assertEqual(self.editor.presets["Main"]["channel_id"], 1234567890123456789)

    def test_invalid_or_protected_values_do_not_write(self):
        for changes in ({"rolling": "false"}, {"token": "x"}, {"new_field": 1},
                        {"min_kakera": -1}, {"kakera_filter_match_mode": "none"}):
            with self.subTest(changes=changes):
                self.assertRaises(ValueError, self.save, changes)
        self.editor.save_presets.assert_not_called()

    def test_failed_write_restores_preset(self):
        self.editor.save_presets.return_value = False
        self.assertRaises(ValueError, self.save, {"wishlist": ["B"]})
        self.assertIs(self.editor.presets["Main"], self.original)
