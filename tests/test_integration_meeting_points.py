"""Where separately built features meet on the joined branch (made-up data only)."""
import unittest

from mudae_core import logs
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


if __name__ == "__main__":
    unittest.main()
