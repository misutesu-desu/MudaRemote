import io
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from mudae_core import config as config_module
from mudae_core.bot_config import configure_client
from mudae_core.config import atomic_write_json, read_json_file, parse_dk_schedule_time, seconds_until_window_end, parse_inactive_hours, parse_scheduled_times, validate_preset


class ConfigTests(unittest.TestCase):
    def test_dk_schedule_time_validation_and_normalization(self):
        for value in ("", "  ", "00:00", "23:59", "21:00"):
            normalized, errors = parse_dk_schedule_time(value)
            self.assertEqual(normalized, value.strip())
            self.assertEqual(errors, [])
        for value in ("9:00", "24:00", "21:60", "21.00", "evening", None):
            with self.subTest(value=value):
                self.assertTrue(parse_dk_schedule_time(value)[1])
                self.assertTrue(any(
                    "dk_schedule_time" in error
                    for error in validate_preset({"dk_schedule_time": value}, require_runtime=False)
                ))

    def test_atomic_json_write_round_trips_unicode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "presets.json")
            atomic_write_json(path, {"Example": {"token": ""}})
            with open(path, "r", encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"Example": {"token": ""}})

    def test_schedule_and_inactive_hour_validation(self):
        values, errors = parse_scheduled_times("09:05, 23:59, 09:05")
        self.assertEqual(values, ["09:05", "23:59"])
        self.assertEqual(errors, [])
        _, errors = parse_scheduled_times("24:00")
        self.assertTrue(errors)

        values, errors = parse_inactive_hours("1-7, 23-6")
        self.assertEqual(values, [["01:00", "07:00"], ["23:00", "06:00"]])
        self.assertEqual(errors, [])
        values, errors = parse_inactive_hours("01:30-07:15")
        self.assertEqual(values, [["01:30", "07:15"]])
        self.assertEqual(errors, [])
        _, errors = parse_inactive_hours("7-7")
        self.assertTrue(errors)

    def test_schedule_and_sleep_times_accept_seconds(self):
        values, errors = parse_scheduled_times("12:00:30, 18:30")
        self.assertEqual(values, ["12:00:30", "18:30"])
        self.assertEqual(errors, [])
        _, errors = parse_scheduled_times("12:00:60")
        self.assertTrue(errors)
        values, errors = parse_inactive_hours("12:00:00-15:00:45")
        self.assertEqual(values, [["12:00:00", "15:00:45"]])
        self.assertEqual(errors, [])

    def test_sleep_times_saved_by_the_android_app_are_accepted(self):
        cases = (
            (["00:43-00:45"], [["00:43", "00:45"]]),
            (["1-7", "23:45:30-06:10"], [["01:00", "07:00"], ["23:45:30", "06:10"]]),
            # The Android list view turns a desktop [start, end] pair into JSON text.
            (['["01:30","07:15"]'], [["01:30", "07:15"]]),
            (["[1,7]"], [["01:00", "07:00"]]),
        )
        for saved, expected in cases:
            with self.subTest(saved=saved):
                self.assertEqual(parse_inactive_hours(saved), (expected, []))
                self.assertFalse(any(
                    "nactive" in error
                    for error in validate_preset({"inactive_hours": saved}, require_runtime=False)
                ))
                client = SimpleNamespace()
                configure_client(client, "Mobile", {"inactive_hours": saved}, bot_name="MudaRemote",
                                 claim_emojis=[], kakera_emojis=[], sphere_emojis=[], slash_available=True)
                self.assertEqual(client.inactive_hours, expected)
        for broken in (["00:43"], ["7-7"], ["[1,7"], ["[1,2,3]"], ["25:00-26:00"]):
            with self.subTest(broken=broken):
                self.assertTrue(parse_inactive_hours(broken)[1])

    def test_sleep_window_ends_on_the_exact_second(self):
        import datetime
        day = datetime.datetime(2026, 11, 22)
        self.assertIsNone(seconds_until_window_end("12:00:30", "15:00:00", day.replace(hour=12, second=29)))
        self.assertEqual(seconds_until_window_end("12:00:30", "15:00:00", day.replace(hour=12, second=30)), 3 * 3600 - 30)
        self.assertEqual(seconds_until_window_end("23:00", "01:00:15", day.replace(hour=23, minute=59, second=59)), 3616)
        self.assertEqual(seconds_until_window_end(1, 7, day.replace(hour=6, minute=59)), 60)
        self.assertIsNone(seconds_until_window_end("23:00", "01:00:15", day.replace(hour=1, second=15)))

    def test_preset_validation_reports_actionable_errors(self):
        preset = {
            "token": "", "prefix": "", "mudae_prefix": "$", "roll_command": "wa",
            "channel_id": "not-an-id", "claim_interval": 0, "roll_interval": 60,
            "max_dk_power": 100, "reactive_kakera_delay_range": [2, 1],
        }
        errors = validate_preset(preset)
        self.assertTrue(any("token" in error.lower() for error in errors))
        self.assertTrue(any("prefix" in error.lower() for error in errors))
        self.assertTrue(any("Channel ID" in error for error in errors))
        self.assertTrue(any("claim_interval" in error for error in errors))
        self.assertTrue(any("minimum" in error for error in errors))

    def test_editor_drafts_may_omit_runtime_credentials(self):
        draft = {
            "token": "", "prefix": "////////", "mudae_prefix": "$", "roll_command": "wa",
            "channel_id": "", "claim_interval": 180, "roll_interval": 60,
            "max_dk_power": 100, "reactive_kakera_delay_range": [0.3, 1.0],
        }
        self.assertEqual(validate_preset(draft, resolved_token=[], require_runtime=False), [])
        runtime_errors = validate_preset(draft, resolved_token=[], require_runtime=True)
        self.assertTrue(any("token" in error.lower() for error in runtime_errors))
        self.assertTrue(any("Channel ID" in error for error in runtime_errors))

        invalid_draft = dict(draft, webhook_url="http://example.com/hook")
        self.assertTrue(any(
            "Webhook URL" in error
            for error in validate_preset(invalid_draft, resolved_token=[], require_runtime=False)
        ))

    def test_webhook_and_expert_log_selectors_are_validated(self):
        preset = {
            "token": "secret", "prefix": "////////", "mudae_prefix": "$",
            "roll_command": "wa", "channel_id": "123", "claim_interval": 180,
            "roll_interval": 60, "max_dk_power": 100,
            "reactive_kakera_delay_range": [0.3, 1.0],
            "webhook_url": "https://discord.com/api/webhooks/123/secret",
            "webhook_log_types": ["ERROR", "KAKERA"],
            "debug_log_categories": ["claim", "sphere"],
        }
        self.assertEqual(validate_preset(preset), [])

        invalid = dict(
            preset,
            webhook_url="http://example.com/hook",
            webhook_log_types=["NOPE"],
            debug_log_categories=["unknown-category"],
        )
        errors = validate_preset(invalid)
        self.assertTrue(any("Webhook URL" in error for error in errors))
        self.assertTrue(any("log type" in error for error in errors))
        self.assertTrue(any("Expert Log" in error for error in errors))

    def test_farm_timing_requires_a_complete_farm_configuration(self):
        base = {
            "token": "secret", "prefix": "////////", "mudae_prefix": "$", "roll_command": "wa",
            "channel_id": "123", "claim_interval": 180, "roll_interval": 60,
            "max_dk_power": 100, "reactive_kakera_delay_range": [0.3, 1.0],
        }

        missing_character = dict(base, farm_character_enabled=True, farm_character="")
        self.assertTrue(any("Farm Character" in error for error in validate_preset(missing_character)))

        orphaned_timing = dict(base, farm_forcedivorce_after_claim=True)
        self.assertTrue(any("requires" in error for error in validate_preset(orphaned_timing)))

        orphaned_before_roll = dict(base, farm_forcedivorce_before_roll=True)
        self.assertTrue(any("Before Rolling requires" in error for error in validate_preset(orphaned_before_roll)))

        orphaned_other_claim = dict(base, farm_forcedivorce_after_other_claim=True)
        self.assertTrue(any("Another Account Claim requires" in error for error in validate_preset(orphaned_other_claim)))

        no_timing = dict(
            base,
            farm_character_enabled=True,
            farm_character="Rem",
            farm_forcedivorce_before_roll=False,
            farm_forcedivorce_after_claim=False,
            farm_forcedivorce_after_other_claim=False,
        )
        self.assertTrue(any("at least one" in error for error in validate_preset(no_timing)))

        legacy_pre_roll = dict(
            base,
            farm_character_enabled=True,
            farm_character="Rem",
        )
        self.assertEqual(validate_preset(legacy_pre_roll), [])

        shared_only = dict(
            base,
            farm_character_enabled=True,
            farm_character="Rem",
            farm_forcedivorce_before_roll=False,
            farm_forcedivorce_after_claim=False,
            farm_forcedivorce_after_other_claim=True,
        )
        self.assertEqual(validate_preset(shared_only), [])

        valid = dict(
            base,
            farm_character_enabled=True,
            farm_character="Rem",
            farm_forcedivorce_before_roll=True,
            farm_forcedivorce_after_claim=True,
            farm_forcedivorce_after_other_claim=True,
            forcedivorce_channel_id="456",
        )
        self.assertEqual(validate_preset(valid), [])

        invalid_forcedivorce_channel = dict(base, forcedivorce_channel_id="not-an-id")
        self.assertTrue(any(
            "Forcedivorce Channel ID" in error
            for error in validate_preset(invalid_forcedivorce_channel)
        ))

    def test_empty_paid_color_lists_allow_free_kakera_collection(self):
        base = {
            "token": "secret", "prefix": "////////", "mudae_prefix": "$",
            "roll_command": "wa", "channel_id": "123", "claim_interval": 180,
            "roll_interval": 60, "max_dk_power": 100,
            "reactive_kakera_delay_range": [0.3, 1.0],
        }

        empty_chaos = dict(base, only_chaos=True, chaos_emojis=[])
        self.assertEqual(validate_preset(empty_chaos), [])

        empty_general = dict(base, kakera_reaction_snipe_mode=True, kakera_emojis=[])
        self.assertEqual(validate_preset(empty_general), [])

        empty_mk = dict(base, mk_only=True, mk_kakera_emojis=[])
        self.assertEqual(validate_preset(empty_mk), [])

        # Old presets without the key (or with a populated list) stay valid.
        legacy_without_key = dict(base, mk_only=True)
        self.assertEqual(validate_preset(legacy_without_key), [])
        populated_mk = dict(base, mk_only=True, mk_kakera_emojis=["kakeraY"])
        self.assertEqual(validate_preset(populated_mk), [])

    def test_server_reset_minute_validation(self):
        base = {
            "token": "secret", "prefix": "////////", "mudae_prefix": "$",
            "roll_command": "wa", "channel_id": "123", "claim_interval": 180,
            "roll_interval": 60, "max_dk_power": 100,
            "reactive_kakera_delay_range": [0.3, 1.0],
        }
        self.assertEqual(validate_preset(dict(base, server_reset_minute=None)), [])
        self.assertEqual(validate_preset(dict(base, server_reset_minute=0)), [])
        self.assertEqual(validate_preset(dict(base, server_reset_minute=25)), [])
        self.assertEqual(validate_preset(dict(base, server_reset_minute=59)), [])

        invalid_negative = dict(base, server_reset_minute=-1)
        self.assertTrue(any("server_reset_minute" in err for err in validate_preset(invalid_negative)))
        invalid_too_high = dict(base, server_reset_minute=60)
        self.assertTrue(any("server_reset_minute" in err for err in validate_preset(invalid_too_high)))
        invalid_string = dict(base, server_reset_minute="abc")
        self.assertTrue(any("server_reset_minute" in err for err in validate_preset(invalid_string)))


class AtomicWriteRetryTests(unittest.TestCase):
    """A save must survive the moment another process holds presets.json open."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "presets.json")
        atomic_write_json(self.path, {"old": True})
        sleep = mock.patch.object(config_module, "_pause")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def leftover_temp_files(self):
        return [name for name in os.listdir(self.directory.name) if name.endswith(".tmp")]

    def test_short_lock_is_waited_out(self):
        real_replace = os.replace
        refusals = [PermissionError(5, "Access is denied")] * 2

        def replace(source, destination):
            if refusals:
                raise refusals.pop()
            real_replace(source, destination)

        with mock.patch.object(config_module.os, "replace", side_effect=replace):
            atomic_write_json(self.path, {"new": True})
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"new": True})
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.leftover_temp_files(), [])

    def test_lasting_lock_still_fails_and_keeps_the_old_file(self):
        with mock.patch.object(config_module.os, "replace", side_effect=PermissionError(5, "Access is denied")):
            with self.assertRaises(PermissionError):
                atomic_write_json(self.path, {"new": True})
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"old": True})
        self.assertEqual(self.sleep.call_count, config_module._REPLACE_ATTEMPTS - 1)
        self.assertEqual(self.leftover_temp_files(), [])

    def test_read_waits_out_a_refused_or_half_seen_file(self):
        real_open = open
        refusals = [PermissionError(13, "in use"), ValueError("half written")]

        def flaky_open(*args, **kwargs):
            if refusals:
                error = refusals.pop(0)
                if isinstance(error, ValueError):
                    return io.StringIO('{"old"')
                raise error
            return real_open(*args, **kwargs)

        with mock.patch("builtins.open", side_effect=flaky_open):
            self.assertEqual(read_json_file(self.path), {"old": True})
        self.assertEqual(self.sleep.call_count, 2)

    def test_read_of_a_broken_file_still_fails(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        with self.assertRaises(ValueError):
            read_json_file(self.path)
        self.assertEqual(self.sleep.call_count, config_module._READ_ATTEMPTS - 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows sharing lock")
    def test_reader_closing_mid_save_lets_the_save_through(self):
        reader = open(self.path, encoding="utf-8")
        self.sleep.side_effect = lambda _seconds: reader.close()
        try:
            atomic_write_json(self.path, {"new": True})
        finally:
            reader.close()
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"new": True})


if __name__ == "__main__":
    unittest.main()
