"""A save must survive another program holding presets.json for a moment (Windows)."""

import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from mudae_core import config
from mudae_core.config import SaveBlockedError, atomic_write_json, read_json_file


def locked(winerror):
    error = PermissionError(13, "Access is denied")
    error.winerror = winerror
    return error


class FlakyReplace:
    """os.replace that fails ``failures`` times with the given winerror, then works."""

    def __init__(self, failures, winerror=5):
        self.failures = failures
        self.winerror = winerror
        self.calls = 0
        self.real = os.replace

    def __call__(self, source, destination):
        self.calls += 1
        if self.calls <= self.failures:
            raise locked(self.winerror)
        return self.real(source, destination)


class SaveRetryTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.target = os.path.join(self.folder.name, "presets.json")
        self.sleep = mock.patch.object(config.time, "sleep")
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def read(self):
        with open(self.target, encoding="utf-8") as handle:
            return json.load(handle)

    def test_retries_access_denied_and_sharing_violation_then_succeeds(self):
        for winerror in (5, 32):
            flaky = FlakyReplace(4, winerror)
            with mock.patch.object(config.os, "replace", flaky):
                atomic_write_json(self.target, {"Demo": {"min_kakera": winerror}})
            self.assertEqual(flaky.calls, 5)
            self.assertEqual(self.read(), {"Demo": {"min_kakera": winerror}})
            self.assertEqual(os.listdir(self.folder.name), ["presets.json"])

    def test_always_failing_replace_falls_back_to_in_place_write_with_backup(self):
        atomic_write_json(self.target, {"Demo": {"old": True}})
        with mock.patch.object(config.os, "replace", FlakyReplace(10 ** 6)):
            atomic_write_json(self.target, {"Demo": {"new": True}})
        self.assertEqual(self.read(), {"Demo": {"new": True}})
        with open(self.target + ".bak", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"Demo": {"old": True}})
        self.assertEqual(sorted(os.listdir(self.folder.name)), ["presets.json", "presets.json.bak"])

    def test_friendly_error_when_nothing_works_and_no_temp_file_is_left(self):
        atomic_write_json(self.target, {"Demo": {"old": True}})
        # Make only the in-place open fail.
        real_open = open

        def refuse_destination(path, *args, **kwargs):
            if path == self.target:
                raise locked(32)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(config.os, "replace", FlakyReplace(10 ** 6)), \
                mock.patch("builtins.open", side_effect=refuse_destination):
            with self.assertRaises(SaveBlockedError) as caught:
                atomic_write_json(self.target, {"Demo": {"new": True}})
        self.assertIn("presets.json is open in another program", str(caught.exception))
        self.assertNotIn("WinError", str(caught.exception))
        self.assertEqual(self.read(), {"Demo": {"old": True}})
        self.assertEqual(os.listdir(self.folder.name), ["presets.json"])

    def test_credential_store_is_saved_in_place_without_a_backup_or_temp_file(self):
        secrets_path = os.path.join(self.folder.name, "secrets.json")
        atomic_write_json(secrets_path, {"Demo": "old-value"}, keep_backup=False)
        with mock.patch.object(config.os, "replace", FlakyReplace(10 ** 6)):
            atomic_write_json(secrets_path, {"Demo": "new-value"}, keep_backup=False)
        with open(secrets_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"Demo": "new-value"})
        self.assertEqual(os.listdir(self.folder.name), ["secrets.json"])

    def test_credential_store_failure_leaves_no_temp_or_backup(self):
        secrets_path = os.path.join(self.folder.name, "secrets.json")
        atomic_write_json(secrets_path, {"Demo": "old-value"}, keep_backup=False)
        real_open = open

        def refuse(path, *args, **kwargs):
            if path == secrets_path:
                raise locked(32)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(config.os, "replace", FlakyReplace(10 ** 6)), \
                mock.patch("builtins.open", side_effect=refuse):
            with self.assertRaises(SaveBlockedError):
                atomic_write_json(secrets_path, {"Demo": "new-value"}, keep_backup=False)
        self.assertEqual(os.listdir(self.folder.name), ["secrets.json"])

    def test_secret_store_writes_do_not_keep_a_backup(self):
        import importlib
        secrets_module = importlib.import_module("mudae_core.secrets")  # other tests reload modules
        for name in ("termux_path", "path"):
            with mock.patch.object(secrets_module, "atomic_write_json") as writer, \
                    mock.patch.object(secrets_module.os, "chmod"):
                store = secrets_module.SecretStore.__new__(secrets_module.SecretStore)
                store.path = store.termux_path = os.path.join(self.folder.name, "s.json")
                store._load_dpapi_values = lambda: {}
                store._load_termux_values = lambda: {}
                store._dpapi_protect = lambda token: token
                if name == "path":
                    store._set_dpapi_secret("Demo", "value")
                else:
                    store._set_termux_secret("Demo", "value")
            self.assertIs(writer.call_args.kwargs.get("keep_backup"), False)

    def test_read_only_destination_is_cleared_and_replaced(self):
        atomic_write_json(self.target, {"Demo": {"old": True}})
        os.chmod(self.target, 0o444)
        real = os.replace
        calls = []

        def replace(source, destination):
            calls.append(destination)
            if len(calls) == 1:
                raise locked(5)
            return real(source, destination)

        with mock.patch.object(config.os, "replace", replace):
            atomic_write_json(self.target, {"Demo": {"new": True}})
        self.assertEqual(self.read(), {"Demo": {"new": True}})
        self.assertTrue(os.stat(self.target).st_mode & 0o200)
        self.assertEqual(os.listdir(self.folder.name), ["presets.json"])

    def test_other_errors_are_not_retried(self):
        replace = mock.Mock(side_effect=OSError(28, "No space left on device"))
        with mock.patch.object(config.os, "replace", replace):
            with self.assertRaises(OSError) as caught:
                atomic_write_json(self.target, {"a": 1})
        self.assertNotIsInstance(caught.exception, SaveBlockedError)
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(os.listdir(self.folder.name), [])

    def test_unserializable_data_writes_nothing(self):
        atomic_write_json(self.target, {"Demo": 1})
        with self.assertRaises(TypeError):
            atomic_write_json(self.target, {"Demo": object()})
        self.assertEqual(self.read(), {"Demo": 1})
        self.assertEqual(os.listdir(self.folder.name), ["presets.json"])

    def test_stale_temp_files_are_swept_once_per_folder(self):
        stale = os.path.join(self.folder.name, ".mudae-aaaaaaaaaaaa.tmp")
        fresh = os.path.join(self.folder.name, ".mudae-bbbbbbbbbbbb.tmp")
        for path in (stale, fresh):
            with open(path, "w") as handle:
                handle.write("{")
        old = os.path.getmtime(stale) - 2 * 86400
        os.utime(stale, (old, old))
        config._swept_directories.discard(os.path.abspath(self.folder.name))
        atomic_write_json(self.target, {"a": 1})
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(fresh))

    def test_reader_racing_a_writer_never_sees_invalid_json(self):
        atomic_write_json(self.target, {"Demo": {"n": 0}})
        stop = threading.Event()
        failures = []

        def read_loop():
            while not stop.is_set():
                try:
                    value = read_json_file(self.target)
                    if not isinstance(value, dict):
                        failures.append(value)
                except Exception as error:  # noqa: BLE001 - any failure is a test failure
                    failures.append(error)

        reader = threading.Thread(target=read_loop)
        reader.start()
        try:
            for number in range(60):
                atomic_write_json(self.target, {"Demo": {"n": number, "note": "x" * 2000}})
        finally:
            stop.set()
            reader.join()
        self.assertEqual(failures, [])

    def test_reader_retries_a_half_written_file(self):
        with open(self.target, "w", encoding="utf-8") as handle:
            handle.write('{"Demo": ')
        real_load = json.load
        calls = []

        def load(handle):
            calls.append(1)
            if len(calls) == 1:
                return real_load(handle)
            handle.close()
            return {"Demo": {"ok": True}}

        with mock.patch.object(config.json, "load", load):
            self.assertEqual(read_json_file(self.target), {"Demo": {"ok": True}})
        self.assertEqual(len(calls), 2)

    def test_missing_destination_that_is_refused_raises_and_never_falls_back(self):
        # The folder refuses the file (destination does not exist): not "in use", so nothing is written in place.
        for error, calls in ((PermissionError(13, "denied"), 1), (locked(5), 10)):
            replace = mock.Mock(side_effect=error)
            with mock.patch.object(config.os, "replace", replace):
                with self.assertRaises(PermissionError):
                    atomic_write_json(self.target, {"a": 1})
            self.assertEqual(replace.call_count, calls)
            self.assertFalse(os.path.exists(self.target))
            self.assertEqual(os.listdir(self.folder.name), [])

    def test_existing_destination_in_use_falls_back_only_for_sharing_errors(self):
        atomic_write_json(self.target, {"Demo": {"old": True}})
        with mock.patch.object(config.os, "replace", FlakyReplace(10 ** 6)):
            atomic_write_json(self.target, {"Demo": {"new": True}})
        self.assertEqual(self.read(), {"Demo": {"new": True}})
        # A plain errno-13 without a winerror is a sharing error only on Windows.
        plain = PermissionError(13, "denied")
        with mock.patch.object(config.os, "replace", mock.Mock(side_effect=plain)):
            if config._on_windows():
                atomic_write_json(self.target, {"Demo": {"again": True}})
                self.assertEqual(self.read(), {"Demo": {"again": True}})
            else:
                with self.assertRaises(PermissionError):
                    atomic_write_json(self.target, {"Demo": {"again": True}})
                self.assertEqual(self.read(), {"Demo": {"new": True}})
        self.assertEqual(sorted(os.listdir(self.folder.name)), ["presets.json", "presets.json.bak"])


class SaveRetryAsWindowsTest(SaveRetryTest):
    """The same tests with the Windows branch of the classifier forced on (so Linux CI runs it)."""

    on_windows = True

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "_on_windows", lambda: self.on_windows)
        patch.start()
        self.addCleanup(patch.stop)


class SaveRetryAsPosixTest(SaveRetryAsWindowsTest):
    on_windows = False


if __name__ == "__main__":
    unittest.main()
