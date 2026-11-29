import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import mudae_bot
from mudae_core.account_state import AccountStateStore, default_state_path


class AccountStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base_dir = Path(directory.name)
        self.path = self.base_dir / "account_state.json"
        self.store = AccountStateStore(self.path)
        self.user_id = "123456789012345678"

    def test_put_get_and_reload_round_trip(self):
        value = {"steps": ["first"]}
        self.store.put(int(self.user_id), "setup", value)
        value["steps"].append("caller edit")
        result = self.store.get(self.user_id, "setup")
        self.assertEqual(result, {"steps": ["first"]})
        result["steps"].append("reader edit")
        self.assertEqual(self.store.get(self.user_id, "setup"), {"steps": ["first"]})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {
            "version": 1, "accounts": {self.user_id: {"setup": {"steps": ["first"]}}},
        })

        other = AccountStateStore(self.path)
        self.assertEqual(other.get(self.user_id, "setup"), {"steps": ["first"]})
        other.put(self.user_id, "setup", {"steps": ["second"]})
        self.assertEqual(self.store.get(self.user_id, "setup"), {"steps": ["first"]})
        self.store.reload()
        self.assertEqual(self.store.get(self.user_id, "setup"), {"steps": ["second"]})

    def test_missing_or_corrupt_file_starts_empty(self):
        self.assertIsNone(self.store.get(self.user_id, "setup"))
        self.path.write_text("{ broken JSON", encoding="utf-8")
        store = AccountStateStore(self.path)
        self.assertIsNone(store.get(self.user_id, "setup"))
        store.put(self.user_id, "setup", False)
        self.assertIs(AccountStateStore(self.path).get(self.user_id, "setup"), False)

    def test_put_none_removes_only_the_named_section(self):
        self.store.put(self.user_id, "setup", True)
        self.store.put(self.user_id, "other", 0)
        self.store.put(self.user_id, "setup", None)
        self.store.reload()
        self.assertIsNone(self.store.get(self.user_id, "setup"))
        self.assertEqual(self.store.get(self.user_id, "other"), 0)
        self.store.put(self.user_id, "other", None)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"version": 1, "accounts": {}})

    def test_runtime_home_overrides_base_dir(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("MUDAREMOTE_RUNTIME_HOME", None)
            self.assertEqual(default_state_path(self.base_dir), str(self.path))
            runtime_home = self.base_dir / "runtime"
            os.environ["MUDAREMOTE_RUNTIME_HOME"] = str(runtime_home)
            self.assertEqual(default_state_path(self.base_dir), str(runtime_home / self.path.name))

    def test_bot_store_is_created_once_without_accessing_the_file(self):
        with mock.patch.dict(os.environ, {"MUDAREMOTE_RUNTIME_HOME": str(self.base_dir)}), \
                mock.patch.object(mudae_bot, "_account_state_store", None):
            store = mudae_bot._get_account_state_store()
            self.assertIsInstance(store, AccountStateStore)
            self.assertIs(store, mudae_bot._get_account_state_store())
            self.assertEqual(store.path, str(self.path))
            self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
