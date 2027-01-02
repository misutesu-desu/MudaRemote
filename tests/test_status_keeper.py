"""The rules behind the one ``$tu`` an hour, alone and with the clock handed in."""
import json
import random
import unittest

from mudae_core.status_keeper import (
    ANSWERED, BY_MUDAE, COUNTED, HOUR, MAX_TRIES, OPEN, SPENT, WAITING, WHY_AGAIN, WHY_RESET, WHY_START,
    HourlyQuestion, Moved, ServerClock, StatusKeeper, learnt_claim_interval, off_by_minutes, spread_seconds,
    whole_minute,
)

DAY = 24 * HOUR
T0 = 1_900_000_800.0 // HOUR * HOUR   # some whole hour


def reset_after(now, minute=9):
    base = now // HOUR * HOUR + minute * 60
    return base if base > now else base + HOUR


class HourlyQuestionTests(unittest.TestCase):
    def ask(self, question, now, minute=9):
        self.assertTrue(question.verdict(now).allowed)
        question.note_sent(now, reset_after(now, minute))

    def test_one_question_then_silence_until_the_reset(self):
        question, now = HourlyQuestion(), T0 + 600
        self.assertEqual((question.verdict(now).state, question.verdict(now).why), (OPEN, WHY_START))
        self.ask(question, now)
        self.assertEqual(question.verdict(now + 1).state, WAITING)
        question.note_answered(now + 2, reset_after(now))
        for minute in range(1, 59):
            self.assertEqual(question.verdict(now + minute * 60 - 1).state, ANSWERED)
        after = question.verdict(reset_after(now) + 1)
        self.assertEqual((after.state, after.why), (OPEN, WHY_RESET))

    def test_no_answer_allows_one_more_and_never_a_third(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        again = question.verdict(now).next_at
        self.assertGreater(again, now + 60)
        self.assertEqual(question.verdict(again).why, WHY_AGAIN)
        self.ask(question, again)
        end = reset_after(now)
        for at in range(int(again), int(end) - 1, 60):
            self.assertEqual(question.verdict(at).state, SPENT)
        self.assertTrue(question.verdict(end).allowed)

    def test_the_second_try_waits_longer_the_longer_mudae_is_silent(self):
        question, now, waits = HourlyQuestion(), T0 + 600, []
        for _ in range(5):
            self.ask(question, now)
            waits.append(question.verdict(now).next_at - now)
            now += HOUR
        self.assertEqual(waits, sorted(waits))
        self.assertGreater(waits[-1], waits[0] * 5)

    def test_mudae_talking_again_brings_the_second_try_forward(self):
        question, now = HourlyQuestion(), T0 + 600
        question.silent_hours = 3
        self.ask(question, now)
        self.assertGreater(question.verdict(now).next_at, now + 600)
        question.note_heard(now + 90)
        self.assertTrue(question.verdict(now + 90).allowed)

    def test_a_check_by_hand_is_on_top_and_its_answer_serves_the_hour(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        question.note_answered(now + 1, reset_after(now))
        self.assertFalse(question.note_sent(now + 60, by_hand=True))
        self.assertEqual(question.verdict(now + 61).state, ANSWERED)
        by_hand_first = HourlyQuestion()
        by_hand_first.note_answered(now, reset_after(now))
        self.assertEqual(by_hand_first.verdict(now + 1).state, ANSWERED)

    def test_the_answer_to_a_check_by_hand_belongs_to_the_new_hour(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        question.note_answered(now + 1, reset_after(now))
        by_hand = reset_after(now) + 2
        question.note_answered(by_hand, by_hand + HOUR)
        question.note_clock(by_hand, by_hand + HOUR - 1)
        self.assertEqual(question.verdict(by_hand + 1800).state, ANSWERED)

    def test_the_hour_is_kept_over_a_restart(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        question.note_answered(now + 1, reset_after(now))
        again = HourlyQuestion(json.loads(json.dumps(question.to_record())))
        self.assertEqual(again.verdict(now + 600).state, ANSWERED)
        self.assertEqual(again.verdict(now + HOUR).why, WHY_RESET)

    def test_a_refused_send_does_not_count(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        question.unsend()
        self.assertTrue(question.verdict(now + 1).allowed)

    def test_an_answer_from_inside_the_old_window_opens_the_next_at_the_true_reset(self):
        question, now = HourlyQuestion(), T0 + 9 * 60 + 20
        self.ask(question, now)
        true_reset = now + 35 * 60
        question.note_answered(now + 1, true_reset)
        self.assertEqual(question.verdict(true_reset - 1).state, ANSWERED)
        self.assertTrue(question.verdict(true_reset).allowed)

    def test_a_phone_clock_set_back_does_not_lock_the_account(self):
        question, now = HourlyQuestion(), T0 + 600
        self.ask(question, now)
        question.note_answered(now + 1, reset_after(now))
        self.assertTrue(question.verdict(now - 5 * HOUR).allowed)

    def test_a_clock_without_sense_still_has_a_ceiling(self):
        question, sent, now = HourlyQuestion(), 0, T0
        while now < T0 + HOUR:
            if question.verdict(now).allowed:
                question.note_sent(now, now + 1)
                question.note_answered(now + 0.5, now + 1)
                sent += 1
            now += 5
        self.assertLessEqual(sent, 4)

    def test_days_are_told_once(self):
        question = HourlyQuestion()
        for hour in range(3):
            question.note_sent(T0 + hour * HOUR, day="2030-01-01")
        self.assertIsNone(question.finished_day("2030-01-01"))
        self.assertEqual(question.finished_day("2030-01-02"), ("2030-01-01", 3))
        self.assertIsNone(question.finished_day("2030-01-02"))

    def test_accounts_are_spread(self):
        waits = [spread_seconds(number / 7, number) for number in range(7)]
        self.assertEqual(len(set(waits)), 7)
        self.assertLess(max(waits), 90)


class WholeDaysTests(unittest.TestCase):
    """The ceiling alone, asked every few seconds for days: a caller that always wants a $tu."""

    def day(self, seed, days=3, silent=(), lost=0.0, moves=()):
        chance, question, now = random.Random(seed), HourlyQuestion(), T0 + 600.0
        minute, sent, answered = 9, {}, set()
        moves = list(moves)
        end = now + days * DAY
        while now < end:
            if moves and now >= moves[0][0]:
                minute = moves.pop(0)[1]
            up = not any(start <= now < stop for start, stop in silent)
            if up and chance.random() < 0.02:
                question.note_heard(now)
            if question.verdict(now).allowed:
                window = reset_after(now, minute)
                question.note_sent(now, question.window_end or now + HOUR)
                sent[window] = sent.get(window, 0) + 1
                if up and chance.random() >= lost:
                    question.note_answered(now + 1, reset_after(now + 1, minute))
                    answered.add(window)
            if chance.random() < 0.002:
                question = HourlyQuestion(json.loads(json.dumps(question.to_record())))
            now += chance.uniform(1, 30)
        return sent, answered

    def test_quiet_days_cost_one_an_hour(self):
        for seed in range(4):
            sent, _ = self.day(seed)
            self.assertEqual(max(sent.values()), 1)
            self.assertAlmostEqual(len(sent), 72, delta=1)

    def test_lost_answers_and_outages_cost_at_most_two(self):
        for seed in range(4):
            silent = [(T0 + 5 * HOUR, T0 + 9.5 * HOUR), (T0 + 30 * HOUR, T0 + 30.7 * HOUR)]
            sent, answered = self.day(seed, silent=silent, lost=0.1)
            self.assertLessEqual(max(sent.values()), MAX_TRIES)
            self.assertGreater(len(answered), 55)

    def test_moving_the_minute_costs_one_for_the_new_window(self):
        moves = [(T0 + 7.6 * HOUR, 42), (T0 + 20.3 * HOUR, 2), (T0 + 40.9 * HOUR, 58)]
        for seed in range(4):
            sent, _ = self.day(seed, moves=moves)
            self.assertLessEqual(sum(count - 1 for count in sent.values()), len(moves))


class CountingTests(unittest.TestCase):
    def setUp(self):
        self.keeper = StatusKeeper()

    def test_a_whole_batch_leaves_nothing(self):
        self.assertEqual(self.keeper.batch_done(T0, 10, 10).remaining, 0)

    def test_a_lost_picture_is_rolled_again_until_limited(self):
        first = self.keeper.batch_done(T0, 10, 8)
        self.assertEqual((first.remaining, first.again), (2, True))
        self.assertEqual(self.keeper.batch_done(T0 + 30, 2, 0, limit=True).remaining, 0)
        self.assertEqual(self.keeper.known("rolls").how, BY_MUDAE)

    def test_a_repeated_roll_without_a_word_is_kept(self):
        self.assertTrue(self.keeper.batch_done(T0, 10, 9).again)
        result = self.keeper.batch_done(T0 + 30, 10, 9)
        self.assertEqual((result.remaining, result.silent, result.again), (1, True, False))
        self.assertEqual(self.keeper.batch_done(T0 + 300, 1, 1).remaining, 0)

    def test_rolls_that_mudae_never_answers_end_once(self):
        rounds, result = 0, self.keeper.batch_done(T0, 2, 1)
        while result.remaining:
            rounds, result = rounds + 1, self.keeper.batch_done(T0, 1, 0)
        self.assertLess(rounds, 10)

    def test_pictures_that_come_in_part_are_given_up(self):
        for sent, seen, again in ((10, 5, True), (10, 7, True), (10, 8, False)):
            self.assertEqual(self.keeper.batch_done(T0, sent, seen).again, again)
        self.assertEqual(self.keeper.value("rolls"), 0)

    def test_silence_uses_nothing_up(self):
        result = self.keeper.batch_done(T0, 4, 0, unsent=6)
        self.assertEqual((result.remaining, result.silent, result.again), (10, True, False))

    def test_a_refused_item_rests_for_the_hour_or_until_the_stock_grew(self):
        self.keeper.item_answer(T0, taken=False)
        self.assertTrue(self.keeper.item_blocked(T0 + 0.5 * HOUR))
        self.assertFalse(self.keeper.item_blocked(T0 + HOUR))  # a vote may have come, unseen
        self.keeper.item_may_have_come()
        self.assertFalse(self.keeper.item_blocked(T0 + 0.5 * HOUR))

    def test_everything_written_down_comes_back(self):
        """Not only what $tu tells: when the power was read, the learnt interval, the rolls on top."""
        for name in ("rolls", "power_at", "claim_interval", "reset_minute_typed", "extra", "us_pulled"):
            self.keeper.tell(name, 7, COUNTED, T0)
        again = StatusKeeper(json.loads(json.dumps(self.keeper.to_record())))
        self.assertEqual(again.values, self.keeper.values)

    def test_what_the_answer_does_not_hold_is_marked(self):
        self.keeper.told(T0, {"rolls": 10, "claim": True})
        self.assertIn("power", self.keeper.not_told)
        self.assertNotIn("rolls", self.keeper.not_told)
        self.keeper.tell("rolls", 4, COUNTED, T0 + 5)
        again = StatusKeeper(json.loads(json.dumps(self.keeper.to_record())))
        self.assertEqual((again.value("rolls"), again.known("rolls").how), (4, COUNTED))
        self.assertEqual(again.not_told, self.keeper.not_told)


class ServerClockTests(unittest.TestCase):
    def setUp(self):
        self.clock = ServerClock()
        self.believed = T0 + HOUR + 9 * 60

    def read(self, minutes, at=T0 + 10 * 60, kind="rolls", interval=60, **options):
        return self.clock.read(kind, at, minutes, self.believed, interval, **options)

    def test_whole_minutes_are_no_contradiction(self):
        for minutes in (58, 59, 60):
            self.assertIsNone(self.read(minutes))

    def test_one_clear_own_answer_is_followed(self):
        self.assertEqual(self.read(32), Moved("rolls", T0 + 42 * 60))

    def test_a_late_answer_says_nothing(self):
        self.assertIsNone(self.read(32, age=120))

    def test_somebody_elses_answer_needs_a_second(self):
        self.assertIsNone(self.read(32, own=False, source=1))
        self.assertIsNone(self.read(31, at=T0 + 11 * 60, own=False, source=1))  # the same player once more
        self.assertIsNone(self.read(31, at=T0 + 11 * 60, own=False))  # nobody knows whose it is
        self.assertIsNone(self.read(31, at=T0 + 11 * 60, own=False, source=2))
        self.assertIsNotNone(self.read(30, at=T0 + 12 * 60, own=False, source=1))

    def test_a_wait_longer_than_the_hour_is_no_rolls_reset(self):
        self.assertIsNone(self.read(643))
        self.assertIsNotNone(self.read(143, kind="claims"))

    def test_after_an_admin_command_one_is_enough(self):
        self.clock.doubt()
        self.assertIsNotNone(self.read(32, own=False, source=1))

    def test_a_single_odd_one_is_forgotten(self):
        self.assertIsNone(self.read(3, own=False, source=1))
        self.assertIsNone(self.read(59, own=False, source=2))
        self.assertIsNone(self.read(3, at=T0 + 40 * 60, own=False, source=3))

    def test_distance_goes_round_the_hour(self):
        self.assertAlmostEqual(off_by_minutes(T0 + 58 * 60, T0 + HOUR + 2 * 60, 60), 4)
        self.assertAlmostEqual(off_by_minutes(T0, T0 + 6 * HOUR, 180), 0)

    def test_the_claim_interval_is_learnt_from_two_resets(self):
        reset = T0 + 3 * HOUR
        for minutes in (60, 120, 180, 600):
            self.assertEqual(learnt_claim_interval(reset, reset + minutes * 60, reset + 40), minutes)
        self.assertIsNone(learnt_claim_interval(reset, reset + 900 * 60, reset + 40))
        self.assertIsNone(learnt_claim_interval(reset, reset + 120 * 60, reset + 2 * HOUR))

    def test_the_reset_falls_on_a_whole_minute_of_discords_clock(self):
        self.assertEqual(whole_minute(T0 + 9 * 60 + 40, rounds_up=True), T0 + 9 * 60)
        self.assertEqual(whole_minute(T0 + 8 * 60 + 40), T0 + 9 * 60)
        self.assertEqual(whole_minute(T0 + 8 * 60 + 40 - 420, skew=420), T0 + 9 * 60 - 420)

    def test_a_wrong_phone_clock_is_measured(self):
        for late in (0.4, 2.0, 0.9, 5.0, 1.1):
            self.clock.note_stamp(T0 + 420 - late, T0)
        self.assertAlmostEqual(self.clock.skew, 420, delta=1)
        for late in (0.4, 2.0, 0.9, 5.0, 1.1):
            self.clock.note_stamp(T0 - late, T0)
        self.assertEqual(self.clock.skew, 0.0)


if __name__ == "__main__":
    unittest.main()
