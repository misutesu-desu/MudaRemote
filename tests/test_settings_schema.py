"""The generated settings schema: collapsible choices, conditional fields and button widgets.

These keys are pure data. The classic editor never reads the schema, and the native
Android screen ignores keys it does not know, so both keep working unchanged.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def conditions(field):
    raw = field.get("visible_when")
    if raw is None:
        return []
    return raw if isinstance(raw, list) else [raw]


class SettingsSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        subprocess.run([sys.executable, "-I", os.path.join(ROOT, "android", "generate_schema.py"), ROOT, cls.tmp.name],
                       check=True, capture_output=True)
        with open(os.path.join(cls.tmp.name, "android_schema.json"), encoding="utf-8") as handle:
            cls.fields = json.load(handle)["fields"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_choice_has_labelled_options_an_order_and_a_valid_default(self):
        choice_fields = {key: f for key, f in self.fields.items() if "choices" in f}
        self.assertIn("harem_give_trigger", choice_fields)
        self.assertIn("loot_mode", choice_fields)
        for key, field in choice_fields.items():
            with self.subTest(key=key):
                self.assertIsInstance(field["choices"], dict)
                self.assertGreaterEqual(len(field["choices"]), 2)
                for value, label in field["choices"].items():
                    self.assertIsInstance(value, str)
                    self.assertTrue(isinstance(label, str) and label.strip())
                self.assertEqual(field["choice_order"], list(field["choices"]))
                self.assertIn(field["default"], field["choices"])

    def test_visible_when_points_at_existing_fields_and_values(self):
        found = 0
        for key, field in self.fields.items():
            for condition in conditions(field):
                found += 1
                with self.subTest(key=key):
                    self.assertEqual(set(condition), {"field", "equals"})
                    self.assertNotEqual(condition["field"], key)
                    controller = self.fields[condition["field"]]
                    wanted = condition["equals"]
                    wanted = wanted if isinstance(wanted, list) else [wanted]
                    self.assertTrue(wanted)
                    for value in wanted:
                        if "choices" in controller:
                            self.assertIn(value, controller["choices"])
                        else:
                            self.assertEqual(controller["type"], "boolean")
                            self.assertIsInstance(value, bool)
        self.assertGreaterEqual(found, 20)

    def test_a_controlling_field_is_never_conditional_on_its_dependents(self):
        for key, field in self.fields.items():
            for condition in conditions(field):
                back = {c["field"] for c in conditions(self.fields[condition["field"]])}
                self.assertNotIn(key, back)

    def test_harem_trigger_shows_only_the_number_of_the_chosen_kind(self):
        for key, kind in (("harem_give_pages", "pages"), ("harem_give_characters", "characters"),
                          ("harem_give_value", "value")):
            with self.subTest(key=key):
                self.assertIn({"field": "harem_give_trigger", "equals": kind}, conditions(self.fields[key]))
                self.assertIn({"field": "auto_give_harem", "equals": True}, conditions(self.fields[key]))

    def test_fields_that_a_manual_action_reads_stay_visible(self):
        for key in ("spheres_keep", "perk10_max_characters", "perk10_amount", "perk10_now_round", "fast_setup_round"):
            with self.subTest(key=key):
                self.assertNotIn("visible_when", self.fields[key])

    def test_counters_have_button_widgets_and_stay_numbers(self):
        self.assertEqual(self.fields["fast_setup_round"]["widget"], "send_again")
        self.assertEqual(self.fields["perk10_now_round"]["widget"], "request_now")
        for key in ("fast_setup_round", "perk10_now_round"):
            self.assertEqual(self.fields[key]["type"], "number")
        widgets = {f.get("widget") for f in self.fields.values()} - {None}
        self.assertEqual(widgets, {"send_again", "request_now"})

    def test_labels_and_sections_are_unchanged_for_the_existing_screens(self):
        # The hints add keys only; no field moves or is renamed.
        self.assertEqual(self.fields["harem_give_trigger"]["section"], "Spheres and Emoji")
        self.assertEqual(self.fields["loot_mode"]["section"], "Kakera Loot")
        self.assertEqual(self.fields["fast_setup_round"]["label"], "Fast Setup Round")

    def test_native_screen_still_reads_choices_as_before(self):
        kotlin_path = os.path.join(ROOT, "android", "app", "src", "main", "java", "com", "mudaremote", "android",
                                   "MainActivity.kt")
        with open(kotlin_path, encoding="utf-8") as handle:
            kotlin = handle.read()
        self.assertIn('optJSONObject("choices")', kotlin)


if __name__ == "__main__":
    unittest.main()
