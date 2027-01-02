import datetime
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.runtime import get_normal_roll_cycle_state, is_tu_still_required
from mudae_core.status import clear_status_dirty, mark_status_dirty, status_dirty_fields
from tests.test_roll_window_production import _build_runtime, _Channel


SNAPSHOT = (
    'You can claim now!\nNext claim reset in **60** min.\n'
    'You have **10** rolls left. Next rolls reset in **60** min.\n'
    '$rt is available!\nPower: **90%**\nEach kakera reaction consumes 100%\n'
    '2 $dk available\n$daily is on cooldown.\n$p is unavailable.\n7/20 buttons clicked.'
)


class ScheduledDkWakeTests(unittest.IsolatedAsyncioTestCase):
    """A scheduled $dk must go out at its minute even while rolls wait for their reset."""

    def waiting_bot(self, last_window=None):
        bot = _build_runtime()
        channel = _Channel(bot.target_channel_id)
        bot._main_channel = channel
        bot.rolling_enabled = True
        bot.auto_dk_enabled = True
        bot.dk_power_management = False
        bot.auto_p_enabled = False
        bot.dk_stock_count = 2
        bot.dk_schedule_time = '00:00'
        bot._last_scheduled_dk_window = last_window
        bot.current_roll_cycle_id = ('roll', 1, 1)
        bot.normal_roll_action_owner.state = 'pending'
        bot.normal_roll_action_owner.cycle_id = bot.current_roll_cycle_id
        # The rolls are counted and simply wait for their reset: the routine $tu is muted.
        state = get_normal_roll_cycle_state(bot, bot.current_roll_cycle_id)
        state.remaining = 0
        state.remaining_authoritative = True
        bot.last_tu_snapshot_complete = True
        bot.last_tu_query_utc = datetime.datetime.now(datetime.timezone.utc)
        bot._pre_roll_status_required = False
        bot.command_pacer.minimum_delay = bot.command_pacer.maximum_delay = 0
        clear_status_dirty(bot)
        mark_status_dirty(bot, {'dk'}, reason='dk-schedule', urgent=True)

        async def send(content, **kwargs):
            channel.sent.append(content)
            if content == '$tu':
                bot._tu_response_future.set_result(SNAPSHOT)
            return SimpleNamespace(id=len(channel.sent), created_at=datetime.datetime.now(datetime.timezone.utc))

        channel.send = send
        return bot, channel

    async def run_status(self, bot, channel):
        with mock.patch.object(mudae_bot, '_tu_interval_coordinator', GlobalIntervalCoordinator()), \
                mock.patch.object(mudae_bot, 'pause_interruptible_sleep', mock.AsyncMock(return_value=True)), \
                mock.patch.object(mudae_bot.BotLogger, 'log'):
            await bot._runtime_check_status(bot, channel, '$', proceed_to_rolls=False)

    async def test_due_schedule_sends_dk_while_a_roll_action_is_pending(self):
        # Reported: with two daily times the bot held the $dk past its minute and the
        # half-power reactions were missed, because the pending roll action muted the $tu.
        # The stock is known, so the $dk goes out at its minute and costs no $tu.
        bot, channel = self.waiting_bot()
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, ['$dk'])
        self.assertIsNotNone(bot._last_scheduled_dk_window)

    async def test_due_schedule_is_not_muted_by_a_pending_private_roll_count_sync(self):
        # A pending private roll count sync (which may only run with the next roll
        # reset) must not hold back the $dk whose minute has come.
        bot, channel = self.waiting_bot()
        bot._roll_count_sync_cycle_id = bot.current_roll_cycle_id
        bot._roll_count_sync_handle = mock.Mock(cancelled=mock.Mock(return_value=False))
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, ['$dk'])

    def test_runtime_gate_lets_a_due_dk_through_the_private_sync_but_not_an_executing_owner(self):
        bot, _channel = self.waiting_bot()
        bot._roll_count_sync_cycle_id = bot.current_roll_cycle_id
        bot._roll_count_sync_handle = mock.Mock(cancelled=mock.Mock(return_value=False))
        bot._scheduled_dk_wake_due = lambda: True
        required, reason = is_tu_still_required(bot)
        self.assertNotEqual(reason, 'private-roll-count-sync-pending')
        self.assertNotEqual(reason, 'policy-suppress-routine')
        bot._scheduled_dk_wake_due = lambda: False
        self.assertEqual(is_tu_still_required(bot), (False, 'policy-suppress-routine'))
        # The executing owner keeps its own $tu (the reconciliation path): no dk bypass there.
        bot.normal_roll_action_owner.state = 'executing'
        bot._scheduled_dk_wake_due = lambda: True
        self.assertEqual(is_tu_still_required(bot)[1], 'policy-defer-executing')

    async def test_due_schedule_sends_dk_when_its_cooldown_ended_since_the_last_tu(self):
        # The last $tu showed the $dk on cooldown with its time: once that is over the
        # due wake sends it, without a $tu and without waiting for the next roll reset.
        bot, channel = self.waiting_bot()
        bot.dk_stock_count = 0
        bot._next_dk_at_utc = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, ['$dk'])
        self.assertIsNotNone(bot._last_scheduled_dk_window)

    async def test_dk_still_on_cooldown_costs_nothing_and_rearms_the_wake(self):
        bot, channel = self.waiting_bot()
        bot.dk_stock_count = 0
        bot._next_dk_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=190)
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, [])
        self.assertIsNone(bot._last_scheduled_dk_window)
        # No "dk" demand is left, so the wake does not force another $tu.
        self.assertNotIn('dk', status_dirty_fields(bot))
        self.assertIsNotNone(bot._dk_schedule_wake_handle)
        bot._dk_schedule_wake_handle.cancel()

    async def test_known_cooldown_outlasts_next_schedule(self):
        bot, channel = self.waiting_bot()
        bot.dk_stock_count = 0
        bot._next_dk_at_utc = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=143)
        local_now = datetime.datetime.now().astimezone().replace(hour=12, minute=0, second=0)
        bot.dk_schedule_time = '12:00,12:05'
        with mock.patch.object(mudae_bot, 'dk_schedule_now', return_value=local_now):
            await self.run_status(bot, channel)
        self.addCleanup(bot._dk_schedule_wake_handle.cancel)
        self.assertEqual(channel.sent, [])
        self.assertGreater((bot._dk_schedule_wake_at - local_now).total_seconds(), 142 * 60)

    async def test_used_schedule_window_keeps_the_routine_tu_muted(self):
        local_now = datetime.datetime.now().astimezone()
        used = mudae_bot.scheduled_dk_window_if_due('00:00', local_now)
        bot, channel = self.waiting_bot(last_window=used)
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, [])


class PlayerStatusCheckTests(ScheduledDkWakeTests):
    """A $tu the player sent by hand, or the T key, is used even while the routine $tu is muted."""

    def muted_bot(self):
        used = mudae_bot.scheduled_dk_window_if_due('00:00', datetime.datetime.now().astimezone())
        return self.waiting_bot(last_window=used)

    async def test_hand_sent_tu_is_read_without_another_tu(self):
        bot, channel = self.muted_bot()
        bot.rolls_left = 0
        bot._manual_tu_snapshot = (f'**{bot.user.name}**, ' + SNAPSHOT, time.monotonic())
        await self.run_status(bot, channel)
        self.assertNotIn('$tu', channel.sent)
        self.assertIsNone(bot._manual_tu_snapshot)
        self.assertEqual(bot.rolls_left, 10)

    async def test_hand_sent_tu_power_is_used_without_another_tu(self):
        # Reported on 5.3.13: the bot read the player's $tu, then threw its power
        # away as stale and sent its own $tu two seconds later.
        bot, channel = self.muted_bot()
        bot.current_dk_power = 10
        bot._manual_tu_snapshot = (
            f'**{bot.user.name}**, ' + SNAPSHOT, time.monotonic(), bot.dk_power_revision,
        )
        await self.run_status(bot, channel)
        self.assertNotIn('$tu', channel.sent)
        self.assertEqual(bot.current_dk_power, 90)
        self.assertNotIn('power-changed-during-tu', mudae_bot.status_refresh_reasons(bot))

    async def test_hand_sent_tu_power_is_ignored_after_a_kakera_click(self):
        bot, channel = self.muted_bot()
        bot.current_dk_power = 10
        bot._manual_tu_snapshot = (
            f'**{bot.user.name}**, ' + SNAPSHOT, time.monotonic(), bot.dk_power_revision,
        )
        bot.dk_power_revision += 1
        await self.run_status(bot, channel)
        self.assertEqual(bot.current_dk_power, 10)
        self.assertNotIn('$tu', channel.sent)  # the counted power goes on

    async def test_old_hand_sent_tu_is_ignored(self):
        bot, channel = self.muted_bot()
        stale = time.monotonic() - mudae_bot.MANUAL_TU_MAX_AGE_SECONDS - 1
        bot._manual_tu_snapshot = (SNAPSHOT, stale)
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent, [])

    async def test_keyboard_request_sends_tu_once(self):
        bot, channel = self.muted_bot()
        bot._forced_tu_requested = True
        await self.run_status(bot, channel)
        self.assertEqual(channel.sent[:1], ['$tu'])
        self.assertFalse(bot._forced_tu_requested)


if __name__ == '__main__':
    unittest.main()
