"""Every preset, and its tokens, in a file of its own."""

import json
import os
import tempfile
import unittest
from unittest import mock

from mudae_core import preset_files
from mudae_core.config import atomic_write_json, load_json
from mudae_core.preset_files import PresetFiles, file_stem, secret_files
from mudae_core.secrets import SecretStore


class PresetFilesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = directory.name
        self.folder = os.path.join(self.base, "presets")
        self.old = os.path.join(self.base, "presets.json")

    def names(self):
        return sorted(name for name in os.listdir(self.folder) if name.endswith(".json") and name[0] != ".")

    def saved(self, name):
        return load_json(os.path.join(self.folder, name + ".json"))

    def test_the_old_file_is_split_once_and_never_touched(self):
        atomic_write_json(self.old, {"Remote2": {"min_kakera": 2}, "Remote1": {"wishlist": ["Rem", "レム"]}})
        with open(self.old, "rb") as handle:
            before = handle.read()
        files = PresetFiles(self.base)
        presets = files.load()
        self.assertEqual(presets, {"Remote1": {"wishlist": ["Rem", "レム"]}, "Remote2": {"min_kakera": 2}})
        self.assertEqual(self.names(), ["Remote1.json", "Remote2.json"])
        self.assertEqual(self.saved("Remote1"), {"wishlist": ["Rem", "レム"]})
        # A preset that is deleted or edited here does not come back from the old file.
        del presets["Remote2"]
        presets["Remote1"]["wishlist"] = []
        files.save(presets)
        self.assertEqual(PresetFiles(self.base).load(), {"Remote1": {"wishlist": []}})
        with open(self.old, "rb") as handle:
            self.assertEqual(handle.read(), before)

    def test_a_preset_added_to_the_old_file_later_is_taken_over(self):
        atomic_write_json(self.old, {"Main": {"min_kakera": 1}})
        PresetFiles(self.base).load()
        atomic_write_json(self.old, {"Main": {"min_kakera": 9}, "New": {}})
        self.assertEqual(PresetFiles(self.base).load(), {"Main": {"min_kakera": 1}, "New": {}})

    def test_presets_keep_the_order_they_were_made_in(self):
        atomic_write_json(self.old, {"TSQ": {}, "Priv": {}, "Alt": {}})
        files = PresetFiles(self.base)
        presets = files.load()
        self.assertEqual(list(presets), ["TSQ", "Priv", "Alt"])
        presets["Copy"] = {}
        del presets["Priv"]
        files.save(presets)
        atomic_write_json(os.path.join(self.folder, "Added by hand.json"), {})
        self.assertEqual(list(PresetFiles(self.base).load()), ["TSQ", "Alt", "Copy", "Added by hand"])
        # Made again after it was deleted: it is the newest one now.
        files = PresetFiles(self.base)
        presets = files.load()
        presets["Priv"] = {"n": 2}
        files.save(presets)
        self.assertEqual(list(PresetFiles(self.base).load()), ["TSQ", "Alt", "Copy", "Added by hand", "Priv"])

    def test_a_damaged_order_does_not_keep_presets_from_loading(self):
        PresetFiles(self.base).save({"Two": {}, "One": {}})
        with open(os.path.join(self.folder, preset_files.KNOWN_FILE), "w", encoding="utf-8") as handle:
            handle.write("{ broken")
        files = PresetFiles(self.base)
        with mock.patch("mudae_core.config._pause"):
            presets = files.load()
            self.assertEqual(presets, {"One": {}, "Two": {}})
            presets["Two"]["a"] = 1
            files.save(presets)
        self.assertEqual(list(PresetFiles(self.base).load()), ["One", "Two"])

    def test_only_the_changed_preset_is_written(self):
        files = PresetFiles(self.base)
        presets = {"One": {"a": 1}, "Two": {"a": 1}}
        files.save(presets)
        presets["Two"]["a"] = 2
        with mock.patch.object(preset_files, "atomic_write_json", wraps=atomic_write_json) as write:
            files.save(presets)
        self.assertEqual([os.path.basename(call.args[0]) for call in write.call_args_list], ["Two.json"])

    def test_every_name_gets_a_file_that_windows_accepts(self):
        names = ["Main", "main", "MAIN", "mAin", "a/b", "50%", "50%25", "CON", "nul.x", ".hidden", "dot.", "end ", "a:b?*", "レム 𠮷"]
        presets = {name: {"n": index} for index, name in enumerate(names)}
        PresetFiles(self.base).save(presets)
        self.assertEqual(PresetFiles(self.base).load(), presets)
        self.assertEqual(len(self.names()), len(names))
        self.assertEqual((file_stem("Main"), file_stem("レム 𠮷"), file_stem("a/b")), ("Main", "レム 𠮷", "a%2Fb"))
        for name in names:
            self.assertEqual(PresetFiles(self.base).read(name), presets[name])
        self.assertIsNone(PresetFiles(self.base).read("missing"))

    def test_a_damaged_preset_leaves_the_others_and_its_own_file_alone(self):
        PresetFiles(self.base).save({"Good": {}, "Bad": {}})
        bad = os.path.join(self.folder, "Bad.json")
        with open(bad, "w", encoding="utf-8") as handle:
            handle.write("{ broken")
        files = PresetFiles(self.base)
        with mock.patch("mudae_core.config._pause"):
            presets = files.load()
        self.assertEqual(presets, {"Good": {}})
        self.assertEqual(len(files.problems), 1)
        self.assertIn("Bad.json", files.problems[0])
        presets["Good"] = {"a": 1}
        files.save(presets)
        presets["Bad"] = {}
        with self.assertRaises(FileExistsError):
            files.save(presets)
        with open(bad, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{ broken")

    def test_a_failed_save_puts_back_what_was_written(self):
        files = PresetFiles(self.base)
        files.save({"A": {"v": 1}, "B": {"v": 1}, "C": {"v": 1}})
        real = files.write

        def write(name, value):
            if name == "B" and value["v"] == 2:
                raise PermissionError(13, "denied")
            real(name, value)

        with mock.patch.object(files, "write", side_effect=write), self.assertRaises(PermissionError):
            files.save({"0": {"v": 2}, "A": {"v": 2}, "B": {"v": 2}})
        self.assertEqual(PresetFiles(self.base).load(), {"A": {"v": 1}, "B": {"v": 1}, "C": {"v": 1}})

    def test_old_presets_still_load_from_a_folder_that_cannot_be_written(self):
        atomic_write_json(self.old, {"Main": {"min_kakera": 5}})
        files = PresetFiles(self.base)
        with mock.patch.object(preset_files, "atomic_write_json", side_effect=PermissionError(13, "denied")):
            presets = files.load()
            self.assertEqual(presets, {"Main": {"min_kakera": 5}})
            self.assertEqual(files.read("Main"), {"min_kakera": 5})
            presets["Main"]["min_kakera"] = 6
            with self.assertRaises(PermissionError):
                files.save(presets)
        files.save(presets)
        self.assertEqual(self.saved("Main"), {"min_kakera": 6})

    def test_old_tokens_are_split_as_they_are(self):
        old = os.path.join(self.base, ".mudae-secrets.json")
        atomic_write_json(old, {"Main": "blob-1", "Alt": "blob-2"})
        secrets = secret_files(self.base)
        self.assertEqual(secrets.read("Main"), {"token": "blob-1"})
        secrets.import_legacy()
        folder = os.path.join(self.folder, "secrets")
        self.assertEqual(load_json(os.path.join(folder, "Main.json")), {"token": "blob-1"})
        secrets.remove("Main")
        secrets.import_legacy()
        self.assertIsNone(secrets.read("Main"))
        self.assertEqual(secrets.read("Alt"), {"token": "blob-2"})
        self.assertEqual(load_json(old), {"Main": "blob-1", "Alt": "blob-2"})
        self.assertEqual(PresetFiles(self.base).load(), {})  # the secrets folder is not a preset

    @unittest.skipUnless(os.name == "nt", "Windows encrypts the tokens")
    @mock.patch.dict(os.environ, {"TERMUX_VERSION": "", "PREFIX": ""})  # The Android tests leave them set.
    def test_windows_tokens_round_trip_in_their_own_file(self):
        old = {"Main": SecretStore._dpapi_protect(json.dumps(["first", "second"]))}
        atomic_write_json(os.path.join(self.base, ".mudae-secrets.json"), old)
        store = SecretStore(self.base)
        self.assertEqual(store.get_tokens("Main"), ["first", "second"])
        store.set_token("Other", "invented-token")
        self.assertEqual(sorted(name for name in os.listdir(os.path.join(self.folder, "secrets")) if name[0] != "."),
                         ["Main.json", "Other.json"])
        with open(os.path.join(self.folder, "secrets", "Other.json"), encoding="utf-8") as handle:
            self.assertNotIn("invented-token", handle.read())
        self.assertEqual(SecretStore(self.base).get_token("Other"), "invented-token")
        store.delete_token("Main")
        self.assertEqual(SecretStore(self.base).get_tokens("Main"), [])


if __name__ == "__main__":
    unittest.main()
