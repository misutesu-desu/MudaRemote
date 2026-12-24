"""A main account went silent for hours after an unacknowledged $rolls.

The batch ran across the roll reset, so the new cycle armed a private roll-count
sync. Mudae then gave no ✅ for the Auto $rolls item. The owner stayed
"executing" until a reconciliation $tu, the private sync re-armed itself every
10 s while the owner was executing, and the status loop held every $tu back
while that sync was armed: nobody ever asked $tu again.

Fakes only: no Discord connection is made.
"""

import asyncio
import datetime
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core import loop_watchdog
from mudae_core.runtime import is_tu_still_required
from mudae_core.status import clear_status_dirty, status_refresh_reasons
from tests.test_private_roll_sync_delay import (
    _advance_at_reset,
    _attach_status_channel,
    _create_test_client,
)


_REAL_WAIT_FOR = asyncio.wait_for


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


async def _ack_timeout(awaitable, timeout):
    close = getattr(awaitable, "close", None)
    if callable(close):
        close()
    raise asyncio.TimeoutError


def _profile(preset_name, guild_id, *, user_id=4242):
    """One profile's client; several profiles may share the same account (user id)."""
    client = _create_test_client(
        preset_name=preset_name, user_id=user_id, server_reset_minute=None,
        last_tu_snapshot_complete=False, humanization_enabled=False,
    )
    channel = _attach_status_channel(client)
    channel.guild = SimpleNamespace(id=guild_id)
    channel.snapshot = channel.snapshot.replace("**1** rolls", "**2** rolls").replace(
        "Next rolls reset in **60**", "Next rolls reset in **2**",
    )
    client.auto_rolls_enabled = True
    status = client._runtime_check_status
    wait_cell = status.__closure__[status.__code__.co_freevars.index("humanized_wait_and_proceed")]
    wait_cell.cell_contents = mock.AsyncMock()
    return client, channel


async def _run_batch_then_unacknowledged_rolls(client, channel, *, cross_reset):
    """First status, then the owned batch; Mudae never acknowledges $rolls."""
    send = channel.send
    rolls_seen = []

    async def send_and_maybe_cross_reset(content, **kwargs):
        result = await send(content, **kwargs)
        if content == "$wa":
            rolls_seen.append(content)
            if cross_reset and len(rolls_seen) == 1:
                # The batch is still running when the roll reset arrives.
                _advance_at_reset(client, _utc_now())
        return result

    channel.send = send_and_maybe_cross_reset
    await client._runtime_check_status(client, channel, "$")
    client.loop.close_created_tasks = False
    client._predicted_roll_action_handle.fire()
    with mock.patch.object(mudae_bot.asyncio, "wait_for", new=_ack_timeout):
        await client.loop.created_tasks.pop()
    client.loop.close_created_tasks = True


async def _status_ticks(client, channel, ticks=4):
    """Scheduler ticks; armed timers (private sync, owned action) fire between them, as in real time."""
    client.loop.close_created_tasks = False
    try:
        for _ in range(ticks):
            for handle in (client._roll_count_sync_handle, client._predicted_roll_action_handle):
                if handle is not None:
                    handle.fire()
            while client.loop.created_tasks:
                await client.loop.created_tasks.pop()
            await client._runtime_check_status(client, channel, "$")
    finally:
        client.loop.close_created_tasks = True


def _patched_pacing():
    return (
        mock.patch.object(mudae_bot._tu_interval_coordinator, "reserve", return_value=0),
        mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=mock.AsyncMock(return_value=True)),
    )


class UnacknowledgedRollsStallTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_recovers(self, client, channel):
        self.assertEqual(channel.sent[0], "$tu")
        self.assertEqual(channel.sent[-1], "$rolls")
        self.assertEqual(channel.sent.count("$tu"), 1)
        owner = client.normal_roll_action_owner
        self.assertEqual(owner.state, "executing")
        self.assertEqual(client._auto_rolls_ack_ambiguous_cycle_id, owner.cycle_id)
        await _status_ticks(client, channel)
        # The reconciliation $tu went out once and released the old batch.
        self.assertEqual(channel.sent.count("$tu"), 2, channel.sent)
        self.assertEqual(channel.sent.count("$rolls"), 1)
        self.assertNotEqual(client.normal_roll_action_owner.state, "executing")
        self.assertIsNone(client._auto_rolls_ack_ambiguous_cycle_id)

    async def test_two_profiles_of_one_account_both_reconcile_after_unacknowledged_rolls(self):
        healthy, healthy_channel = _profile("profile-a", guild_id=111)
        stalled, stalled_channel = _profile("profile-b", guild_id=222)
        self.assertEqual(healthy.user.id, stalled.user.id)
        pacing, sleep = _patched_pacing()
        with pacing, sleep:
            await _run_batch_then_unacknowledged_rolls(healthy, healthy_channel, cross_reset=False)
            await _run_batch_then_unacknowledged_rolls(stalled, stalled_channel, cross_reset=True)
            await self._assert_recovers(healthy, healthy_channel)
            await self._assert_recovers(stalled, stalled_channel)

    async def test_private_sync_does_not_rearm_while_owner_only_awaits_its_tu(self):
        client, channel = _profile("profile-b", guild_id=222)
        pacing, sleep = _patched_pacing()
        with pacing, sleep:
            await _run_batch_then_unacknowledged_rolls(client, channel, cross_reset=True)
            handle = client._roll_count_sync_handle
            self.assertIsNotNone(handle)
            armed = len(client.loop.handles)
            handle.fire()
        self.assertIsNone(client._roll_count_sync_handle)
        self.assertEqual(len(client.loop.handles), armed)  # no 10 s re-arm
        self.assertEqual(client._roll_count_sync_requested_cycle_id, client.current_roll_cycle_id)
        self.assertIn("private-roll-count-sync", status_refresh_reasons(client))

    async def test_reconciliation_tu_is_required_while_private_sync_is_armed(self):
        client, channel = _profile("profile-b", guild_id=222)
        pacing, sleep = _patched_pacing()
        with pacing, sleep:
            await _run_batch_then_unacknowledged_rolls(client, channel, cross_reset=True)
        self.assertIsNotNone(client._roll_count_sync_handle)
        required, reason = is_tu_still_required(client, proceed_to_rolls=True)
        self.assertTrue(required, reason)
        self.assertIn("auto-rolls-ack-ambiguous", reason)

    async def test_running_batch_still_defers_private_sync(self):
        client, channel = _profile("profile-b", guild_id=222)
        pacing, sleep = _patched_pacing()
        with pacing, sleep:
            await _run_batch_then_unacknowledged_rolls(client, channel, cross_reset=True)
        # Same state, but the batch is genuinely running (no Auto $rolls pending).
        client._auto_rolls_ack_ambiguous_cycle_id = None
        armed = len(client.loop.handles)
        client._roll_count_sync_handle.fire()
        self.assertEqual(len(client.loop.handles), armed + 1)
        self.assertEqual(client.loop.handles[-1].delay, 10.0)
        required, reason = is_tu_still_required(client, proceed_to_rolls=True)
        self.assertFalse(required)


class TuReplyDeadlineTests(unittest.IsolatedAsyncioTestCase):
    """A lost $tu reply or a hung send ends in one WARN line and a backoff, never a hang."""

    def _client(self):
        client = _create_test_client(
            preset_name="profile-b", user_id=4242, server_reset_minute=None,
            last_tu_snapshot_complete=False, humanization_enabled=False,
        )
        channel = _attach_status_channel(client)
        return client, channel

    async def test_reply_consumed_elsewhere_logs_one_warning_and_backs_off(self):
        client, channel = self._client()
        other_profile_futures = []

        async def send_reply_goes_elsewhere(content, **_kwargs):
            channel.sent.append(content)
            # The same account's other profile takes the reply; ours never resolves.
            other_profile_futures.append(content)
            return SimpleNamespace(id=len(channel.sent), created_at=_utc_now())

        channel.send = send_reply_goes_elsewhere
        real_wait_for = _REAL_WAIT_FOR

        async def quick_wait_for(awaitable, timeout):
            # Only the reply waits (5.5 s, 8 s) are shortened, not the send deadline.
            return await real_wait_for(awaitable, 0.01 if timeout < 10 else timeout)

        logs = []
        pacing, sleep = _patched_pacing()
        with pacing, sleep, \
                mock.patch.object(mudae_bot.asyncio, "wait_for", new=quick_wait_for), \
                mock.patch.object(mudae_bot.BotLogger, "log", side_effect=lambda m, *a, **k: logs.append((m, a))):
            await _REAL_WAIT_FOR(client._runtime_check_status(client, channel, "$"), 5)
        warnings = [m for m, a in logs if m.startswith("No reply to $tu after") and a[1:2] == ("WARN",)]
        self.assertEqual(len(warnings), 1, logs)
        self.assertIn("trying again in", warnings[0])
        self.assertGreater(mudae_bot.tu_retry_wait(client), 0)
        self.assertEqual(channel.sent, ["$tu", "$tu"])  # two attempts, then back off
        self.assertFalse(client.is_processing_cycle)
        self.assertIsNone(client._tu_response_future)

    async def test_hung_send_is_cut_off_with_the_same_warning(self):
        client, channel = self._client()
        never = asyncio.Event()

        async def hung_send(content, **_kwargs):
            channel.sent.append(content)
            await never.wait()

        channel.send = hung_send
        logs = []
        pacing, sleep = _patched_pacing()
        with pacing, sleep, \
                mock.patch.object(mudae_bot, "TU_SEND_TIMEOUT_SECONDS", 0.05), \
                mock.patch.object(mudae_bot.BotLogger, "log", side_effect=lambda m, *a, **k: logs.append((m, a))):
            await _REAL_WAIT_FOR(client._runtime_check_status(client, channel, "$"), 5)
        warnings = [m for m, a in logs if m.startswith("No reply to $tu after")]
        self.assertEqual(len(warnings), 1, logs)
        self.assertGreater(mudae_bot.tu_retry_wait(client), 0)
        self.assertFalse(client._tu_in_flight)
        self.assertFalse(client.tu_lock.locked())
        self.assertFalse(client.is_processing_cycle)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LoopProgressTests(unittest.TestCase):
    def test_stalled_only_after_grace_past_the_announced_deadline(self):
        clock = _Clock()
        progress = loop_watchdog.LoopProgress(clock=clock)
        self.assertFalse(progress.is_stalled(10))  # never marked
        progress.mark(120.0, "announced-wait")
        clock.now += 120.0 + 9 * 60.0
        self.assertFalse(progress.is_stalled(10))
        clock.now += 61.0
        self.assertTrue(progress.is_stalled(10))
        self.assertAlmostEqual(progress.overdue_seconds(), 10 * 60.0 + 1.0)
        progress.mark()
        self.assertFalse(progress.is_stalled(10))

    def test_a_later_known_wait_postpones_the_stall(self):
        clock = _Clock()
        progress = loop_watchdog.LoopProgress(clock=clock)
        progress.mark(0.0)
        clock.now += 11 * 60.0
        self.assertTrue(progress.is_stalled(10))
        self.assertFalse(progress.is_stalled(10, extra_deadline=clock.now - 60.0))

    def test_known_wait_deadline_per_owner_state(self):
        now = _utc_now()
        later = now + datetime.timedelta(minutes=30)
        latest = now + datetime.timedelta(minutes=50)
        kwargs = dict(owner_deadline_utc=later, next_claim_reset_at_utc=latest, roll_reset_at_utc=latest)
        self.assertEqual(loop_watchdog.known_wait_deadline_utc(owner_state="pending", **kwargs), later)
        self.assertEqual(loop_watchdog.known_wait_deadline_utc(owner_state="waiting_claim", **kwargs), latest)
        self.assertEqual(loop_watchdog.known_wait_deadline_utc(owner_state="deferred_window", **kwargs), latest)
        # A batch that is executing has no quiet wait: each roll reports progress.
        self.assertIsNone(loop_watchdog.known_wait_deadline_utc(owner_state="executing", **kwargs))

    def test_stall_minutes_setting_is_bounded(self):
        self.assertEqual(loop_watchdog.stall_minutes_setting(None), 10.0)
        self.assertEqual(loop_watchdog.stall_minutes_setting("x"), 10.0)
        self.assertEqual(loop_watchdog.stall_minutes_setting(0), loop_watchdog.MIN_STALL_MINUTES)
        self.assertEqual(loop_watchdog.stall_minutes_setting(10000), loop_watchdog.MAX_STALL_MINUTES)
        self.assertEqual(loop_watchdog.stall_minutes_setting("15"), 15.0)


class _FakeTask:
    def __init__(self):
        self.cancelled_ = False

    def done(self):
        return self.cancelled_

    def cancel(self):
        self.cancelled_ = True


class MainLoopWatchdogTests(unittest.IsolatedAsyncioTestCase):
    def _client(self, account_index=1):
        client = _create_test_client(
            preset_name="profile-b", user_id=4242, server_reset_minute=None,
            humanization_enabled=False,
        )
        client.account_index = account_index
        channel = _attach_status_channel(client)
        clock = _Clock()
        client._loop_progress = loop_watchdog.LoopProgress(clock=clock)
        client._loop_progress.mark(0.0, "loop-start")
        client._main_loop_task = _FakeTask()
        return client, channel, clock

    def _check(self, client):
        logs = []
        with mock.patch.object(mudae_bot.BotLogger, "log", side_effect=lambda m, *a, **k: logs.append((m, a))):
            restarted = client._check_main_loop_progress()
        return restarted, [m for m, a in logs if a[1:2] == ("WARN",)]

    def test_quiet_loop_inside_its_deadline_is_left_alone(self):
        client, _channel, clock = self._client()
        clock.now += 9 * 60.0
        restarted, warnings = self._check(client)
        self.assertFalse(restarted)
        self.assertEqual(warnings, [])

    def test_stuck_executing_owner_restarts_only_this_accounts_loop(self):
        for account_index in (1, 2):  # main and alt run the same loop
            with self.subTest(account_index=account_index):
                client, channel, clock = self._client(account_index)
                cycle = ("roll", 1, 0)
                client.current_roll_cycle_id = cycle
                owner = client.normal_roll_action_owner
                owner.schedule(cycle_id=cycle, now_utc=_utc_now())
                owner.start(cycle)
                action_task = _FakeTask()
                client._owned_normal_action_task = action_task
                client._roll_count_sync_handle = client.loop.call_later(10.0, lambda: None)
                client._roll_count_sync_cycle_id = cycle
                old_loop = client._main_loop_task
                clock.now += 11 * 60.0

                restarted, warnings = self._check(client)

                self.assertTrue(restarted)
                self.assertEqual(len(warnings), 1)
                self.assertIn("restarting this account's loop", warnings[0])
                self.assertTrue(old_loop.cancelled_)
                self.assertTrue(action_task.cancelled_)
                self.assertEqual(owner.state, "pending")
                self.assertIsNone(client._roll_count_sync_handle)
                self.assertIn("loop-watchdog", status_refresh_reasons(client))
                # A new loop was started for this client (fake loop records it).
                self.assertTrue(any(
                    getattr(c, "__name__", "") == "main_status_loop"
                    or "main_status_loop" in getattr(getattr(c, "cr_code", None), "co_name", "")
                    for c in client.loop.created_tasks
                ))
                # Once restarted, it does not fire again straight away.
                restarted_again, _ = self._check(client)
                self.assertFalse(restarted_again)

    def test_owner_awaiting_auto_rolls_tu_is_kept_and_its_tu_is_unblocked(self):
        client, _channel, clock = self._client()
        cycle = ("roll", 1, 0)
        client.current_roll_cycle_id = cycle
        owner = client.normal_roll_action_owner
        owner.schedule(cycle_id=cycle, now_utc=_utc_now())
        owner.start(cycle)
        client._auto_rolls_ack_ambiguous_cycle_id = cycle
        client._roll_count_sync_handle = client.loop.call_later(10.0, lambda: None)
        client._roll_count_sync_cycle_id = cycle
        clock.now += 11 * 60.0
        restarted, _ = self._check(client)
        self.assertTrue(restarted)
        self.assertEqual(owner.state, "executing")  # the reconciliation $tu settles it
        self.assertIsNone(client._roll_count_sync_handle)
        required, reason = is_tu_still_required(client, proceed_to_rolls=True)
        self.assertTrue(required, reason)

    def test_pending_action_waiting_for_its_start_time_is_not_a_stall(self):
        client, _channel, clock = self._client()
        cycle = ("roll", 1, 0)
        owner = client.normal_roll_action_owner
        owner.schedule(cycle_id=cycle, now_utc=_utc_now())
        owner.deadline_utc = _utc_now() + datetime.timedelta(minutes=30)
        clock.now += 20 * 60.0
        restarted, _ = self._check(client)
        self.assertFalse(restarted)

    def test_paused_or_rolling_disabled_accounts_are_exempt_and_restart_the_clock(self):
        for attribute, value in (("is_paused", True), ("rolling_enabled", False)):
            with self.subTest(attribute=attribute):
                client, _channel, clock = self._client()
                setattr(client, attribute, value)
                clock.now += 60 * 60.0
                restarted, warnings = self._check(client)
                self.assertFalse(restarted)
                self.assertEqual(warnings, [])
                self.assertEqual(client._loop_progress.overdue_seconds(), 0.0)

    async def test_quiet_loop_during_a_rolls_only_key_limit_pause_is_not_a_stall(self):
        client, _channel, clock = self._client()
        client.loop.close_created_tasks = False
        clock.now += 11 * 60.0
        self._check(client)
        loop = next(c for c in client.loop.created_tasks if getattr(c, "__name__", "") == "main_status_loop")
        client._main_loop_task = _FakeTask()  # the fake loop returns no task
        client.rolling_enabled = True
        client.rolls_left = 5
        client.key_limit_hit = True
        client.key_limit_pause_scope = "rolls only"
        clear_status_dirty(client)
        client.last_tu_snapshot_complete = True
        client.last_tu_query_utc = _utc_now()
        queries = client.tu_query_count
        rounds = []

        async def sleep(_seconds):
            rounds.append(1)
            if len(rounds) == 2:
                raise asyncio.CancelledError
            clock.now += 11 * 60.0

        with mock.patch.object(mudae_bot.asyncio, "sleep", sleep), \
                mock.patch.object(mudae_bot.BotLogger, "log"):
            await loop
        self.assertEqual(client.tu_query_count, queries)
        restarted, warnings = self._check(client)
        self.assertFalse(restarted)
        self.assertEqual(warnings, [])

    def test_loop_that_never_started_is_not_restarted(self):
        client, _channel, clock = self._client()
        client._main_loop_task = None
        clock.now += 60 * 60.0
        restarted, _ = self._check(client)
        self.assertFalse(restarted)


if __name__ == "__main__":
    unittest.main()
