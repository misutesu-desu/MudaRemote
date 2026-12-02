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


if __name__ == "__main__":
    unittest.main()
