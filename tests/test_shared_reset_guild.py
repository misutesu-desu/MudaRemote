"""A $tu seen in one server must not move the roll reset of a bot rolling in another."""
from types import SimpleNamespace
import unittest

import mudae_bot


def _client(channel_guild_id, target_channel_id=10):
    channels = {}
    if channel_guild_id is not None:
        channels[target_channel_id] = SimpleNamespace(guild=SimpleNamespace(id=channel_guild_id))
    return SimpleNamespace(target_channel_id=target_channel_id, get_channel=channels.get)


class SharedResetGuildTests(unittest.TestCase):
    def test_bot_rolling_in_the_same_server_takes_the_reset(self):
        self.assertTrue(mudae_bot._client_rolls_in_guild(_client(1), 1))

    def test_bot_that_only_shares_membership_ignores_the_reset(self):
        # Reported: the bot sent $tu whenever someone used $tu in a different server.
        self.assertFalse(mudae_bot._client_rolls_in_guild(_client(2), 1))

    def test_unknown_roll_channel_ignores_the_reset(self):
        self.assertFalse(mudae_bot._client_rolls_in_guild(_client(None), 1))

    def test_missing_server_id_ignores_the_reset(self):
        self.assertFalse(mudae_bot._client_rolls_in_guild(_client(1), None))


if __name__ == "__main__":
    unittest.main()
