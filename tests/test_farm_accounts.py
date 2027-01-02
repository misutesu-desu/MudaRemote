"""Alts claim normally: only the chosen accounts of a config with several tokens farm."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES, apply_live_config, configure_client
from mudae_core.bot_runtime import BotInstance, RuntimeManager
from mudae_core.config import validate_preset
from mudae_core.farm_accounts import (
    account_farms, effective_farm_enabled, invalid_farm_accounts, normalize_farm_accounts,
)
from mudae_core.preset_reload import clean_preset, validate_live_preset
from mudae_core.runtime import prepare_active_presets

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = {
    "bot_name": "MudaRemote", "claim_emojis": ["c"], "kakera_emojis": ["k"],
    "sphere_emojis": ["s"], "slash_available": True,
}
FARM = {
    "channel_id": 123, "farm_character_enabled": True, "farm_characters": ["Rem"],
    "farm_forcedivorce_after_claim": True,
}


def client_for(preset, index=1):
    client = SimpleNamespace(command_prefix="p", hourly_tu_refresh=False)
    configure_client(client, "test", {**preset, "_account_index": index}, **OPTIONS)
    return client


class FarmAccountsRuleTests(unittest.TestCase):
    def test_switch_off_every_account_farms_as_before(self):
        for index in (1, 2, 3):
            client = client_for(FARM, index)
            self.assertTrue(client.farm_character_enabled, index)
            self.assertTrue(client.farm_forcedivorce_after_claim)
        # a list without the switch changes nothing
        self.assertTrue(client_for({**FARM, "farm_accounts": [2]}, 1).farm_character_enabled)
        # and the loop itself off stays off everywhere
        self.assertFalse(client_for({**FARM, "farm_character_enabled": False}, 1).farm_character_enabled)

    def test_switch_on_only_the_first_account_farms_by_default(self):
        preset = {**FARM, "farm_alts_claim_normally": True}
        self.assertEqual([client_for(preset, i).farm_character_enabled for i in (1, 2, 3)], [True, False, False])

    def test_chosen_alt_farms_and_an_unchosen_first_account_does_not(self):
        preset = {**FARM, "farm_alts_claim_normally": True, "farm_accounts": [2]}
        self.assertEqual([client_for(preset, i).farm_character_enabled for i in (1, 2, 3)], [False, True, False])
        both = {**preset, "farm_accounts": [1, 3]}
        self.assertEqual([client_for(both, i).farm_character_enabled for i in (1, 2, 3)], [True, False, True])

    def test_an_account_that_does_not_farm_never_releases_before_rolling(self):
        preset = {"channel_id": 123, "farm_character_enabled": True, "farm_characters": ["Rem"],
                  "farm_alts_claim_normally": True}
        self.assertTrue(client_for(preset, 1).farm_forcedivorce_before_roll)
        self.assertFalse(client_for(preset, 2).farm_forcedivorce_before_roll)

    def test_empty_or_unusable_list_means_the_first_account(self):
        for value in ([], None, ["junk"], [0, -1]):
            preset = {**FARM, "farm_alts_claim_normally": True, "farm_accounts": value}
            self.assertTrue(client_for(preset, 1).farm_character_enabled, value)
            self.assertFalse(client_for(preset, 2).farm_character_enabled, value)
        self.assertEqual(normalize_farm_accounts([]), [1])
        self.assertEqual(normalize_farm_accounts(["2", 3, "main", "alt 3", 2]), [1, 2, 3, 4])
        self.assertTrue(account_farms(5, False, [1]))
        self.assertFalse(account_farms("x", True, [2]))  # an unknown position is the first account

    def test_effective_flag_keeps_the_stored_value_when_it_applies(self):
        self.assertIs(effective_farm_enabled({"farm_character_enabled": True}, 2), True)
        self.assertIs(effective_farm_enabled({}, 1), False)

    def test_single_token_config_is_the_first_account(self):
        client = SimpleNamespace(command_prefix="p", hourly_tu_refresh=False)
        configure_client(client, "test", {**FARM, "farm_alts_claim_normally": True}, **OPTIONS)
        self.assertEqual(client.account_index, 1)
        self.assertTrue(client.farm_character_enabled)


class FarmAccountsExpansionTests(unittest.TestCase):
    def test_prepare_active_presets_numbers_the_accounts(self):
        prepared = prepare_active_presets(["one", "many"], {"one": {"token": "t-one"},
                                                           "many": {"tokens": ["t-a", "t-b", "t-b", "t-c"]}})
        self.assertEqual([(name, data["_account_index"]) for name, data in prepared],
                         [("one", 1), ("many", 1), ("many #2", 2), ("many #3", 3)])

    def test_start_instances_from_preset_numbers_the_accounts(self):
        manager = RuntimeManager()
        with mock.patch.object(BotInstance, "start"):
            manager.start_instances_from_preset(
                preset_name="Many", preset_data={"channel_id": "1"}, credentials={"tokens": ["t-a", "t-b"]})
        self.assertEqual(sorted(i.preset_data["_account_index"] for i in manager._instances.values()), [1, 2])


class FarmAccountsValidationTests(unittest.TestCase):
    BASE = {
        "token": "secret", "prefix": "////////", "mudae_prefix": "$", "roll_command": "wa",
        "channel_id": "123", "claim_interval": 180, "roll_interval": 60,
        "max_dk_power": 100, "reactive_kakera_delay_range": [0.3, 1.0],
        "farm_character_enabled": True, "farm_characters": ["Rem"], "farm_forcedivorce_after_claim": True,
    }

    def errors(self, **extra):
        return [e for e in validate_preset(dict(self.BASE, **extra)) if "Accounts that farm" in e]

    def test_valid_lists_pass_and_empty_means_the_first_account(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(farm_alts_claim_normally=True, farm_accounts=[]), [])
        self.assertEqual(self.errors(farm_alts_claim_normally=True, farm_accounts=[1, 2]), [])
        self.assertEqual(self.errors(farm_alts_claim_normally=True, farm_accounts=["1", "2"]), [])  # Android chips
        self.assertEqual(self.errors(farm_alts_claim_normally=True, farm_accounts=["main", "alt 1"]), [])

    def test_bad_entries_are_reported(self):
        self.assertTrue(self.errors(farm_accounts=["Rem"]))
        self.assertTrue(self.errors(farm_accounts=[0]))
        self.assertTrue(self.errors(farm_accounts="1"))
        self.assertEqual(invalid_farm_accounts([1, True, "x"]), [True, "x"])

    def test_live_reload_validation_accepts_the_keys(self):
        preset = {"channel_id": "1234", "prefix": "!", "mudae_prefix": "$", "farm_alts_claim_normally": True,
                  "farm_accounts": [1, 2]}
        self.assertEqual(validate_live_preset(preset), [])


class FarmAccountsLiveReloadTests(unittest.TestCase):
    def test_new_keys_are_live_attributes(self):
        for name in ("farm_alts_claim_normally", "farm_accounts", "farm_character_enabled"):
            self.assertIn(name, LIVE_CONFIG_ATTRIBUTES)

    def test_live_reload_keeps_the_account_position_and_turns_farming_off_and_on(self):
        alt = client_for(FARM, 2)
        self.assertTrue(alt.farm_character_enabled)
        # A live reload gets the preset without its private keys (no _account_index).
        changed = apply_live_config(alt, clean_preset({**FARM, "farm_alts_claim_normally": True}), **OPTIONS)
        self.assertIn("farm_character_enabled", changed)
        self.assertFalse(alt.farm_character_enabled)
        self.assertEqual(alt.account_index, 2)
        apply_live_config(alt, {**FARM, "farm_alts_claim_normally": True, "farm_accounts": [1, 2]}, **OPTIONS)
        self.assertTrue(alt.farm_character_enabled)
        self.assertEqual(alt.farm_accounts, [1, 2])
        main = client_for(FARM, 1)
        apply_live_config(main, {**FARM, "farm_alts_claim_normally": True, "farm_accounts": [2]}, **OPTIONS)
        self.assertFalse(main.farm_character_enabled)


class FarmAccountsHookTests(unittest.TestCase):
    def test_every_farm_hook_goes_through_the_account_flag(self):
        source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"""preset_data(\.get\(|\[)["']farm_character_enabled""")
        # before-roll release, own-claim branch (also auto-divorce and $rt) and the peer-claim release
        self.assertIn("if (client.farm_character_enabled and client.farm_characters and client.claim_right_available", source)
        self.assertRegex(source, r"farm_character_claimed = \(\s*client\.farm_character_enabled\s*and is_farm_character_name")
        self.assertIn("or not client.farm_character_enabled", source)
        calls = len(re.findall(r"await execute_farm_forcedivorce\(|create_task\(execute_farm_forcedivorce\(", source))
        self.assertEqual(calls, 5, "a new $forcedivorce call site must be gated by client.farm_character_enabled")


class FarmAccountsSurfaceTests(unittest.TestCase):
    def test_editor_and_android_schema(self):
        source = (ROOT / "mudae_preset_editor.py").read_text(encoding="utf-8")
        self.assertIn('"farm_alts_claim_normally": False,', source)
        self.assertIn('"farm_accounts": [1],', source)
        self.assertIn('self.create_subframe(farm_sub, alts_normal_var, "farm_alts_claim_normally")', source)
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, str(ROOT / "android" / "generate_schema.py"), str(ROOT), out],
                           check=True, capture_output=True)
            with open(os.path.join(out, "android_schema.json"), encoding="utf-8") as handle:
                fields = json.load(handle)["fields"]
        switch = fields["farm_alts_claim_normally"]
        self.assertEqual((switch["type"], switch["default"], switch["label"]), ("boolean", False, "Alts claim normally"))
        accounts = fields["farm_accounts"]
        self.assertEqual((accounts["type"], accounts["default"], accounts["label"]), ("json", [1], "Accounts that farm"))
        for key in ("farm_alts_claim_normally", "farm_accounts"):
            self.assertEqual(fields[key]["section"], fields["farm_character_enabled"]["section"])

    def test_example_preset_carries_the_keys(self):
        data = json.loads((ROOT / "presets.example.json").read_text(encoding="utf-8"))
        preset = next(iter(v for v in data.values() if isinstance(v, dict) and "farm_character_enabled" in v))
        self.assertIs(preset["farm_alts_claim_normally"], False)
        self.assertEqual(preset["farm_accounts"], [1])

    def test_editor_saves_account_numbers_as_numbers(self):
        source = (ROOT / "mudae_preset_editor.py").read_text(encoding="utf-8")
        self.assertIn('data["farm_accounts"] = [int(item) if item.isdigit() else item for item in data["farm_accounts"]]',
                      source)


if __name__ == "__main__":
    unittest.main()
