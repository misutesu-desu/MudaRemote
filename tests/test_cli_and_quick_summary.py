import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import mudae_preset_editor
from mudae_preset_editor import (
    PresetEditor,
    _pause_before_exit,
    build_recommended_preset,
    list_presets_cli,
    validate_presets_cli,
)


class _FakeSecretStore:
    def __init__(self, tokens_by_preset=None):
        self._tokens = dict(tokens_by_preset or {})

    def get_tokens(self, preset_name, legacy=None):
        if preset_name in self._tokens:
            return list(self._tokens[preset_name])
        if isinstance(legacy, list):
            return [t for t in legacy if t]
        return [legacy] if legacy else []


class CliAndQuickSummaryTests(unittest.TestCase):
    def test_list_presets_cli_prints_summary_without_exposing_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "presets.json")
            preset = build_recommended_preset()
            preset["channel_id"] = 123456789012345678
            preset["roll_command"] = "ha"
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"Main": preset}, handle)

            secret = "SUPER_SECRET_DISCORD_TOKEN_VALUE"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = list_presets_cli(presets_file=path, secret_store=_FakeSecretStore({"Main": [secret]}))
            output = buf.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("Main", output)
            self.assertIn("channel=123456789012345678", output)
            self.assertIn("pool=ha", output)
            self.assertIn("1 token(s)", output)
            self.assertNotIn(secret, output)

    def test_validate_presets_cli_reports_valid_and_invalid_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "presets.json")
            valid = build_recommended_preset()
            valid["channel_id"] = 123456789012345678
            broken = build_recommended_preset()
            broken["channel_id"] = "not-a-channel"
            broken["min_kakera"] = -5
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"Good": valid, "Broken": broken}, handle)

            store = _FakeSecretStore({"Good": ["tok-1"], "Broken": ["tok-2"]})

            ok_buf = io.StringIO()
            with redirect_stdout(ok_buf):
                rc_ok = validate_presets_cli(preset_names=["Good"], presets_file=path, secret_store=store)
            self.assertEqual(rc_ok, 0)
            self.assertIn("[OK]   Good", ok_buf.getvalue())

            fail_buf = io.StringIO()
            with redirect_stdout(fail_buf):
                rc_fail = validate_presets_cli(presets_file=path, secret_store=store)
            self.assertEqual(rc_fail, 1)
            self.assertIn("[FAIL] Broken:", fail_buf.getvalue())
            self.assertIn("Channel ID", fail_buf.getvalue())
            self.assertIn("min_kakera", fail_buf.getvalue())

    def test_run_headless_skips_invalid_preset_before_starting_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "presets.json")
            broken = build_recommended_preset()
            broken["channel_id"] = "invalid-id"
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"Broken": broken}, handle)

            buf = io.StringIO()
            with mock.patch.object(mudae_preset_editor, "PRESETS_FILE", path), \
                 mock.patch.object(mudae_preset_editor, "SecretStore", return_value=_FakeSecretStore({"Broken": ["tok"]})), \
                 mock.patch("mudae_bot.start_preset_thread") as mock_start, \
                 redirect_stdout(buf):
                with self.assertRaises(SystemExit) as ctx:
                    mudae_preset_editor.run_headless(["Broken"])
            self.assertEqual(ctx.exception.code, 1)
            mock_start.assert_not_called()
            self.assertIn("configuration error(s)", buf.getvalue())
            self.assertIn("Channel ID", buf.getvalue())

    def test_pause_before_exit_skips_input_when_stdin_is_not_a_tty(self):
        fake_stdin = SimpleNamespace(isatty=lambda: False)
        with mock.patch.object(mudae_preset_editor.sys, "stdin", fake_stdin), \
             mock.patch("builtins.input") as mock_input:
            _pause_before_exit()
        mock_input.assert_not_called()

    def test_quick_summary_surfaces_active_advanced_claim_rules(self):
        saved = build_recommended_preset()
        saved["max_claim_rank"] = 500
        saved["claim_rounds_thresholds"] = [{"round": 3, "min_kakera": 50}]
        saved["snipe_ignore_min_kakera_reset"] = True

        summary_holder = SimpleNamespace(value="")
        summary_holder.set = lambda v: setattr(summary_holder, "value", v)

        quick_values = {
            "channel_id": "123456789",
            "roll_command": "wa",
            "min_kakera": "300",
            "rolling": True,
            "use_slash_rolls": True,
            "reactive_snipe_on_own_rolls": True,
            "kakera_reaction_snipe_mode": False,
            "snipe_mode": False,
            "wishlist": "",
            "series_wishlist": "",
        }
        editor = SimpleNamespace(
            current_preset="Main",
            presets={"Main": saved},
            quick_widgets={"channel_id": object()},
            quick_summary_var=summary_holder,
            _quick_value=lambda key, default="": quick_values.get(key, default),
            _quick_token_values=lambda: ["token"],
            _describe_advanced_claim_rules=PresetEditor._describe_advanced_claim_rules,
        )
        PresetEditor.update_quick_summary(editor)
        self.assertIn("Active Advanced claim rules:", summary_holder.value)
        self.assertIn("Max Claim Rank <= 500", summary_holder.value)
        self.assertIn("1 dynamic round override(s)", summary_holder.value)
        self.assertIn("Ignore Min Kakera near reset", summary_holder.value)


if __name__ == "__main__":
    unittest.main()
