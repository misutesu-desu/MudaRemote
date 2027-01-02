import asyncio
import datetime
import inspect
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core import (
    GlobalIntervalCoordinator, apply_authoritative_roll_remaining,
    clear_status_dirty, get_normal_roll_cycle_state,
)
from tests.test_roll_window_production import _build_runtime, _Channel
from tests.test_kakera_snipe_ownership import _create_test_client, _build_roll_message


class BetaFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_own_roll_perk_eight_spawn_falls_back_to_configured_colors_at_full_price(self):
        """The four-button Perk 8 spawn without the visible marker uses configured colours."""
        client, channel = _create_test_client()
        client.kakera_emojis = ['kakeraO']
        client.chaos_emojis = ['kakeraO']
        client.sphere_perk_emojis = ['kakeraY']
        client.dk_consumption = 36
        message, perk_button = _build_roll_message(
            channel, 1013, client.user.id, client.user.name, client=client,
        )
        message.embeds[0].description += '\n46 <:sp:123> ✅'
        configured_button = None
        for offset in range(3):
            other, other_button = _build_roll_message(
                channel, 2000 + offset, client.user.id, client.user.name,
                kakera_emoji='kakeraO' if offset == 0 else 'kakeraY',
            )
            if offset == 0:
                configured_button = other_button
            message.components[0].children.extend(other.components[0].children)
        async def deliver_result():
            await client.events['on_message'](SimpleNamespace(
                id=3013, channel=channel, author=message.author,
                content='<:kakeraO:123> **snipe-bot +150** ($k)',
                created_at=message.created_at, embeds=[], components=[], interaction=None,
            ))
        perk_button.click.side_effect = deliver_result
        configured_button.click.side_effect = deliver_result
        await client.events['on_message'](message)
        perk_button.click.assert_not_awaited()
        configured_button.click.assert_awaited_once()
        self.assertEqual(client.current_dk_power, 64)

    async def test_own_roll_strict_perk_eight_marker_overrides_colors_at_half_price(self):
        """Only the visible diamond / 2 marker selects Perk 8 colours and halves the price."""
        client, channel = _create_test_client()
        client.kakera_emojis = ['kakeraO']
        client.sphere_perk_emojis = ['kakeraY']
        client.dk_consumption = 36
        message, button = _build_roll_message(
            channel, 1013, client.user.id, client.user.name, client=client,
        )
        message.embeds[0].description += '\n💎 / 2'
        async def deliver_result():
            await client.events['on_message'](SimpleNamespace(
                id=3013, channel=channel, author=message.author,
                content='<:kakeraY:123> **snipe-bot +150** ($k)',
                created_at=message.created_at, embeds=[], components=[], interaction=None,
            ))
        button.click.side_effect = deliver_result
        await client.events['on_message'](message)
        button.click.assert_awaited_once()
        self.assertEqual(client.current_dk_power, 82)

    def _perk_eight_roll(self, marker, **settings):
        client, channel = _create_test_client()
        client.kakera_emojis = ['kakeraO']
        client.sphere_perk_emojis = ['kakeraY']
        client.dk_consumption = 36
        for name, value in settings.items():
            setattr(client, name, value)
        message, button = _build_roll_message(
            channel, 1014, client.user.id, client.user.name, client=client,
        )
        message.embeds[0].description += '\n' + marker

        async def deliver_result():
            await client.events['on_message'](SimpleNamespace(
                id=3014, channel=channel, author=message.author,
                content='<:kakeraY:123> **snipe-bot +150** ($k)',
                created_at=message.created_at, embeds=[], components=[], interaction=None,
            ))

        button.click.side_effect = deliver_result
        return client, message, button

    async def test_own_roll_after_forty_keeps_perk_eight_colors_at_full_price(self):
        """The doubled sphere marker replaces the half price once 40 reactions are used."""
        for only in (False, True):
            with self.subTest(perk_eight_only=only):
                client, message, button = self._perk_eight_roll(
                    '46<:sp:123><:sp:456> ☑️', perk_eight_only=only,
                )
                await client.events['on_message'](message)
                button.click.assert_awaited_once()
                self.assertEqual(client.current_dk_power, 64)

    async def test_only_the_half_price_click_is_made_without_full_power(self):
        for marker, clicks in (('46<:sp:123><:sp:456> ☑️', 0), ('💎 / 2', 1)):
            with self.subTest(marker=marker, blocked_by='power'):
                client, message, button = self._perk_eight_roll(marker, current_dk_power=20)
                await client.events['on_message'](message)
                self.assertEqual(button.click.await_count, clicks)
            with self.subTest(marker=marker, blocked_by='cooldown'):
                client, message, button = self._perk_eight_roll(marker, kakera_react_available=False)
                await client.events['on_message'](message)
                self.assertEqual(button.click.await_count, clicks)

    async def test_key_limit_notice_interrupts_rolling_but_still_collects_notice_and_followup_kakera(self):
        """A key-cap notice stops rolling without discarding that roll's own Kakera."""
        client, channel = _create_test_client(
            rolling_enabled=True, immediate_kakera_click_preset=True,
        )
        client.is_actively_rolling = True
        on_message = client.events['on_message']
        message, button = _build_roll_message(
            channel, 1014, client.user.id, client.user.name, client=client,
        )
        message.embeds[0].description += "\nYou've reached the limit of 1,000 keys!"
        with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
            await on_message(message)
        button.click.assert_awaited_once()
        self.assertTrue(client.key_limit_hit)
        self.assertTrue(client.interrupt_rolling)
        self.assertEqual(client._roll_interrupt_reason, "key-limit")

        followup, followup_button = _build_roll_message(
            channel, 1015, client.user.id, client.user.name, client=client,
        )
        with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
            await on_message(followup)
        followup_button.click.assert_awaited_once()

    async def test_disabled_key_limit_pause_keeps_rolling_and_collecting(self):
        client, channel = _create_test_client(
            rolling_enabled=True, immediate_kakera_click_preset=True,
            pause_on_key_limit=False,
        )
        client.is_actively_rolling = True
        for message_id in (1201, 1202):
            message, button = _build_roll_message(
                channel, message_id, client.user.id, client.user.name, client=client,
            )
            message.embeds[0].description += "\nYou've reached the limit of 2,200 keys!"
            with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
                await client.events["on_message"](message)
            button.click.assert_awaited_once()
            self.assertFalse(client.key_limit_hit)
            self.assertFalse(client.interrupt_rolling)
        self.assertEqual(client._rolls_received, 2)

    async def test_key_limit_recovery_waits_once_then_requests_fresh_status(self):
        client, channel = _create_test_client(rolling_enabled=True)
        client.is_actively_rolling = True
        client._immediate_check_event = asyncio.Event()
        recovery_coroutines = []

        def capture_recovery(coroutine):
            if coroutine.cr_code.co_name == "_key_limit_recovery":
                recovery_coroutines.append(coroutine)
            else:
                coroutine.close()

        with mock.patch.object(client.loop, "create_task", side_effect=capture_recovery):
            for message_id in (1101, 1102):
                message, _ = _build_roll_message(
                    channel, message_id, client.user.id, client.user.name,
                )
                message.components = []
                message.embeds[0].description += "\nYou've reached the limit of 2,200 keys!"
                await client.events["on_message"](message)
        self.addCleanup(lambda: [coroutine.close() for coroutine in recovery_coroutines])
        self.assertEqual(len(recovery_coroutines), 1)
        self.assertTrue(client.key_limit_hit)
        client._immediate_check_event.clear()
        timer_started = asyncio.Event()
        timer_finished = asyncio.Event()

        async def wait_for_recovery(delay):
            self.assertGreaterEqual(delay, 3600)
            self.assertLessEqual(delay, 4200)
            timer_started.set()
            await timer_finished.wait()

        with mock.patch.object(mudae_bot.asyncio, "sleep", side_effect=wait_for_recovery):
            recovery = asyncio.create_task(recovery_coroutines[0])
            await timer_started.wait()
            self.assertTrue(client.key_limit_hit)
            self.assertFalse(client._immediate_check_event.is_set())
            timer_finished.set()
            await recovery
        self.assertFalse(client.key_limit_hit)
        self.assertTrue(client._immediate_check_event.is_set())
        self.assertTrue({"claim", "rolls"}.issubset(mudae_bot.status_dirty_fields(client)))

    async def test_key_limit_notice_matches_configurable_amounts_and_locales(self):
        for notice in (
            "You've reached the limit of 2,200 keys!",
            "Você atingiu o limite de 2.200 chaves!",
            "¡Has alcanzado el límite de 2.200 llaves!",
        ):
            with self.subTest(notice=notice):
                client, channel = _create_test_client(
                    rolling_enabled=True, immediate_kakera_click_preset=True,
                )
                client.is_actively_rolling = True
                message, button = _build_roll_message(
                    channel, 1016, client.user.id, client.user.name, client=client,
                )
                message.embeds[0].description += "\n" + notice
                with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
                    await client.events['on_message'](message)
                button.click.assert_awaited_once()
                self.assertTrue(client.key_limit_hit, notice)
                self.assertTrue(client.interrupt_rolling, notice)

    async def test_key_limit_notice_without_qualifying_keys_does_not_satisfy_chaos_only(self):
        """The key-cap amount alone is not visible key evidence for Chaos Key Only."""
        client, channel = _create_test_client(
            rolling_enabled=True, immediate_kakera_click_preset=True, only_chaos=True,
        )
        client.is_actively_rolling = True
        message, button = _build_roll_message(
            channel, 1017, client.user.id, client.user.name, client=client,
        )
        message.embeds[0].description += "\nYou've reached the limit of 2,200 keys!"
        with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
            await client.events['on_message'](message)
        button.click.assert_not_awaited()
        self.assertTrue(client.key_limit_hit)
        self.assertTrue(client.interrupt_rolling)

    def test_empty_snapshot_does_not_teach_zero_replenishment(self):
        client = _build_runtime()
        cycle = ('roll', 123, 1)
        state = get_normal_roll_cycle_state(client, cycle)
        state.proven_fresh = True
        apply_authoritative_roll_remaining(client, cycle, 0)
        self.assertEqual(state.remaining, 0)
        self.assertFalse(client.normal_roll_replenishment_capacity_confidence)
        apply_authoritative_roll_remaining(client, cycle, 13)
        apply_authoritative_roll_remaining(client, cycle, 0)
        self.assertEqual(client.normal_roll_replenishment_capacity, 13)

    def test_expired_idle_status_requires_refresh_even_with_future_resets(self):
        client = _build_runtime()
        now = datetime.datetime.now(datetime.timezone.utc)
        client.last_tu_snapshot_complete = True
        client.last_tu_query_utc = now - datetime.timedelta(hours=13)
        client.rolls_left = 0
        client.roll_reset_at_utc = now + datetime.timedelta(minutes=50)
        client.next_claim_reset_at_utc = now + datetime.timedelta(hours=2)
        clear_status_dirty(client)
        self.assertTrue(client._runtime_is_tu_still_required(client)[0])
        client.last_tu_query_utc = now
        self.assertFalse(client._runtime_is_tu_still_required(client)[0])

    def test_large_account_queue_does_not_add_fifteen_minutes(self):
        coordinator = GlobalIntervalCoordinator()
        waits = [coordinator.reserve(123, mudae_bot.TU_GLOBAL_INTERVAL_SECONDS, 100)
                 for _ in range(48)]
        self.assertLess(waits[-1], 120)
        self.assertTrue(all(b - a >= 2 for a, b in zip(waits, waits[1:])))

    async def test_bonus_roll_waits_for_live_board_and_pending_bonus_defers_next_game(self):
        client = _build_runtime()
        channel = _Channel()
        client.command_pacer.minimum_delay = 0
        client.command_pacer.maximum_delay = 0
        client._sphere_game_lock = asyncio.Lock()
        send_roll = inspect.getclosurevars(client._runtime_start_roll_commands).nonlocals['send_roll_command']
        run_game = client.sphere_runtime.run_sphere_game
        await client._sphere_game_lock.acquire()
        roll = asyncio.create_task(send_roll(channel, 'wa'))
        try:
            await asyncio.sleep(0)
            self.assertFalse(roll.done())
            self.assertEqual(channel.sent, [])
        finally:
            client._sphere_game_lock.release()
        await asyncio.wait_for(roll, 2)
        self.assertEqual(channel.sent, ['$wa'])
        self.assertFalse(await send_roll(
            channel, 'wa', expected_reset_boundary_utc=datetime.datetime.now(datetime.timezone.utc)
        ))
        self.assertEqual(channel.sent, ['$wa'])
        client._local_extra_rolls_pending = 5
        self.assertFalse(await run_game(channel, 'oh', 1))
        self.assertEqual(channel.sent, ['$wa'])
        self.assertTrue(client._deferred_independent_known_work)


if __name__ == '__main__':
    unittest.main()
