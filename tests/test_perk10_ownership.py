"""Whose Mudae prompt is it: a perk-10 attempt must not answer another player's question."""
import unittest

from mudae_core.bot_reply import BotReply
from mudae_core.perk_upgrade import PerkUpgrader, _Attempt


class _Store:
    def get(self, key, section):
        return None

    def put(self, key, section, value):
        pass


async def _nothing(*args, **kwargs):
    return None


class PromptOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.upgrader = PerkUpgrader(key="1", store=_Store(), send=_nothing, click=_nothing,
                                     wait=_nothing, log=lambda message, level: None)
        self.upgrader._attempt = _Attempt(channel_id=5, own_id="1", own_names=("Alice", "alice_main"))

    def owns(self, text, reference_id=None):
        return self.upgrader._addressed_to_self(BotReply(message_id=10, channel_id=5, text=text,
                                                          reference_id=reference_id))

    def test_prompt_led_by_another_players_name_is_not_ours(self):
        self.assertFalse(self.owns("Bob, do you really want to spend 1,000 <:spR:1>? (y/n/yes/no)"))
        self.assertFalse(self.owns("**Bob**, do you really want to spend 1,000 <:spR:1>? (y/n/yes/no)"))

    def test_prompt_led_by_our_name_is_ours(self):
        self.assertTrue(self.owns("Alice, do you really want to spend 1,000 <:spR:1>? (y/n/yes/no)"))
        self.assertTrue(self.owns("**alice_main**, do you really want to spend 1,000 <:spR:1>? (y/n/yes/no)"))

    def test_unaddressed_bulk_prompt_still_counts(self):
        self.assertTrue(self.owns("Do you really want to spend 10,000 <:spR:1> for 10 characters? (y/n/yes/no)"))

    def test_foreign_mention_is_not_ours(self):
        self.assertFalse(self.owns("<@999> do you really want to spend 10,000 <:spR:1> for 10 characters?"))


if __name__ == "__main__":
    unittest.main()
