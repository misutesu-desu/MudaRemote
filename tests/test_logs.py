import datetime
import os
import tempfile
import unittest

from mudae_core import logs

WHEN = datetime.datetime(2026, 1, 2, 3, 4, 5)
# Made-up value in the shape of a token, assembled at run time so no token-shaped literal sits in the file.
FAKE_TOKEN = ".".join(("M" + "a" * 23, "b" * 6, "c" * 27))


class LineShapeTests(unittest.TestCase):
    def test_line_has_five_fields(self):
        line = logs.build_line(WHEN, "Garden", "CLAIM", "Claimed Alice")
        self.assertEqual(line, "2026-01-02 03:04:05 | Garden | INFO | claim | Claimed Alice")

    def test_second_account_keeps_its_number(self):
        line = logs.build_line(WHEN, "Garden #2", "ERROR", "Login failed")
        entry = logs.parse_line(line)
        self.assertEqual((entry.profile, entry.account, entry.level), ("Garden #2", 2, "ERROR"))

    def test_message_cannot_break_the_shape(self):
        line = logs.build_line(WHEN, "a|b", "INFO", "one | two\nthree")
        self.assertEqual(len(line.split(" | ")), 5)
        self.assertNotIn("\n", line)

    def test_levels(self):
        self.assertEqual([logs.level_of(v) for v in ("CLAIM", "WARNING", "CRITICAL", "debug", "CHECK")],
                         ["INFO", "WARN", "ERROR", "DEBUG", "INFO"])


class ParseTests(unittest.TestCase):
    def test_new_shape_round_trips(self):
        entry = logs.parse_line(logs.build_line(WHEN, "Garden", "INFO", "Rolling with $wa"))
        self.assertEqual((entry.stamp, entry.profile, entry.level, entry.feature),
                         ("2026-01-02 03:04:05", "Garden", "INFO", "roll"))

    def test_old_shape_still_parses(self):
        old = "[2026-01-02 03:04:05] [Garden      ] 💖 [CLAIM]   Claimed Alice"
        entry = logs.parse_line(old)
        self.assertEqual((entry.profile, entry.level, entry.feature, entry.message),
                         ("Garden", "INFO", "claim", "Claimed Alice"))

    def test_old_shape_with_colors(self):
        old = "\x1b[91m[2026-01-02 03:04:05] [Garden      ] ❌ [ERROR]   Boom\x1b[0m"
        self.assertEqual(logs.parse_line(old).level, "ERROR")

    def test_other_text_is_not_a_line(self):
        self.assertIsNone(logs.parse_line("Traceback (most recent call last):"))


class ClassifierTests(unittest.TestCase):
    TABLE = (
        ("Fast setup finished", "INFO", "fast_setup"),
        ("Key limit reached, pausing", "INFO", "key_limit"),
        ("Sniped Alice in 0.4s", "CLAIM", "snipe.character"),
        ("Sent $dk", "INFO", "kakera.power"),
        ("Reacted to kakera", "KAKERA", "kakera.react"),
        ("Collected a chest with $oc", "INFO", "spheres.oc"),
        ("Perk 10 upgrade started", "INFO", "perk10"),
        ("Gateway connection lost", "WARN", "connection"),
        ("Something unrelated", "INFO", "runtime"),
    )

    def test_table(self):
        for message, kind, expected in self.TABLE:
            with self.subTest(message=message):
                self.assertEqual(logs.classify_feature(message, kind), expected)

    def test_every_result_is_a_known_feature(self):
        for message, kind, _ in self.TABLE:
            self.assertIn(logs.classify_feature(message, kind), logs.FEATURES)

    def test_updater_profile(self):
        self.assertEqual(logs.classify_feature("Up to date", "INFO", "UPDATER"), "updater")


class RedactionTests(unittest.TestCase):
    def test_token_pattern(self):
        self.assertNotIn(FAKE_TOKEN, logs.redact_text("login with " + FAKE_TOKEN))

    def test_known_secret(self):
        known = "-".join(("hunter2", "secret", "value", "abcdefgh"))  # assembled at run time, >= 24 chars
        out = logs.redact_text("value " + known + " here", secrets=[known])
        self.assertNotIn(known, out)
        self.assertIn("[token removed]", out)

    def test_authorization_header(self):
        for text in ("Authorization: abcdef123456", "authorization=Bot abcdef123456", "Bearer " + "a" * 30):
            with self.subTest(text=text):
                out = logs.redact_text(text)
                self.assertIn(logs.TOKEN_REMOVED, out)
                self.assertNotIn("abcdef123456", out)

    def test_long_ids_are_shortened(self):
        out = logs.redact_text("channel 123456789012345678 and <@987654321098765432>")
        self.assertNotIn("123456789012345678", out)
        self.assertNotIn("987654321098765432", out)
        self.assertIn("…5678", out)

    def test_webhook_url(self):
        out = logs.redact_text("https://discord.com/api/webhooks/123456789012345678/AbC_dEf-123")
        self.assertNotIn("AbC_dEf", out)

    def test_idempotent(self):
        once = logs.redact_text("id 123456789012345678 " + FAKE_TOKEN)
        self.assertEqual(logs.redact_text(once), once)

    def test_build_line_redacts_message_and_profile(self):
        mine = "-".join(("mine", "secret", "number", "one", "xyz1"))  # assembled at run time
        line = logs.build_line(WHEN, "p", "ERROR", "bad " + FAKE_TOKEN + " " + mine, secrets=[mine])
        self.assertNotIn(FAKE_TOKEN, line)
        self.assertNotIn(mine, line)

    def test_short_or_word_like_secrets_are_never_removed(self):
        for word in ("second", "first", "token-1", "two words", "x" * 23):
            self.assertFalse(logs.is_secret_like(word))
            out = logs.redact_text("the " + word + " line", secrets=[word])
            self.assertEqual(out, "the " + word + " line")
        self.assertEqual(logs.build_line(WHEN, "p", "INFO", "second line", secrets=["second"]).split(" | ")[-1], "second line")

    def test_long_credential_like_secret_is_removed_everywhere(self):
        secret = "".join(("zq", "7")) * 12  # assembled at run time, 36 characters, no spaces
        self.assertTrue(logs.is_secret_like(secret))
        self.assertNotIn(secret, logs.redact_text("a " + secret + " b", secrets=[secret]))
        self.assertNotIn(secret, logs.build_line(WHEN, secret, "INFO", "login " + secret, secrets=[secret]))
        self.assertNotIn(secret, logs.export_text(["x " + secret], secrets=[secret]))

    def test_export_redacts_old_files(self):
        text = logs.export_text(["[2026-01-02 03:04:05] [p] [INFO] token " + FAKE_TOKEN])
        self.assertNotIn(FAKE_TOKEN, text)


class ActionSummaryTests(unittest.TestCase):
    def test_command_outcome_and_reply(self):
        text = logs.action_summary("$dk", "You have\n 100% power", "accepted")
        self.assertEqual(text, "Sent $dk · accepted · bot: You have / 100% power")

    def test_reply_is_cut(self):
        self.assertLessEqual(len(logs.action_summary("$dk", "x" * 500)), 80 + 200)

    def test_command_only(self):
        self.assertEqual(logs.action_summary("$wa"), "Sent $wa")


class FilterAndExportTests(unittest.TestCase):
    LINES = [
        logs.build_line(WHEN, "Garden", "INFO", "Rolling with $wa"),
        logs.build_line(WHEN, "Garden #2", "ERROR", "Login failed"),
        logs.build_line(WHEN, "Garden", "KAKERA", "Reacted to kakera"),
        "[2026-01-02 03:04:05] [Garden      ] 💖 [CLAIM]   Claimed Alice",
        "stray text",
    ]

    def test_no_filter_keeps_everything(self):
        self.assertEqual(len(logs.filter_lines(self.LINES)), 5)

    def test_by_level(self):
        self.assertEqual(len(logs.filter_lines(self.LINES, level="ERROR")), 1)
        self.assertEqual(len(logs.filter_lines(self.LINES, level="All")), 5)

    def test_by_feature_includes_children(self):
        self.assertEqual(len(logs.filter_lines(self.LINES, feature="kakera")), 1)
        self.assertEqual(len(logs.filter_lines(self.LINES, feature="claim")), 1)

    def test_by_account(self):
        self.assertEqual(len(logs.filter_lines(self.LINES, account="2")), 1)
        self.assertEqual(len(logs.filter_lines(self.LINES, account="main")), 3)

    def test_search(self):
        self.assertEqual(logs.filter_lines(self.LINES, search="LOGIN")[0], self.LINES[1])

    def test_export_text_and_file(self):
        self.assertEqual(logs.export_text([]), "")
        kept = logs.filter_lines(self.LINES, level="INFO")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "out.txt")
            self.assertTrue(logs.save_export(path, kept))
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), logs.export_text(kept))
            self.assertFalse(logs.save_export(os.path.join(folder, "missing", "x.txt"), kept))

    def test_read_log_lines_from_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "Garden-2026_log.txt"), "w", encoding="utf-8") as handle:
                handle.write(self.LINES[0] + "\n\n" + self.LINES[1] + "\n")
            with open(os.path.join(folder, "notes.txt"), "w", encoding="utf-8") as handle:
                handle.write("ignored\n")
            self.assertEqual(logs.read_log_lines(folder), self.LINES[:2])
            self.assertEqual(logs.features_in(self.LINES), ["claim", "connection", "kakera.react", "roll"])
            self.assertEqual(logs.accounts_in(self.LINES), [1, 2])
        self.assertEqual(logs.read_log_lines(os.path.join(folder, "gone")), [])


if __name__ == "__main__":
    unittest.main()
