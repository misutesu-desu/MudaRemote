"""Where separately built features meet on the joined branch (made-up data only)."""
import datetime
import unittest

from mudae_core import best_roll_claim as brc
from mudae_core import claiming, logs
from mudae_core.account_roles import account_label, labelled_message
from mudae_core.claiming import valuable_rt_line, rt_not_used_line, window_closed_line
from mudae_core.key_limit import key_limit_pause_line


class LogFeatureOfJoinedLinesTests(unittest.TestCase):
    """Lines written by panic-window, $rt, manual claim and key limit land in sensible features."""

    def test_lines_classify(self):
        cases = [
            (window_closed_line("Alice", 52), "CLAIM", "claim"),
            (rt_not_used_line("Alice", 300, "no $rt available"), "CLAIM", "claim"),
            (valuable_rt_line("Alice", 300, 200), "CLAIM", "claim"),
            ("saw your claim of Alice - claim marked used", "INFO", "manual"),
            (key_limit_pause_line("everything", "Garden"), "WARN", "key_limit"),
            (brc.below_floor_line("Rem", 170, 200), "INFO", "claim"),
            (brc.claiming_line("Rem", 170), "CLAIM", "claim"),
        ]
        for message, kind, expected in cases:
            with self.subTest(message=message):
                self.assertEqual(logs.classify_feature(message, kind), expected)


    def test_give_lines_classify_as_give(self):
        for message in (
            "Kakera give: giving 1,000 kakera to the main account.",
            "Sphere give stopped: refused. Next try in 30 min.",
            "Harem give: page(s) 3 given to the main account.",
            "Harem check: harem value reached 50,000; preparing the give.",
        ):
            with self.subTest(message=message):
                self.assertEqual(logs.classify_feature(message, "INFO"), "give")
        self.assertIn("give", logs.FEATURES)



    def test_main_alt_lines_classify_as_main_alt(self):
        from mudae_core import alt_roll_claim as arc, main_alt_coop as coop
        for message in (
            arc.smart_line("Rem", "alt 1", "main", "good for the main"),
            arc.taken_line("Rem", "alt 1", "wishlist"),
            arc.left_line("Rem"),
            arc.reoffer_line("Rem", 200, "Ram", 100),
            coop.capacity_line(("alt 1", "claim")),
            coop.rt_taken_line("Rem"),
            coop.kakera_taken_line("kakeraR", "alt 1"),
            "Not claiming Rem: it is offered to another account of this profile.",
            "Own roll batch skipped: this alt is rolling for the main.",
        ):
            with self.subTest(message=message):
                self.assertEqual(logs.classify_feature(message, "CLAIM"), "main_alt")
        # Ordinary claim lines stay "claim"; gives to the main stay "give".
        self.assertEqual(logs.classify_feature("Claimed Rem (300 ka)", "CLAIM"), "claim")
        self.assertEqual(logs.classify_feature("Kakera give: giving 10 kakera to the main account.", "INFO"), "give")

class AccountColumnAndLabelTests(unittest.TestCase):
    """contrib-logs x contrib-account-labels: the account is named once per line."""
    WHEN = datetime.datetime(2026, 1, 2, 3, 4, 5)

    def line(self, profile, index, count, message, kind="INFO"):
        return logs.build_line(self.WHEN, profile, kind, labelled_message(account_label(index, count), message))

    def test_alt_label_replaces_the_number(self):
        line = self.line("Garden #2", 2, 2, "Claimed Alice", "CLAIM")
        self.assertEqual(line, "2026-01-02 03:04:05 | Garden (alt 1) | INFO | claim | Claimed Alice")
        entry = logs.parse_line(line)
        self.assertEqual((entry.account, entry.message), (2, "Claimed Alice"))

    def test_main_label_moves_into_the_column(self):
        line = self.line("Garden", 1, 3, "Rolling")
        self.assertIn("| Garden (main) |", line)
        self.assertNotIn("main: ", line)
        self.assertEqual(logs.parse_line(line).account, 1)
        self.assertEqual(logs.filter_lines([line], account="main"), [line])

    def test_single_account_and_mismatch_stay(self):
        self.assertIn("| Garden | INFO | roll | Rolling", self.line("Garden", 1, 1, "Rolling"))
        # A label that disagrees with the column's number is left where it is.
        line = logs.build_line(self.WHEN, "Garden #3", "INFO", "alt 1: Rolling")
        self.assertIn("| Garden #3 |", line)
        self.assertIn("alt 1: Rolling", line)

    def test_old_number_column_still_parses(self):
        self.assertEqual(logs.split_account("Garden #4"), ("Garden", 4))
        self.assertEqual(logs.split_account("Garden (alt 3)"), ("Garden", 4))


class BestRollUsesTheRtRuleTests(unittest.TestCase):
    """contrib-rt x contrib-best-roll: the best roll asks the same $rt rule as every claim."""

    def blocker(self, kakera, **rule_settings):
        automatic, minimum = claiming.restore_rule(**rule_settings)
        return brc.restore_blocker(
            rt_min_kakera=minimum, kakera=kakera, auto_rt_enabled=automatic, rt_available=True,
            valuable_rt=rule_settings.get("valuable_on", False))

    def test_valuable_roll_rule_allows_rt_even_with_auto_rt_off(self):
        self.assertIsNone(self.blocker(400, auto_rt_enabled=False, rt_min_kakera=0, valuable_on=True, valuable_min=300))

    def test_valuable_roll_rule_wording_below_its_value(self):
        self.assertEqual(self.blocker(200, auto_rt_enabled=True, rt_min_kakera=100, valuable_on=True, valuable_min=300),
                         "below the Worth at least value of 300 ka")

    def test_older_pair_unchanged(self):
        self.assertEqual(self.blocker(200, auto_rt_enabled=True, rt_min_kakera=0), brc.RT_MIN_UNSET)
        self.assertEqual(self.blocker(200, auto_rt_enabled=False, rt_min_kakera=150), "Use $rt Automatically is off")
        self.assertIsNone(self.blocker(200, auto_rt_enabled=True, rt_min_kakera=150))

    def test_one_claim_window(self):
        self.assertEqual(brc.CLAIM_WINDOW_SECONDS, claiming.CLAIM_WINDOW_SECONDS)


if __name__ == "__main__":
    unittest.main()
