import os
import shutil
import tempfile
import unittest
from unittest import mock

import mudae_bot


class PresetLogFileTests(unittest.TestCase):
    def setUp(self):
        self.app_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.app_dir, ignore_errors=True)
        patches = (
            mock.patch.object(mudae_bot, "get_base_path", return_value=self.app_dir),
            mock.patch.object(mudae_bot.BotLogger, "_session_log_paths", {}),
            mock.patch.object(mudae_bot.BotLogger, "_known_secrets", set()),
            mock.patch("builtins.print"),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _log_files(self):
        return sorted(os.listdir(os.path.join(self.app_dir, "logs")))

    def _read(self, name):
        with open(os.path.join(self.app_dir, "logs", name), encoding="utf-8") as handle:
            return handle.read()

    def test_each_preset_writes_its_own_dated_file_in_the_logs_folder(self):
        mudae_bot.BotLogger.log("first line", "Remote1", "INFO")
        mudae_bot.BotLogger.log("second line", "Remote1", "INFO")
        mudae_bot.BotLogger.log("other preset", "Alt", "INFO")

        files = self._log_files()
        self.assertEqual(len(files), 2)
        remote = next(name for name in files if name.startswith("Remote1-"))
        alt = next(name for name in files if name.startswith("Alt-"))
        self.assertRegex(remote, r"^Remote1-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_log\.txt$")
        self.assertIn("first line", self._read(remote))
        self.assertIn("second line", self._read(remote))
        self.assertNotIn("other preset", self._read(remote))
        self.assertIn("other preset", self._read(alt))
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "logs.txt")))

    def test_preset_names_that_are_not_valid_file_names_are_cleaned(self):
        mudae_bot.BotLogger.log("line", 'main: alt/2?', "INFO")

        self.assertRegex(self._log_files()[0], r"^main_ alt_2_-\d{4}-")

    def test_large_log_is_not_rotated_or_trimmed(self):
        mudae_bot.BotLogger.log("start", "Remote1", "INFO")
        path = os.path.join(self.app_dir, "logs", self._log_files()[0])
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("x" * (6 * 1024 * 1024))

        mudae_bot.BotLogger.log("after six megabytes", "Remote1", "INFO")

        self.assertEqual(len(self._log_files()), 1)
        content = self._read(self._log_files()[0])
        self.assertIn("start", content)
        self.assertIn("after six megabytes", content)


if __name__ == "__main__":
    unittest.main()

    def test_short_registered_token_does_not_erase_ordinary_words(self):
        mudae_bot.BotLogger.register_secrets("second", "first", "short")
        self.assertEqual(mudae_bot.BotLogger._known_secrets, set())
        mudae_bot.BotLogger.log("second line", "Remote1", "INFO")
        remote = next(name for name in self._log_files() if name.startswith("Remote1-"))
        self.assertIn(" | second line\n", self._read(remote))
        self.assertNotIn("[token removed]", self._read(remote))

    def test_long_registered_secret_is_removed_and_reset_forgets_it(self):
        secret = "".join(("qx", "9")) * 12  # assembled at run time
        mudae_bot.BotLogger.register_secrets(secret)
        mudae_bot.BotLogger.log("value " + secret + " here", "Remote1", "INFO")
        remote = next(name for name in self._log_files() if name.startswith("Remote1-"))
        self.assertNotIn(secret, self._read(remote))
        self.assertIn("[token removed]", self._read(remote))
        mudae_bot.BotLogger.reset_secrets()
        self.assertEqual(mudae_bot.BotLogger._known_secrets, set())
