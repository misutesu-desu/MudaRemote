"""Reproduce the December 8 support reports: scheduled $dk, Hybrid rank and silent Auto $rolls."""
import datetime
import unittest
from unittest import mock

import mudae_bot
from mudae_core.config import dk_schedule_utc_offset, validate_preset
from mudae_core.status import mark_status_dirty
from tests.test_beta17_feedback import closure
from tests.test_dk_schedule_wake import ScheduledDkWakeTests
from tests.test_roll_window_production import _build_runtime, _Channel, _install_anchored_cycle


def offset_for_clock(hour, minute):
    """A UTC offset in minutes whose wall clock now reads about hour:minute."""
    now = datetime.datetime.now(datetime.timezone.utc)
    offset = (hour * 60 + minute) - (now.hour * 60 + now.minute)
    return (offset + 720) % 1440 - 720


def zone_now(offset):
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(minutes=offset)))


class DkScheduleClockTests(unittest.TestCase):
    def test_offset_sets_the_clock_the_schedule_is_read_in(self):
        self.assertEqual(mudae_bot.dk_schedule_now(-300).utcoffset(), datetime.timedelta(hours=-5))
        self.assertEqual(mudae_bot.dk_schedule_now(330).utcoffset(), datetime.timedelta(hours=5, minutes=30))
        local = mudae_bot.dk_schedule_now(None)
        self.assertEqual(local.utcoffset(), datetime.datetime.now().astimezone().utcoffset())

    def test_window_that_passed_long_before_start_counts_as_used(self):
        tz = datetime.timezone(datetime.timedelta(hours=-5))
        now = datetime.datetime(2026, 12, 8, 10, 0, tzinfo=tz)
        self.assertEqual(
            mudae_bot.dk_window_passed_before_start('18:59, 05:02', now),
            (datetime.date(2026, 12, 8), '05:02'),
        )

    def test_window_just_passed_at_start_still_fires(self):
        tz = datetime.timezone(datetime.timedelta(hours=-5))
        now = datetime.datetime(2026, 12, 8, 10, 0, tzinfo=tz)
        self.assertIsNone(mudae_bot.dk_window_passed_before_start('18:59, 09:55', now))
        self.assertIsNone(mudae_bot.dk_window_passed_before_start('18:59, 09:50', now))
        self.assertIsNotNone(mudae_bot.dk_window_passed_before_start('09:49', now))

    def test_no_window_today_before_start(self):
        tz = datetime.timezone(datetime.timedelta(hours=-5))
        now = datetime.datetime(2026, 12, 8, 4, 0, tzinfo=tz)
        self.assertIsNone(mudae_bot.dk_window_passed_before_start('18:59, 05:02', now))

    def test_offset_validation(self):
        self.assertEqual(dk_schedule_utc_offset({'dk_schedule_utc_offset': -300}), -300)
        for bad in (True, '60', 1.5, 900, -900):
            self.assertIsNone(dk_schedule_utc_offset({'dk_schedule_utc_offset': bad}))
            self.assertTrue(any(
                'dk_schedule_utc_offset' in error
                for error in validate_preset({'dk_schedule_utc_offset': bad}, require_runtime=False)
            ), bad)
        for good in (None, 0, 840, -840):
            self.assertFalse(any(
                'dk_schedule_utc_offset' in error
                for error in validate_preset({'dk_schedule_utc_offset': good}, require_runtime=False)
            ), good)


class DkScheduleStartTests(unittest.TestCase):
    """Reported: a restart with stored $dk spent one at once for a time that passed hours ago."""

    def test_start_marks_an_old_window_as_used(self):
        offset = offset_for_clock(12, 0)
        bot = _build_runtime(dk_schedule_time='09:00, 21:00', dk_schedule_utc_offset=offset)
        self.assertEqual(bot.dk_schedule_utc_offset, offset)
        self.assertEqual(bot._last_scheduled_dk_window, (zone_now(offset).date(), '09:00'))

    def test_start_right_after_the_minute_keeps_the_window(self):
        offset = offset_for_clock(12, 0)
        bot = _build_runtime(dk_schedule_time='09:00, 11:56', dk_schedule_utc_offset=offset)
        self.assertIsNone(bot._last_scheduled_dk_window)

    def test_start_without_schedule_leaves_nothing_marked(self):
        bot = _build_runtime()
        self.assertIsNone(bot.dk_schedule_utc_offset)
        self.assertIsNone(bot._last_scheduled_dk_window)


class DkScheduleRuntimeTests(unittest.IsolatedAsyncioTestCase):
    """Clock and Timing Variation reports, on the scheduled-$dk harness."""

    waiting_bot = ScheduledDkWakeTests.waiting_bot
    run_status = ScheduledDkWakeTests.run_status

    async def test_schedule_is_read_in_the_preset_offset(self):
        # Reported from the Cloud: the server read the times on its own clock, 5 hours off.
        local_offset = int(datetime.datetime.now().astimezone().utcoffset().total_seconds() // 60)
        offset = local_offset + 120
        if zone_now(offset).hour == 0 and zone_now(offset).minute < 2:
            offset += 60
        due = zone_now(offset) - datetime.timedelta(minutes=1)
        bot, channel = self.waiting_bot()
        bot.dk_schedule_time = due.strftime('%H:%M')
        bot.dk_schedule_utc_offset = offset
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent[:2], ['$tu', '$dk'])
        self.assertEqual(bot._last_scheduled_dk_window, (zone_now(offset).date(), due.strftime('%H:%M')))

    async def test_due_schedule_skips_timing_variation(self):
        # Reported: with Timing Variation on, the 20:59 $dk went out with the 21:25 roll reset.
        bot, channel = self.waiting_bot()
        bot.humanization_enabled = True
        bot.humanization_window_minutes = 40
        bot.tu_query_count = 1
        bot.roll_reset_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=26)
        with mock.patch.object(mudae_bot.random, 'uniform', return_value=40 * 60):
            await self.run_status(bot, channel)
        self.assertEqual(channel.sent[:2], ['$tu', '$dk'])

    async def test_timing_variation_still_delays_a_routine_tu(self):
        bot, channel = self.waiting_bot(last_window=(datetime.date.today(), '00:00'))
        mark_status_dirty(bot, {'claim'}, reason='test')
        bot.normal_roll_action_owner.state = 'idle'
        bot.normal_roll_action_owner.cycle_id = None
        bot.humanization_enabled = True
        bot.humanization_window_minutes = 40
        bot.tu_query_count = 1
        bot.roll_reset_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=50)
        with mock.patch.object(mudae_bot.random, 'uniform', return_value=20 * 60):
            await self.run_status(bot, channel)
        self.assertNotIn('$tu', channel.sent)


class HybridRankTests(unittest.TestCase):
    """Reported: a 100 kakera roll was taken over a 200 one; 0 could not turn the rank rule off."""

    def test_zero_turns_the_rank_rule_off(self):
        self.assertEqual(_build_runtime(hybrid_panic_instant_claim_max_rank=0).hybrid_panic_instant_claim_max_rank, 0)

    def test_empty_or_missing_keeps_the_default(self):
        self.assertEqual(_build_runtime().hybrid_panic_instant_claim_max_rank, 200)
        self.assertEqual(_build_runtime(hybrid_panic_instant_claim_max_rank='').hybrid_panic_instant_claim_max_rank, 200)
        self.assertEqual(_build_runtime(hybrid_panic_instant_claim_max_rank=None).hybrid_panic_instant_claim_max_rank, 200)
        self.assertEqual(_build_runtime(hybrid_panic_instant_claim_max_rank=50).hybrid_panic_instant_claim_max_rank, 50)


class SilentAutoRollsTests(unittest.IsolatedAsyncioTestCase):
    """Reported: Auto $rolls was never used and the log gave no reason."""

    def bot_finishing_batch(self):
        bot = _build_runtime()
        channel = _Channel()
        bot._main_channel = bot.command_channel = channel
        bot.auto_oq_enabled = bot.auto_oh_enabled = bot.auto_oc_enabled = bot.auto_ot_enabled = False
        bot.command_pacer.minimum_delay = bot.command_pacer.maximum_delay = 0
        now = datetime.datetime.now(datetime.timezone.utc)
        _anchor, cycle, _next_cycle, _state = _install_anchored_cycle(
            bot, now + datetime.timedelta(minutes=50), now, remaining=5,
        )
        bot.normal_roll_action_owner.schedule(cycle_id=cycle, now_utc=now)
        bot.auto_rolls_enabled = True
        bot.auto_rolls_limit = 0
        bot.claim_right_available = True
        bot.next_claim_reset_at_utc = now + datetime.timedelta(hours=3)

        async def refreshed(*_args):
            return True

        async def start_rolls(_client, _channel, count, *_args):
            channel.sent.append(f'rolls:{count}')

        async def completed(*_args):
            return None

        schedule = bot._runtime_schedule_owned_normal_roll_action
        callback = closure(schedule, '_schedule_owned_normal_action_callback').cell_contents
        execute = closure(callback, 'execute_owned_normal_roll_action').cell_contents
        closure(execute, 'refresh_status_before_rolls').cell_contents = refreshed
        closure(execute, 'start_roll_commands').cell_contents = start_rolls
        closure(execute, 'complete_owned_normal_roll_transaction').cell_contents = completed
        closure(execute, 'owned_roll_lurker_hold_seconds').cell_contents = lambda: 0
        return bot, channel, cycle, execute

    async def run_batch(self, bot, execute, cycle):
        with mock.patch.object(mudae_bot.BotLogger, 'log') as log:
            await execute(cycle)
        return [call.args[0] for call in log.call_args_list]

    async def test_key_farming_without_daily_rolls_for_keys_says_why(self):
        bot, channel, cycle, execute = self.bot_finishing_batch()
        bot.key_mode = True
        bot.auto_rolls_in_key_mode = False
        lines = await self.run_batch(bot, execute, cycle)
        self.assertEqual(channel.sent, ['rolls:5'])
        self.assertIn(
            'Auto $rolls not used: Key Farming Mode is on and Use Daily Rolls for Keys is off.', lines,
        )

    async def test_claim_hour_only_says_why(self):
        bot, channel, cycle, execute = self.bot_finishing_batch()
        bot.auto_rolls_only_claim_hour = True
        lines = await self.run_batch(bot, execute, cycle)
        self.assertTrue(any('Only Use Daily Rolls in Claim Hour' in line for line in lines))

    async def test_no_reason_logged_without_a_claim(self):
        bot, channel, cycle, execute = self.bot_finishing_batch()
        bot.key_mode = True
        bot.claim_right_available = False
        lines = await self.run_batch(bot, execute, cycle)
        self.assertFalse(any(line.startswith('Auto $rolls not used') for line in lines))


if __name__ == '__main__':
    unittest.main()
