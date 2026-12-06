"""Discord usernames as account labels (mudae_core.account_names + the page bridge). Fakes only."""
import json
import os
import types
import unittest

from mudae_core import account_names
from mudae_core.account_state import STATE_FILE_NAME, AccountStateStore
from tests.test_ui_bridge import TOKEN_A, TOKEN_B, TOKEN_C, BridgeCase


class AccountNamesTests(unittest.TestCase):
    def test_fingerprint_is_short_and_never_the_token(self):
        fp = account_names.fingerprint(TOKEN_A)
        self.assertEqual(len(fp), 16)
        self.assertNotIn(fp, TOKEN_A)
        self.assertEqual(account_names.fingerprint(""), "")

    def test_clean_name(self):
        self.assertEqual(account_names.clean_name("  al\nice\x00 "), "al ice")
        self.assertEqual(len(account_names.clean_name("x" * 99)), account_names.MAX_NAME_LENGTH)

    def test_merge_keeps_names_of_current_tokens_only(self):
        data = {}
        found = {account_names.fingerprint(TOKEN_A): "alice", account_names.fingerprint(TOKEN_C): "gone"}
        self.assertTrue(account_names.merge_into(data, found, [TOKEN_A, TOKEN_B]))
        self.assertEqual(account_names.name_for(data, TOKEN_A), "alice")
        self.assertEqual(account_names.name_for(data, TOKEN_C), "")
        self.assertFalse(account_names.merge_into(data, found, [TOKEN_A, TOKEN_B]))
        self.assertTrue(account_names.merge_into(data, {}, [TOKEN_B]))  # token replaced: its name goes
        self.assertNotIn(account_names.PROFILE_KEY, data)


class BridgeNameTests(BridgeCase):
    def record(self, user_id, token, name):
        store = AccountStateStore(os.path.join(self.dir, STATE_FILE_NAME))
        user = types.SimpleNamespace(name=name, id=user_id)
        return account_names.record_login(store, str(user_id), token, user)

    def test_detected_username_becomes_the_account_label(self):
        self.assertTrue(self.record(101, TOKEN_A, "alice"))
        self.assertFalse(self.record(101, TOKEN_A, "alice"))  # unchanged: no write
        self.record(102, TOKEN_B, "bob")
        main = self.ok("profiles.list")[0]
        self.assertEqual(main["name"], "Main garden")  # the profile name the user typed is kept
        self.assertEqual([(a["label"], a["name"]) for a in main["accounts"]], [("alice", "alice"), ("bob", "bob")])
        stored = self.store.profiles["Main garden"][account_names.PROFILE_KEY]
        self.assertEqual(sorted(stored.values()), ["alice", "bob"])
        # Not a setting: never in the page's values, the export or a runtime copy.
        got = self.ok("profile.get", id="Main garden")
        self.assertNotIn(account_names.PROFILE_KEY, got["values"])
        self.assertNotIn(account_names.PROFILE_KEY, self.ok("profile.export", id="Main garden")["json"])
        self.assertNotIn(account_names.PROFILE_KEY, self.ok("presets.export_text")["text"])

    def test_replaced_token_loses_the_old_name_and_nothing_leaks(self):
        self.record(101, TOKEN_A, "alice")
        self.ok("profiles.list")
        self.ok("secrets.set", profile_id="Main garden", slot="main", token=TOKEN_C)
        main = self.ok("profiles.list")[0]
        self.assertEqual(main["accounts"][0]["label"], "…CCCC")
        self.assertNotIn("name", main["accounts"][0])
        with open(os.path.join(self.dir, STATE_FILE_NAME), encoding="utf-8") as handle:
            seen = self.everything_the_page_saw() + handle.read()
        for token in (TOKEN_A, TOKEN_B, TOKEN_C):
            self.assertNotIn(token, seen)


if __name__ == "__main__":
    unittest.main()
