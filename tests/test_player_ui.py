import json
import os
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from android.generate_schema import main as generate_schema
from mudae_core.player_ui import BUNDLE, Dashboard, PRIVATE
from mudae_core import player_stats
from mudae_preset_editor import build_recommended_preset


class PlayerDashboardTests(unittest.TestCase):
    def setUp(self):
        self.original = dict(build_recommended_preset(), channel_id="123456789012345678",
                             wishlist=["A"], token="private-value", tokens=["private-value"],
                             custom_setting={"nested": [1, 2]})
        self.editor = Mock(presets={"Main": self.original}, extensions=[], bot_processes={},
                           current_preset="Main", is_dirty=False)
        self.editor.save_presets.return_value = True
        self.dashboard = Dashboard(self.editor)
        self.addCleanup(self.dashboard.db.close)

    def test_private_replacements_never_return_saved_values(self):
        self.editor.secret_store.get_tokens.return_value = ["old", "second"]
        for field, value, expected in (("token", "replacement", ["replacement", "second"]),
                                       ("tokens", "third,fourth", ["old", "third", "fourth"]),
                                       ("tokens", "", ["old"])):
            state = self.dashboard.request("credentials", dict(name="Main", field=field, value=value))
            self.editor.secret_store.set_tokens.assert_called_with("Main", expected)
            self.assertFalse(PRIVATE.intersection(state["profiles"][0]["values"]))
        self.editor.presets["Main"]["webhook_url"] = "hidden-webhook"
        self.assertNotIn("hidden-webhook", json.dumps(self.dashboard.request("state", {})))
        self.dashboard.request("credentials", dict(name="Main", field="webhook_url", value=""))
        self.assertFalse(self.editor.presets["Main"]["webhook_url"])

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

    def test_the_chosen_order_is_kept_and_only_changes_the_view(self):
        self.editor.presets["Alt"] = dict(self.original)
        self.assertEqual(self.dashboard.request("state", {})["sort"], "")
        self.dashboard.request("sort", dict(by="used"))
        state = self.dashboard.request("state", {})
        self.assertEqual((state["sort"], [p["name"] for p in state["profiles"]]), ("used", ["Main", "Alt"]))
        self.editor.save_presets.assert_not_called()
        self.editor._manage_autostart.assert_not_called()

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
