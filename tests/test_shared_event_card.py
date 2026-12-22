import asyncio
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core.runtime import can_clear_roll_status_after_exact_batch
from mudae_core.status import status_dirty_fields, status_refresh_reasons
from tests.test_kakera_snipe_ownership import _build_roll_message
from tests.test_roll_window_production import _build_runtime


class SharedEventCardTests(unittest.IsolatedAsyncioTestCase):
    """Every account may click an event card, and the bonus rolls are read with $tu."""

    def setUp(self):
        for target, name, value in (
            (mudae_bot, "_claim_coordinator", mudae_bot.ClaimCoordinator()),
            (mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)),
            (mudae_bot.BotLogger, "log", mock.Mock()),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _client(self, user_id, **preset):
        client = _build_runtime(**preset)
        client.loop = asyncio.get_running_loop()
        client.user = SimpleNamespace(id=user_id, name=f"u{user_id}", display_name=f"u{user_id}", global_name=None)
        client.claim_emojis = ["heart"]
        client.command_pacer.minimum_delay = client.command_pacer.maximum_delay = 0
        claim = dict(zip(client._runtime_claim_character.__code__.co_freevars,
                         client._runtime_claim_character.__closure__))

        async def verify(*_args):
            await asyncio.sleep(0.05)  # Keep the claim open while the other account sees the card.
            return mudae_bot.ClaimOutcome.INCONCLUSIVE

        claim["verify_snipe_outcome"].cell_contents = verify
        client._status_dirty_fields = set()
        client._status_refresh_reasons = set()
        client.desync_detected = False
        return client

    def _card(self, emoji="chocolate", description="Christmas Art Contest 2026 - Click\non me, it's free!", style=2):
        channel = SimpleNamespace(id=123, guild=SimpleNamespace(id=1, get_member=lambda _: None))
        message, button = _build_roll_message(channel, 94001, 7, "u7", emoji)
        message.embeds[0].description = f"{description}\n**167**<:kakera:123>"
        message.mentions, message.reference, message.guild = [], None, channel.guild
        button.style.value = style
        return message, button

    async def _show(self, clients, **card):
        cards = [self._card(**card) for _ in clients]
        await asyncio.gather(*(client.events['on_message'](message) for client, (message, _) in zip(clients, cards)))
        return [button.click.await_count for _, button in cards]

    async def test_every_account_clicks_and_asks_for_its_own_rolls(self):
        clients = [self._client(7), self._client(8), self._client(9, rolling=False)]
        self.assertEqual(await self._show(clients), [1, 1, 1])
        for client in clients[:2]:
            self.assertEqual(status_dirty_fields(client), {"rolls"})
            self.assertEqual(status_refresh_reasons(client), ["event-card-bonus"])
        self.assertEqual(status_refresh_reasons(clients[2]), [])

    async def test_the_request_survives_a_roll_batch_in_progress(self):
        client = self._client(7)
        client.is_actively_rolling = True
        await self._show([client])
        self.assertFalse(can_clear_roll_status_after_exact_batch(
            client, logical_roll_cycle_id=None,
            deferred_status_fields=client._roll_batch_deferred_status_fields & status_dirty_fields(client),
        ))

    async def test_a_green_claim_button_still_goes_to_one_account(self):
        clients = [self._client(7), self._client(8)]
        clicks = await self._show(clients, emoji="heart", description="Re:Zero", style=3)
        self.assertEqual(sum(clicks), 1)
        for client in clients:
            self.assertEqual(status_refresh_reasons(client), [])


if __name__ == "__main__":
    unittest.main()
