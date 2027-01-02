"""The settings of max perks: the preset, the editor and the Android form."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from mudae_core import bot_config
from mudae_core.config import validate_preset
from mudae_core.max_perks import MAX_PERKS_DEFAULTS, MaxPerksSettings, own_list

try:
    import mudae_preset_editor as editor
except ModuleNotFoundError as error:   # a machine without Tk
    if error.name != "tkinter":
        raise
    editor = None

ROOT = Path(__file__).resolve().parents[1]


class MaxPerksSettingsTests(unittest.TestCase):
    def test_every_setting_reaches_the_android_form_with_its_default(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, "-I", str(ROOT / "android" / "generate_schema.py"), str(ROOT), out], check=True)
            fields = json.loads(Path(out, "android_schema.json").read_text(encoding="utf-8"))["fields"]
        for key, default in MAX_PERKS_DEFAULTS.items():
            self.assertEqual((fields[key]["default"], fields[key]["section"]), (default, "Spheres and Emoji"), key)
        self.assertEqual(fields["max_perks_now_round"]["default"], 0)

    def test_every_setting_is_in_the_example_and_applied_to_a_running_account(self):
        example = json.loads((ROOT / "presets.example.json").read_text(encoding="utf-8"))
        preset = next(iter(example.values()))
        for key, default in {**MAX_PERKS_DEFAULTS, "max_perks_now_round": 0}.items():
            self.assertEqual(preset[key], default, key)
            self.assertIn(key, bot_config.LIVE_CONFIG_ATTRIBUTES)

    def test_commands_as_the_player_writes_them(self):
        for text, stored in (("$mmz-20", "$mmz-20"), ("  MMZ%-z= ", "$mmz%-z="), ("$mmrz-  $ Some  Series", "$mmrz- $ Some Series")):
            self.assertEqual(own_list(text), stored)
        for text in ("", "$", "$mm", "$mmrk", "$mmzi", "$oiall Rem", "$give Rem <@1>", "$mmz <@123>", "$mmz 123456789012345678",
                     "$mmz-10 | max 5\n$divorce Rem", "$mmz-10\n$divorce Rem", "$mmz " + "a" * 200, None, 5):
            self.assertIsNone(own_list(text), text)

    def test_a_profile_from_before_starts_at_30000_and_off(self):
        settings = MaxPerksSettings.from_preset({})
        self.assertEqual((settings.enabled, settings.min_spheres, settings.list_kind), (False, 30_000, "mmz="))

    def test_wrong_values_are_named(self):
        def errors(**data):
            return "\n".join(validate_preset(data, require_runtime=False))
        self.assertNotIn("When spheres reach", errors(max_perks_min_spheres=200, max_perks_keep_spheres=500))
        for data, words in (({"max_perks_min_spheres": 100}, "When spheres reach this amount or more"),
                            ({"max_perks_keep_spheres": -1}, "Spheres to leave untouched"),
                            ({"max_perks_daily_cap": 0}, "Runs a day"), ({"max_perks_list": "mmz"}, "Characters to take"),
                            ({"max_perks_now_round": -1}, "max")):
            self.assertIn(words.casefold(), errors(**data).casefold(), data)

    def test_a_command_that_is_no_list_is_refused(self):
        def errors(value):
            return "\n".join(validate_preset({"max_perks_list": value}, require_runtime=False))
        self.assertIn("Characters to take must be a $mm list", errors("$divorce Rem"))
        self.assertNotIn("Characters to take", errors("$mmz-20"))
        self.assertEqual(MaxPerksSettings.from_preset({"max_perks_list": "$mmz-20"}).list_kind, "$mmz-20")


    @unittest.skipIf(editor is None, "needs Tk")
    def test_the_editors_button_counts_up_once_per_press(self):
        page = mock.Mock(spec=editor.PresetEditor, current_preset="example", _max_perks_now_round_draft=None,
                         presets={"example": {"max_perks_now_round": 4}})
        editor.PresetEditor._request_max_perks(page)
        editor.PresetEditor._request_max_perks(page)
        self.assertEqual(page._max_perks_now_round_draft, 6)

    @unittest.skipIf(editor is None, "needs Tk")
    def test_the_editor_saves_the_fields(self):
        def value(content):
            return SimpleNamespace(get=lambda: content)
        page = mock.Mock(spec=editor.PresetEditor, current_preset="example", _max_perks_now_round_draft=5, _perk10_now_round_draft=None,
                         presets={"example": {}})
        page.widgets = {"auto_max_perks": value(True), "max_perks_min_spheres": value("45,000"), "max_perks_list": value("mmz-"),
                        "max_perks_keep_spheres": value("2000"), "max_perks_daily_cap": value("2"), "inactive_hours": value(""),
                        "reactive_kakera_delay_min": value("0.3"), "reactive_kakera_delay_max": value("1.0")}
        page._persist_preset_data.return_value = True
        self.assertTrue(editor.PresetEditor.save_current_preset(page, show_success=False))
        saved = page._persist_preset_data.call_args.args[0]
        self.assertEqual({key: saved[key] for key in (*MAX_PERKS_DEFAULTS, "max_perks_now_round")},
                         {"auto_max_perks": True, "max_perks_min_spheres": 45000, "max_perks_list": "mmz-",
                          "max_perks_keep_spheres": 2000, "max_perks_daily_cap": 2, "max_perks_now_round": 5})


if __name__ == "__main__":
    unittest.main()
