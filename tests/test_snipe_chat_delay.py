import unittest
from types import SimpleNamespace

from mudae_core.bot_config import configure_client
from mudae_core.config import validate_preset


def _configured(preset):
    client = SimpleNamespace(hourly_tu_refresh=False)
    configure_client(client, "test", dict(preset, channel_id=1), bot_name="MudaRemote",
                     claim_emojis=[], kakera_emojis=[], sphere_emojis=[], slash_available=True)
    return client


class SnipeChatDelayTests(unittest.TestCase):
    """Snipe Chat Delay: when the chat message goes out after a snipe."""

    def test_old_presets_keep_the_two_to_five_second_wait(self):
        self.assertEqual(_configured({}).snipe_chat_delay_range, (2.0, 5.0))

    def test_preset_values_are_used(self):
        client = _configured({"snipe_chat_delay_min": 10, "snipe_chat_delay_max": 30})
        self.assertEqual(client.snipe_chat_delay_range, (10.0, 30.0))

    def test_negative_and_swapped_values_are_made_safe(self):
        client = _configured({"snipe_chat_delay_min": 8, "snipe_chat_delay_max": -1})
        self.assertEqual(client.snipe_chat_delay_range, (0.0, 8.0))

    def test_editor_validation_rejects_a_minimum_above_the_maximum(self):
        errors = validate_preset(
            {"snipe_chat_delay_min": 9, "snipe_chat_delay_max": 3}, require_runtime=False)
        self.assertTrue(any("Snipe Chat Delay" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
