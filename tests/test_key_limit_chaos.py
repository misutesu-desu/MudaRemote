"""Kakera on rolls after the hourly key limit, where Mudae hides the key count."""

import unittest
from unittest import mock

import mudae_bot
from mudae_core.key_limit import MAX_REMEMBERED_CHAOS_CHARACTERS, ChaosKeyMemory
from tests.test_kakera_snipe_ownership import _build_roll_message, _create_test_client


LIMIT_LINE = "\n❌ (You reached the limit of 2,200 keys per hour!)"
CHAOS_LINE = "\n<:chaoskey:123> (**1,250**)"


class KeyLimitChaosTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client, self.channel = _create_test_client(
            rolling_enabled=True, immediate_kakera_click_preset=True,
            only_chaos=True, pause_on_key_limit=False,
        )
        self.client.is_actively_rolling = True
        self.client.dk_consumption = 40
        self.client.kakera_emojis = []
        self.client.chaos_emojis = ["kakeraY", "kakeraP"]
        self.next_id = 7000

    async def roll(self, name, line, emoji="kakeraY", owner=None):
        self.next_id += 1
        user = self.client.user
        owner_id, owner_name = owner or (user.id, user.name)
        message, button = _build_roll_message(
            self.channel, self.next_id, owner_id, owner_name, emoji, client=self.client,
        )
        message.embeds[0].author.name = name
        message.embeds[0].description += line
        with mock.patch.object(mudae_bot, "pause_interruptible_sleep", mock.AsyncMock(return_value=True)):
            await self.client.events["on_message"](message)
        return button

    async def test_known_chaos_character_is_still_collected_after_the_limit(self):
        await self.roll("Anna Anjou", CHAOS_LINE)
        button = await self.roll("Anna Anjou", LIMIT_LINE)
        button.click.assert_awaited_once()

    async def test_manual_roll_of_a_known_chaos_character_is_collected_after_the_limit(self):
        self.client.is_actively_rolling = False
        await self.roll("Anna Anjou", CHAOS_LINE)
        button = await self.roll("Anna Anjou", LIMIT_LINE)
        button.click.assert_awaited_once()

    async def test_unknown_character_stays_blocked_for_paid_kakera(self):
        button = await self.roll("Anna Anjou", LIMIT_LINE)
        button.click.assert_not_awaited()

    async def test_free_purple_of_an_unknown_character_follows_the_chaos_colours(self):
        button = await self.roll("Anna Anjou", LIMIT_LINE, "kakeraP")
        button.click.assert_awaited_once()

    async def test_purple_that_no_list_selects_is_left_alone(self):
        self.client.chaos_emojis = ["kakeraY"]
        button = await self.roll("Anna Anjou", LIMIT_LINE, "kakeraP")
        button.click.assert_not_awaited()

    async def test_card_without_the_limit_line_is_not_taken_from_memory(self):
        await self.roll("Anna Anjou", CHAOS_LINE)
        button = await self.roll("Anna Anjou", "")
        button.click.assert_not_awaited()

    async def test_character_that_dropped_below_ten_keys_is_forgotten(self):
        await self.roll("Anna Anjou", CHAOS_LINE)
        await self.roll("Anna Anjou", "\n<:key:123> (**2**)")
        button = await self.roll("Anna Anjou", LIMIT_LINE)
        button.click.assert_not_awaited()

    async def test_keys_on_the_roll_of_another_player_are_not_remembered(self):
        await self.roll("Anna Anjou", CHAOS_LINE, owner=(987654, "someone-else"))
        button = await self.roll("Anna Anjou", LIMIT_LINE)
        button.click.assert_not_awaited()


class ChaosKeyMemoryTests(unittest.TestCase):
    def test_memory_keeps_the_newest_characters_only(self):
        memory = ChaosKeyMemory()
        for index in range(MAX_REMEMBERED_CHAOS_CHARACTERS + 1):
            memory.observe("Character {}".format(index), True)
        self.assertFalse(memory.knows("Character 0"))
        self.assertTrue(memory.knows("character 1"))
        self.assertTrue(memory.knows("Character {}".format(MAX_REMEMBERED_CHAOS_CHARACTERS)))


if __name__ == "__main__":
    unittest.main()
