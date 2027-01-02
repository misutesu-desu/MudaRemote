import datetime
import unittest
from unittest import mock

import mudae_bot
from mudae_core import get_normal_roll_cycle_state
from tests.test_private_roll_sync_delay import _attach_status_channel, _create_test_client


def _minutes(value):
    return datetime.timedelta(minutes=value)


class IdleStatusRefreshTests(unittest.IsolatedAsyncioTestCase):
    """An idle account waits for its known roll reset instead of a half-hour $tu."""

    def _idle_client(self, *, age, reset_in):
        client = _create_test_client(server_reset_minute=None, humanization_enabled=False)
        channel = _attach_status_channel(client)
        now = datetime.datetime.now(datetime.timezone.utc)
        boundary = now + _minutes(reset_in)
        client.roll_reset_anchor.observe(boundary, now)
        client.roll_reset_at_utc = boundary
        client.current_roll_cycle_id = client.roll_reset_anchor.cycle_id_for_boundary(-1)
        state = get_normal_roll_cycle_state(client, client.current_roll_cycle_id)
        state.remaining = 0
        state.remaining_authoritative = True
        client.rolls_left = 0
        client.claim_right_available = True
        client.next_claim_reset_at_utc = now + _minutes(150)
        client.last_tu_query_utc = now - _minutes(age)
        return client, channel, now

    async def _wait_reasons(self, client, channel):
        status = client._runtime_check_status
        wait_cell = status.__closure__[status.__code__.co_freevars.index("humanized_wait_and_proceed")]
        original, wait = wait_cell.cell_contents, mock.AsyncMock()
        wait_cell.cell_contents = wait
        try:
            with mock.patch.object(mudae_bot._tu_interval_coordinator, "reserve", return_value=0), \
                    mock.patch.object(mudae_bot, "pause_interruptible_sleep", new=mock.AsyncMock(return_value=True)):
                await status(client, channel, "$")
        finally:
            wait_cell.cell_contents = original
        return [call.args[3] for call in wait.await_args_list]

    async def test_old_snapshot_lasts_until_the_roll_reset(self):
        client, _channel, now = self._idle_client(age=31, reset_in=25)
        self.assertEqual(client._runtime_is_tu_still_required(client), (False, "cached-status-valid"))
        with mock.patch.object(client, "last_tu_query_utc", now - _minutes(40)):
            self.assertTrue(client._runtime_is_tu_still_required(client)[0])

    async def test_idle_wait_goes_to_the_roll_reset(self):
        for age in (1, 31):
            with self.subTest(age=age):
                client, channel, _now = self._idle_client(age=age, reset_in=25 if age == 31 else 50)
                self.assertEqual(await self._wait_reasons(client, channel), ["rolls replenishment"])
                self.assertEqual(channel.sent, [])

    async def test_returning_rt_ends_the_snapshot(self):
        client, _channel, now = self._idle_client(age=31, reset_in=25)
        client.rt_available = False
        client.rt_available_at_utc = now - datetime.timedelta(seconds=1)
        self.assertTrue(client._runtime_is_tu_still_required(client)[0])

    async def test_lurker_panic_window_ends_the_snapshot(self):
        client, _channel, now = self._idle_client(age=31, reset_in=25)
        client.lurker_mode = True
        client._panic_lead_minutes = lambda: 30
        self.assertFalse(client._runtime_is_tu_still_required(client)[0])
        client.next_claim_reset_at_utc = now + _minutes(25)
        self.assertTrue(client._runtime_is_tu_still_required(client)[0])


if __name__ == "__main__":
    unittest.main()
