"""The shop's settings: the preset, the editor and the Android form."""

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
from mudae_core.shop_upgrade import SHOP_DEFAULTS, ShopSettings, shop_facts

try:
    import mudae_preset_editor as editor
except ModuleNotFoundError as error:   # a machine without Tk
    if error.name != "tkinter":
        raise
    editor = None

ROOT = Path(__file__).resolve().parents[1]


class ShopSettingsTests(unittest.TestCase):
    def test_every_setting_reaches_the_android_form_with_its_default(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, "-I", str(ROOT / "android" / "generate_schema.py"), str(ROOT), out], check=True)
            fields = json.loads(Path(out, "android_schema.json").read_text(encoding="utf-8"))["fields"]
        for key, default in SHOP_DEFAULTS.items():
            self.assertEqual((fields[key]["default"], fields[key]["section"]), (default, "Spheres and Emoji"), key)
        self.assertEqual(fields["shop_now_round"]["default"], 0)

    def test_every_setting_is_in_the_example_and_applied_to_a_running_account(self):
        example = json.loads((ROOT / "presets.example.json").read_text(encoding="utf-8"))
        preset = next(iter(example.values()))
        for key, default in {**SHOP_DEFAULTS, "shop_now_round": 0}.items():
            self.assertEqual(preset[key], default, key)
            self.assertIn(key, bot_config.LIVE_CONFIG_ATTRIBUTES)

    def test_who_chooses(self):
        self.assertTrue(ShopSettings.from_preset({}).auto_pick)
        chosen = ShopSettings.from_preset({"shop_auto_pick": False, "shop_perks": [5, 3]})
        self.assertEqual((chosen.auto_pick, chosen.perks, chosen.nothing_chosen), (False, (5, 3), False))
        self.assertTrue(ShopSettings.from_preset({"shop_auto_pick": False}).nothing_chosen)

    def test_wrong_values_are_named(self):
        def errors(**data):
            return "\n".join(validate_preset(data, require_runtime=False))
        self.assertNotIn("shop", errors(shop_perks=[5, 3], shop_keep_spheres=500).casefold())
        for data in ({"shop_perks": [12]}, {"shop_perks": ["x"]}, {"shop_keep_spheres": -1}, {"auto_shop": "yes"},
                     {"shop_save_up": 1}, {"shop_now_round": -1}):
            self.assertIn("shop", errors(**data).casefold(), data)

    @unittest.skipIf(editor is None, "needs Tk")
    def test_the_editors_button_counts_up_once_per_press(self):
        page = mock.Mock(spec=editor.PresetEditor, current_preset="example", _shop_now_round_draft=None,
                         presets={"example": {"shop_now_round": 4}})
        editor.PresetEditor._request_upgrade_shop(page)
        editor.PresetEditor._request_upgrade_shop(page)
        self.assertEqual(page._shop_now_round_draft, 6)

    @unittest.skipIf(editor is None, "needs Tk")
    def test_the_editor_saves_the_fields(self):
        def value(content):
            return SimpleNamespace(get=lambda: content)
        page = mock.Mock(spec=editor.PresetEditor, current_preset="example", _shop_now_round_draft=5, _perk10_now_round_draft=None,
                         presets={"example": {}})
        page.widgets = {"auto_shop": value(True), "shop_save_up": value(False), "shop_auto_pick": value(False),
                        "shop_keep_spheres": value("2000"), "shop_perks": value("5, 3"), "inactive_hours": value(""),
                        "reactive_kakera_delay_min": value("0.3"), "reactive_kakera_delay_max": value("1.0")}
        page._persist_preset_data.return_value = True
        self.assertTrue(editor.PresetEditor.save_current_preset(page, show_success=False))
        saved = page._persist_preset_data.call_args.args[0]
        self.assertEqual({key: saved[key] for key in (*SHOP_DEFAULTS, "shop_now_round")},
                         {"auto_shop": True, "shop_perks": [5, 3], "shop_save_up": False, "shop_keep_spheres": 2000,
                          "shop_auto_pick": False, "shop_now_round": 5})


@unittest.skipIf(editor is None, "needs Tk")
class ShopPerkPickerTests(unittest.TestCase):
    """The list with arrows in the editor."""

    def setUp(self):
        try:
            self.root = editor.tk.Tk()
        except editor.tk.TclError:
            self.skipTest("no display")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.facts = shop_facts(None)
        self.changes = []
        self.chips = editor.ChipListWidget(self.root, *["#111111"] * 6, state_callback=lambda: self.changes.append(1))
        self.auto = editor.tk.BooleanVar(self.root, True)
        self.picker = editor.ShopPerkPicker(self.root, self.chips, self.auto, lambda: self.facts)

    def press(self, *key):
        self.picker.buttons[key if len(key) > 1 else key[0]].invoke()

    def test_the_arrows_change_the_order_and_mark_the_preset(self):
        self.press(3, "up")
        self.assertEqual(self.chips.get(), "1, 3, 2, 4, 5, 6, 7, 8, 9, 10")
        self.press(3, "down")
        self.assertEqual(self.chips.get(), "1, 2, 3, 4, 5, 6, 7, 8, 9, 10")
        self.assertEqual(len(self.changes), 2)
        self.assertEqual(self.picker.buttons[1, "up"]["state"], "disabled")
        self.assertEqual(self.picker.buttons[10, "down"]["state"], "disabled")
        self.press("automatic")
        self.assertEqual(self.chips.get(), "")

    def test_while_the_bot_chooses_maxed_and_unread_perks_are_skipped(self):
        self.facts = shop_facts({"levels": {str(perk): 10 if perk == 1 else perk - 1 for perk in range(1, 11)}, "unread": [4]})
        self.chips.insert(0, "1, 2")
        self.assertEqual(self.picker.rows(), ([2, 10, 9, 8, 7, 6, 5, 3], [1, 4]))
        self.assertNotIn((1, "up"), self.picker.buttons)
        self.press(10, "up")
        self.assertEqual(self.chips.get(), "10, 2, 9, 8, 7, 6, 5, 3, 1")

    def test_the_player_turns_perks_on_when_he_chooses(self):
        self.auto.set(False)
        self.press(5, "buy")
        self.press(3, "buy")
        self.press(3, "up")
        self.assertEqual(self.chips.get(), "3, 5")
        self.press(5, "buy")
        self.assertEqual((self.chips.get(), self.picker.rows()[0]), ("3", [3]))


if __name__ == "__main__":
    unittest.main()
