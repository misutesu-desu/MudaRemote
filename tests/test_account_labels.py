import asyncio
import os
import tempfile
import threading
import unittest
from unittest import mock

import mudae_bot
from mudae_core.account_roles import account_label, account_label_for, labelled_message
from mudae_core.bot_runtime import BotInstance, RuntimeManager
from mudae_core.runtime import prepare_active_presets
from tests.test_kakera_snipe_ownership import _create_test_client


class LabelTests(unittest.TestCase):
    def test_label_names_main_and_alts_of_a_profile_with_several_accounts(self):
        self.assertEqual(account_label(1, 3), "main")
        self.assertEqual(account_label(2, 3), "alt 1")
        self.assertEqual(account_label(3, 3), "alt 2")

    def test_single_account_has_no_label(self):
        self.assertEqual(account_label(1, 1), "")
        self.assertEqual(account_label(), "")
        self.assertEqual(account_label_for({}), "")
        self.assertEqual(account_label_for(None), "")

    def test_bad_values_fall_back_to_a_single_account(self):
        self.assertEqual(account_label("x", None), "")
        self.assertEqual(account_label(0, -4), "")
        self.assertEqual(account_label_for({"_account_index": "2", "_account_count": "2"}), "alt 1")

    def test_label_goes_after_a_leading_tag(self):
        self.assertEqual(labelled_message("alt 1", "Rolling"), "alt 1: Rolling")
        self.assertEqual(labelled_message("main", "[CLAIM] Got it"), "[CLAIM] main: Got it")
        self.assertEqual(labelled_message("", "Rolling"), "Rolling")


class ExpansionTests(unittest.TestCase):
    def test_prepare_active_presets_sets_index_and_count(self):
        prepared = prepare_active_presets(
            ["one", "many"],
            {"one": {"token": "t-one"}, "many": {"tokens": ["t-a", "t-b", "t-b", "t-c"]}},
        )
        self.assertEqual(
            [(name, data["_account_index"], data["_account_count"]) for name, data in prepared],
            [("one", 1, 1), ("many", 1, 3), ("many #2", 2, 3), ("many #3", 3, 3)],
        )

    def test_start_instances_from_preset_sets_index_and_count(self):
        manager = RuntimeManager()
        with mock.patch.object(BotInstance, "start"):
            ids = manager.start_instances_from_preset(
                preset_name="Many", preset_data={"channel_id": "1"}, credentials={"tokens": ["t-a", "t-b"]},
            )
        data = [manager._instances[instance_id].preset_data for instance_id in ids]
        self.assertEqual([(d["_account_index"], d["_account_count"]) for d in data], [(1, 2), (2, 2)])


class LoggerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        patches = (
            mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": directory.name}),
            mock.patch.multiple(
                mudae_bot, _account_state_store=None, _global_paused=False, _active_clients=[],
                _mobile_runtime_stop_event=threading.Event(),
            ),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        log = mock.patch.object(mudae_bot.BotLogger, "log")
        self.log = log.start()
        self.addCleanup(log.stop)

    def messages_for(self, **options):
        bot, _channel = _create_test_client(**options)
        self.log.reset_mock()
        asyncio.run(bot.events["on_command_error"](None, RuntimeError("boom")))
        return [call.args[0] for call in self.log.call_args_list]

    def test_accounts_of_a_profile_with_several_tokens_are_labelled(self):
        self.assertEqual(
            self.messages_for(_account_index=1, _account_count=2), ["main: Control command failed: boom"])
        self.assertEqual(
            self.messages_for(_account_index=2, _account_count=2), ["alt 1: Control command failed: boom"])

    def test_single_account_logs_as_before(self):
        self.assertEqual(self.messages_for(), ["Control command failed: boom"])
        self.assertEqual(
            self.messages_for(_account_index=1, _account_count=1), ["Control command failed: boom"])


if __name__ == "__main__":
    unittest.main()
