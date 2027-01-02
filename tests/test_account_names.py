import json
import os
import tempfile
import types
import unittest
from unittest import mock

import mudae_bot
from mudae_core import account_names
from mudae_core.account_state import AccountStateStore
from mudae_core.bot_runtime import BotInstance, RuntimeManager
from mudae_core.runtime import prepare_active_presets
from tests.test_snipe_startup import _Bot

TOKEN_A = "token-A-aaaaaaaaaaaaaaaaaaaaaaaa"
TOKEN_B = "token-B-bbbbbbbbbbbbbbbbbbbbbbbb"


class AccountNamesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "account_state.json")
        self.store = AccountStateStore(self.path)

    def test_fingerprint_is_short_one_way_and_ignores_spaces(self):
        fp = account_names.fingerprint(TOKEN_A)
        self.assertEqual(len(fp), account_names.FINGERPRINT_LENGTH)
        self.assertNotIn(fp, TOKEN_A)
        self.assertEqual(account_names.fingerprint(" " + TOKEN_A + " "), fp)
        self.assertEqual(account_names.fingerprint(""), "")
        self.assertEqual(account_names.fingerprint(None), "")

    def test_clean_name_keeps_one_short_line(self):
        self.assertEqual(account_names.clean_name("  al\nice\x00 "), "al ice")
        self.assertEqual(len(account_names.clean_name("x" * 99)), account_names.MAX_NAME_LENGTH)

    def test_login_is_recorded_by_user_id_without_the_token(self):
        user = types.SimpleNamespace(id=11, name="alice")
        self.assertTrue(account_names.record_login(self.store, 11, TOKEN_A, user))
        self.assertFalse(account_names.record_login(self.store, 11, TOKEN_A, user))  # unchanged: no write
        with open(self.path, encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn(TOKEN_A, text)
        self.assertEqual(json.loads(text)["accounts"]["11"][account_names.STATE_SECTION],
                         {"name": "alice", "fp": account_names.fingerprint(TOKEN_A)})

    def test_nothing_is_recorded_without_a_name_token_or_store(self):
        user = types.SimpleNamespace(id=11, name="")
        self.assertFalse(account_names.record_login(self.store, 11, TOKEN_A, user))
        self.assertFalse(account_names.record_login(self.store, 11, "", types.SimpleNamespace(name="alice")))
        self.assertFalse(account_names.record_login(None, 11, TOKEN_A, types.SimpleNamespace(name="alice")))
        self.assertFalse(os.path.exists(self.path))

    def test_names_are_found_by_token_and_a_replaced_token_has_none(self):
        account_names.record_login(self.store, 11, TOKEN_A, types.SimpleNamespace(name="alice"))
        account_names.record_login(self.store, 12, TOKEN_B, types.SimpleNamespace(name="bob"))
        names = account_names.names_by_fingerprint(self.path)
        self.assertEqual(account_names.name_for(names, TOKEN_A), "alice")
        self.assertEqual(account_names.name_for(names, TOKEN_B), "bob")
        self.assertEqual(account_names.name_for(names, "a-new-token-cccccccccccccccc"), "")
        # The same account logs in with a new token: the old token no longer names it.
        account_names.record_login(self.store, 11, "a-new-token-cccccccccccccccc", types.SimpleNamespace(name="alice"))
        names = account_names.names_by_fingerprint(self.path)
        self.assertEqual(account_names.name_for(names, TOKEN_A), "")
        self.assertEqual(account_names.name_for(names, "a-new-token-cccccccccccccccc"), "alice")

    def test_unreadable_state_gives_no_names(self):
        self.assertEqual(account_names.names_by_fingerprint(os.path.join(self.directory.name, "missing.json")), {})
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("not json")
        self.assertEqual(account_names.names_by_fingerprint(self.path), {})

    def test_account_list_text_names_accounts_in_token_order(self):
        names = {account_names.fingerprint(TOKEN_B): "bob"}
        self.assertEqual(account_names.account_list_text(names, [TOKEN_A, TOKEN_B]),
                         "1 not signed in yet · 2 bob")
        self.assertEqual(account_names.account_list_text(names, TOKEN_B), "1 bob")
        self.assertEqual(account_names.account_list_text(names, []), "")

    def test_log_label_goes_after_a_leading_tag(self):
        self.assertEqual(account_names.named_message("alice", "Rolling"), "alice: Rolling")
        self.assertEqual(account_names.named_message("bob", "[CLAIM] Got it"), "[CLAIM] bob: Got it")
        self.assertEqual(account_names.named_message("", "Rolling"), "Rolling")

    def test_only_a_preset_with_several_tokens_labels_its_log(self):
        self.assertTrue(account_names.labels_logs({"_account_count": 2}))
        self.assertFalse(account_names.labels_logs({"_account_count": 1}))
        self.assertFalse(account_names.labels_logs({}))
        self.assertFalse(account_names.labels_logs({"_account_count": "x"}))


class ExpansionTests(unittest.TestCase):
    def test_prepare_active_presets_sets_the_account_count(self):
        prepared = prepare_active_presets(
            ["one", "many"],
            {"one": {"token": "t-one"}, "many": {"tokens": ["t-a", "t-b", "t-b", "t-c"]}},
        )
        self.assertEqual([(name, data["_account_count"]) for name, data in prepared],
                         [("one", 1), ("many", 3), ("many #2", 3), ("many #3", 3)])

    def test_start_instances_from_preset_sets_the_account_count(self):
        manager = RuntimeManager()
        with mock.patch.object(BotInstance, "start"):
            manager.start_instances_from_preset(
                preset_name="Many", preset_data={"channel_id": "1"}, credentials={"tokens": ["t-a", "t-b"]},
            )
        self.assertEqual(sorted(instance.preset_data["_account_count"] for instance in manager._instances.values()),
                         [2, 2])


class RunBotNameTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = AccountStateStore(os.path.join(self.directory.name, "account_state.json"))
        patcher = mock.patch.object(mudae_bot, "_get_account_state_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, **extra):
        lines = []
        client = _Bot()
        client.run = mock.Mock()
        client.close = mock.AsyncMock()
        mudae_bot._mobile_runtime_stop_event.clear()
        data = {"token": TOKEN_A, "channel_id": 1, "_runtime_mode": True, **extra}
        with mock.patch.object(mudae_bot.commands, "Bot", return_value=client):
            mudae_bot.run_bot("profile #2", data, log_function=lambda message, *_: lines.append(message))
        return client, lines

    def test_known_username_labels_every_line_of_a_multi_account_preset(self):
        account_names.record_login(self.store, 7001, TOKEN_A, types.SimpleNamespace(name="alice"))
        _client, lines = self.start(_account_count=2)
        self.assertTrue(lines)
        self.assertTrue(all(line.startswith("alice: ") for line in lines), lines)
        self.assertFalse(any(TOKEN_A in line for line in lines))

    def test_single_account_preset_lines_are_unchanged(self):
        account_names.record_login(self.store, 7001, TOKEN_A, types.SimpleNamespace(name="alice"))
        _client, lines = self.start()
        self.assertTrue(lines)
        self.assertFalse(any(line.startswith("alice: ") for line in lines), lines)

    async def test_login_records_the_username_and_labels_the_following_lines(self):
        client, lines = self.start(_account_count=2)
        self.assertFalse(any(line.startswith("snipe-only: ") for line in lines))
        await client.events["on_ready"]()
        names = account_names.names_by_fingerprint(self.store.path)
        self.assertEqual(account_names.name_for(names, TOKEN_A), "snipe-only")
        self.assertTrue(lines[-1].startswith("snipe-only: "), lines[-1])
        with open(self.store.path, encoding="utf-8") as handle:
            self.assertNotIn(TOKEN_A, handle.read())


class EditorNamesTests(unittest.TestCase):
    def test_editor_lists_the_accounts_by_username(self):
        import mudae_preset_editor
        with tempfile.TemporaryDirectory() as directory:
            store = AccountStateStore(os.path.join(directory, "account_state.json"))
            account_names.record_login(store, 11, TOKEN_A, types.SimpleNamespace(name="alice"))
            editor = mudae_preset_editor.PresetEditor.__new__(mudae_preset_editor.PresetEditor)
            with mock.patch.object(mudae_preset_editor, "default_state_path", return_value=store.path):
                self.assertEqual(editor._account_names_text([TOKEN_A, TOKEN_B]),
                                 "Accounts: 1 alice · 2 not signed in yet")
                self.assertEqual(editor._account_names_text([]), "")
                label = mock.Mock()
                editor.account_names_label = label
                editor._show_account_names([TOKEN_A])
                label.configure.assert_called_once_with(text="Accounts: 1 alice")


if __name__ == "__main__":
    unittest.main()
