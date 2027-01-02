"""The roll-reset minute («Server Reset Minute») detected from the bot's own $tu.

Fakes only: no Discord connection is made.
"""

import datetime
import json
import os
import re
import tempfile
import unittest

import mudae_bot
from mudae_core import reset_minute as rm
from mudae_core.status import ResetAnchor

UTC = datetime.timezone.utc


def at(hour, minute, second=0, day=3):
    return datetime.datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)


def tu_timers(text):
    """(roll minutes, claim minutes) read exactly as check_status reads them."""
    c_lower = text.lower()
    roll = None
    rolls_match = re.search(mudae_bot.REGEX_PATTERNS["ROLLS_COUNT"], c_lower, re.DOTALL)
    if rolls_match:
        roll = mudae_bot.parse_timer_minutes("ROLL_RESET_TU", c_lower[rolls_match.end():])
    if roll is None:
        roll = mudae_bot.parse_timer_minutes("ROLL_RESET", c_lower)
    claim = None
    m_reset = re.search(mudae_bot.REGEX_PATTERNS["CLAIM_RESET"], c_lower)
    if m_reset and not any(kw in m_reset.group(0) for kw in ["$daily", "$dk", "$rt"]):
        hours, minutes = mudae_bot.parse_hm(m_reset)
        claim = hours * 60 + minutes
    return roll, claim


class ParsingTests(unittest.TestCase):
    SAMPLES = {
        "en": ("**me**, you can claim now! Next claim reset in **2h 44** min.\n"
               "You have **10** rolls left. Next rolls reset in **44** min.", 44),
        # A user-posted Portuguese reply (tests/test_kakera_cooldown_locale.py).
        "pt": ("**koyomimagatsukami**, você __pode__ se casar agora mesmo! A próxima reinicialização é em "
               "**2h 51** min. Você tem **0** rolls (+**1** $mk) restantes. A próxima reinicialização é em "
               "**51** min.", 51),
        "es": ("**me**, puedes reclamar ahora mismo. Tienes **5** rolls restantes. "
               "El siguiente reinicio es en **12** min.", 12),
        "fr": ("**me**, vous pouvez vous marier. Vous avez **3** rolls restants. "
               "Prochain rolls reset dans **7** min.", 7),
    }

    def test_every_supported_language_gives_the_roll_timer(self):
        for language, (text, minutes) in self.SAMPLES.items():
            with self.subTest(language=language):
                roll, _ = tu_timers(text)
                self.assertEqual(roll, minutes)
                # 12:30:20 + N min, truncated display: the reset is the next whole minute.
                expected = (at(12, 30, 20) + datetime.timedelta(minutes=minutes + 1)).minute
                self.assertEqual(rm.reading_candidates(at(12, 30, 20), roll), {expected})

    def test_english_claim_line_is_read_too(self):
        self.assertEqual(tu_timers(self.SAMPLES["en"][0]), (44, 164))


class ReadingTests(unittest.TestCase):
    def test_one_reading_has_one_candidate_except_right_at_a_minute_flip(self):
        self.assertEqual(rm.reading_candidates(at(12, 30, 20), 13), {44})
        self.assertEqual(rm.reading_candidates(at(12, 30, 0), 13), {43})
        # Within the slack of a flip both neighbours stay possible (the ±1).
        self.assertEqual(rm.reading_candidates(at(12, 30, 1), 13), {43, 44})

    def test_rounding_up_model(self):
        self.assertEqual(rm.reading_candidates(at(12, 30, 20), 14, rm.MODEL_CEIL), {44})

    def test_minute_wrap_and_hour_boundary(self):
        # 12:59:30 + 0 min (truncated): the reset is 13:00 -> minute 0.
        self.assertEqual(rm.reading_candidates(at(12, 59, 30), 0), {0})
        # 12:30:10 + 29 min: 12:59:10 -> 13:00.
        self.assertEqual(rm.reading_candidates(at(12, 30, 10), 29), {0})
        # 23:58:40 + 1 min -> 00:00 of the next day.
        self.assertEqual(rm.reading_candidates(at(23, 58, 40), 1), {0})
        # :59 itself.
        self.assertEqual(rm.reading_candidates(at(12, 10, 30), 48), {59})


class DetectorTests(unittest.TestCase):
    def test_narrowing_the_plus_minus_one(self):
        detector = rm.ResetMinuteDetector()
        detector.observe(at(12, 30, 1), 13)          # {43, 44}
        self.assertIsNone(detector.detected)
        detector.observe(at(12, 35, 40), 8)          # {44}
        self.assertEqual(detector.detected, 44)
        self.assertEqual(detector.agree, 1)
        detector.observe(at(12, 40, 5), 3)           # {44}
        self.assertTrue(detector.confirmed)

    def test_disagreeing_readings_start_again(self):
        detector = rm.ResetMinuteDetector()
        detector.observe(at(12, 30, 20), 13)
        detector.observe(at(12, 31, 20), 12)
        self.assertTrue(detector.confirmed)
        detector.observe(at(12, 32, 20), 20)         # the server now resets at :53
        self.assertEqual(detector.detected, 53)
        self.assertFalse(detector.confirmed)

    def test_sixty_means_rounding_up_and_restarts(self):
        detector = rm.ResetMinuteDetector()
        detector.observe(at(12, 30, 20), 14)         # truncated reading: 45
        detector.observe(at(12, 44, 10), 60)         # only a rounding-up clock shows 60
        self.assertEqual(detector.model, rm.MODEL_CEIL)
        self.assertEqual(detector.detected, 44)
        self.assertEqual(detector.agree, 1)

    def test_claim_line_is_used_only_where_it_shares_the_roll_minute(self):
        detector = rm.ResetMinuteDetector()
        self.assertEqual(detector.observe(at(12, 30, 20), None, 133), frozenset())   # not learnt yet
        detector.observe(at(12, 31, 20), 12, 132)
        self.assertTrue(detector.claim_shares)
        self.assertEqual(detector.observe(at(12, 32, 20), None, 131), {44})
        other = rm.ResetMinuteDetector()
        other.observe(at(12, 31, 20), 12, 100)        # claim ends on another minute here
        self.assertFalse(other.claim_shares)
        self.assertEqual(other.observe(at(12, 32, 20), None, 131), frozenset())

class TrackerTests(unittest.TestCase):
    def make(self, manual=None, auto=True, save_result=True):
        calls = {"adopt": [], "save": [], "log": []}

        def save(minute, expected):
            calls["save"].append((minute, expected))
            return save_result

        tracker = rm.ResetMinuteTracker(
            manual, auto_correct=auto,
            adopt=lambda minute, correction: calls["adopt"].append((minute, correction)),
            save=save, log=lambda message, level: calls["log"].append((level, message)))
        return tracker, calls

    def infos(self, calls, level="INFO"):
        return [message for lvl, message in calls["log"] if lvl == level]

    def test_empty_value_adopted_at_once_and_saved_once(self):
        tracker, calls = self.make()
        tracker.observe(at(12, 30, 20), 13)
        self.assertEqual(calls["adopt"], [(44, False)])
        self.assertEqual(calls["save"], [])
        tracker.observe(at(12, 31, 20), 12)
        self.assertEqual(calls["save"], [(44, None)])
        self.assertEqual(self.infos(calls), ["Roll reset minute detected: XX:44 past each hour (saved)."])
        for minute in range(5):
            tracker.observe(at(12, 32 + minute, 20), 11 - minute)
        self.assertEqual(len(calls["save"]), 1)
        self.assertEqual(len(self.infos(calls)), 1)
        self.assertEqual(calls["adopt"], [(44, False)])
        self.assertEqual(tracker.saved_minute, 44)

    def test_unsaved_minute_is_still_used_but_not_announced(self):
        tracker, calls = self.make(save_result=False)
        tracker.observe(at(12, 30, 20), 13)
        tracker.observe(at(12, 31, 20), 12)
        self.assertEqual(calls["adopt"], [(44, False)])
        self.assertEqual(self.infos(calls), [])
        self.assertIsNone(tracker.saved_minute)

    def test_another_account_of_the_profile_saves_silently(self):
        tracker, calls = self.make(save_result="already")
        tracker.observe(at(12, 30, 20), 13)
        tracker.observe(at(12, 31, 20), 12)
        self.assertEqual(self.infos(calls), [])

    def test_manual_value_kept_when_the_switch_is_off(self):
        tracker, calls = self.make(manual=40, auto=False)
        for step in range(6):
            tracker.observe(at(12, 30 + step, 20), 13 - step)
        self.assertEqual(calls["adopt"], [])
        self.assertEqual(calls["save"], [])
        warns = self.infos(calls, "WARN")
        self.assertEqual(len(warns), 1)
        self.assertIn("keeping your value", warns[0])

    def test_manual_value_corrected_after_three_disagreeing_readings(self):
        tracker, calls = self.make(manual=40)
        tracker.observe(at(12, 30, 20), 13)
        tracker.observe(at(12, 31, 20), 12)   # confirmed: 1st disagreement
        tracker.observe(at(12, 32, 20), 11)   # 2nd
        self.assertEqual(calls["adopt"], [])
        tracker.observe(at(12, 33, 20), 10)   # 3rd
        self.assertEqual(calls["adopt"], [(44, True)])
        self.assertEqual(calls["save"], [(44, 40)])
        self.assertEqual(len(self.infos(calls, "WARN")), 1)
        tracker.observe(at(12, 34, 20), 9)
        self.assertEqual(len(calls["save"]), 1)

    def test_agreeing_manual_value_stays_quiet(self):
        tracker, calls = self.make(manual=44)
        for step in range(5):
            tracker.observe(at(12, 30 + step, 20), 13 - step)
        self.assertEqual((calls["adopt"], calls["save"], self.infos(calls, "WARN")), ([], [], []))

class AnchorTests(unittest.TestCase):
    def test_nearby_boundary_is_pinned_without_a_new_cycle(self):
        anchor = ResetAnchor("roll", 60)
        anchor.observe(at(12, 44, 22), at(12, 30, 20))
        cycle = anchor.cycle_id_for_boundary()
        self.assertFalse(anchor.adopt_minute(44, at(12, 31)))
        self.assertEqual(anchor.next_boundary_at_utc, at(12, 44))
        self.assertEqual(anchor.cycle_id_for_boundary(), cycle)

    def test_a_far_boundary_starts_a_new_schedule(self):
        anchor = ResetAnchor("roll", 60, authoritative_minute=40)
        anchor.advance_through(at(12, 30))
        self.assertTrue(anchor.adopt_minute(44, at(12, 31)))
        self.assertEqual(anchor.next_boundary_at_utc, at(12, 44))
        self.assertEqual(anchor.authoritative_minute, 44)


class FileSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "presets.json")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def read(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_only_the_key_changes_and_only_while_it_is_unchanged(self):
        self.write({"A": {"server_reset_minute": None, "min_kakera": 77}, "B": {"x": 1}})
        self.assertTrue(rm.save_minute_to_presets_file(self.path, "A", 44, None))
        self.assertEqual(self.read(), {"A": {"server_reset_minute": 44, "min_kakera": 77}, "B": {"x": 1}})
        self.assertEqual(rm.save_minute_to_presets_file(self.path, "A", 44, None), "already")
        # The user typed 12 meanwhile: their edit wins.
        self.write({"A": {"server_reset_minute": "12"}})
        self.assertFalse(rm.save_minute_to_presets_file(self.path, "A", 44, None))
        self.assertEqual(self.read()["A"]["server_reset_minute"], "12")
        self.assertFalse(rm.save_minute_to_presets_file(self.path, "missing", 44, None))


class RuntimeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """check_status of a real (faked) client: adopt at once, save once into presets.json."""

    async def test_two_status_checks_adopt_and_save_the_minute(self):
        from unittest import mock
        from tests.test_private_roll_sync_delay import _attach_status_channel, _create_test_client

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        presets_path = os.path.join(tmp.name, "presets.json")
        with open(presets_path, "w", encoding="utf-8") as handle:
            json.dump({"test_account": {"server_reset_minute": None, "min_kakera": 100}}, handle)
        client = _create_test_client(server_reset_minute=None, last_tu_snapshot_complete=False,
                                     humanization_enabled=False)
        client._preset_reload.path = presets_path
        channel = _attach_status_channel(client)
        now = datetime.datetime.now(UTC)
        reply_times = iter([now.replace(second=20, microsecond=0), now.replace(second=40, microsecond=0)])
        channel.snapshot = channel.snapshot.replace("Next rolls reset in **60**", "Next rolls reset in **13**")
        send = channel.send

        async def send_with_reply_time(content, **kwargs):
            if content == "$tu":
                client._tu_reply_created_at = next(reply_times)
            return await send(content, **kwargs)

        channel.send = send_with_reply_time
        expected = (now.replace(second=20, microsecond=0) + datetime.timedelta(minutes=14)).minute
        logs = []
        real_log = mudae_bot.BotLogger.log

        def capture(message, preset_name="test", log_type="INFO", client_ref=None):
            logs.append((log_type, message))
            return real_log(message, preset_name, log_type, client_ref)

        with mock.patch.object(mudae_bot._tu_interval_coordinator, "reserve", return_value=0), \
                mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=mock.AsyncMock(return_value=True)), \
                mock.patch.object(mudae_bot.BotLogger, "log", side_effect=capture):
            # The real listener stamps the reply time when it captures the reply; the fake does it on send.
            await client._runtime_check_status(client, channel, "$", proceed_to_rolls=False)
            self.assertEqual(client.server_reset_minute, expected)
            self.assertEqual(client.claim_reset_anchor.snap_minute, expected)
            with open(presets_path, encoding="utf-8") as handle:
                self.assertIsNone(json.load(handle)["test_account"]["server_reset_minute"])
            mudae_bot.mark_status_dirty(client, {"rolls"}, reason="test")
            await client._runtime_check_status(client, channel, "$", proceed_to_rolls=False)
        self.assertEqual(channel.sent.count("$tu"), 2)
        with open(presets_path, encoding="utf-8") as handle:
            saved = json.load(handle)["test_account"]
        self.assertEqual(saved, {"server_reset_minute": expected, "min_kakera": 100})
        self.assertEqual([m for level, m in logs if level == "INFO" and "Roll reset minute" in m],
                         [rm.detected_line(expected)])
        self.assertEqual(client._preset_reload.initial["server_reset_minute"], expected)
        # Reading the saved file back needs no restart: the account already runs with that minute.
        reread = dict(client._preset_reload.initial, server_reset_minute=expected)
        self.assertEqual(client._preset_reload.restart_required(reread), [])


if __name__ == "__main__":
    unittest.main()
