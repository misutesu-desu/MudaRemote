"""The interaction table stays bounded and the memory report stays readable."""
import collections
from types import SimpleNamespace
import unittest

from mudae_core import memory_diag


class _State:
    """Mimics discord.py-self: stores every interaction without a limit."""

    def __init__(self):
        self._interactions = collections.OrderedDict()

    def parse_interaction_create(self, data):
        self._interactions[int(data["id"])] = data


class InteractionLimitTests(unittest.TestCase):
    def test_successful_interactions_do_not_pile_up(self):
        cls = type("State", (_State,), {})
        self.assertTrue(memory_diag.install_interaction_limit(cls))
        state = cls()
        for i in range(500):
            state.parse_interaction_create({"id": i})
        self.assertEqual(len(state._interactions), memory_diag.INTERACTION_LIMIT)
        self.assertEqual(next(reversed(state._interactions)), 499)

    def test_installing_twice_wraps_once(self):
        cls = type("State", (_State,), {})
        memory_diag.install_interaction_limit(cls)
        self.assertFalse(memory_diag.install_interaction_limit(cls))

    def test_real_discord_state_is_patched(self):
        import mudae_bot  # noqa: F401  the import installs the limit
        from discord.state import ConnectionState
        self.assertTrue(getattr(ConnectionState.parse_interaction_create, "_mudaremote_bounded", False))


class MemoryReportTests(unittest.TestCase):
    def test_report_lists_caches_and_types(self):
        guild = SimpleNamespace(_members={1: 1, 2: 2}, _presences={}, _channels={3: 3})
        state = SimpleNamespace(_guilds={9: guild}, _messages=[1, 2, 3], _interactions={})
        client = SimpleNamespace(_connection=state, sniped_messages={5}, collected_rolls=[])
        line = memory_diag.memory_report(client)
        self.assertTrue(line.startswith("Memory: rss="))
        self.assertIn("guilds=1", line)
        self.assertIn("members=2", line)
        self.assertIn("messages=3", line)
        self.assertIn("sniped_messages=1", line)
        self.assertNotIn("collected_rolls", line)
        self.assertIn("top=", line)

    def test_report_survives_a_bare_client(self):
        line = memory_diag.memory_report(SimpleNamespace(), include_types=False)
        self.assertTrue(line.startswith("Memory: rss="))
        self.assertNotIn("top=", line)


if __name__ == "__main__":
    unittest.main()
