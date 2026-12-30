"""The interaction table stays bounded and the memory report stays readable."""
import asyncio
import collections
from types import SimpleNamespace
import unittest
from unittest import mock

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


class _BotRequested(Exception):
    pass


def _bot_options():
    """The options run_bot gives the Discord client."""
    import mudae_bot
    options = {}

    def bot(**kwargs):
        options.update(kwargs)
        raise _BotRequested

    mudae_bot._mobile_runtime_stop_event.clear()
    with mock.patch.object(mudae_bot.commands, "Bot", side_effect=bot):
        try:
            mudae_bot.run_bot("memory-test", {"token": "dummy", "channel_id": 2})
        except _BotRequested:
            pass
    return options


def _member(user_id, **extra):
    user = {"id": str(user_id), "username": "user{}".format(user_id), "discriminator": "0",
            "global_name": None, "avatar": None, "public_flags": 0}
    return dict({"user": user, "roles": [], "joined_at": "2024-01-01T00:00:00+00:00", "nick": None,
                 "avatar": None, "premium_since": None, "flags": 0, "pending": False,
                 "deaf": False, "mute": False}, **extra)


class MemberCacheTests(unittest.TestCase):
    """Busy servers send thousands of member events. Only our own member is needed."""

    OWN_ID = 5

    def _run(self, scenario):
        import discord
        from discord.ext import commands
        options = _bot_options()

        async def main():
            client = commands.Bot(**options)
            client.loop = asyncio.get_running_loop()
            state = client._connection
            state.loop = client.loop
            state.user = discord.ClientUser(state=state, data=dict(
                _member(self.OWN_ID)["user"], email=None, verified=True, mfa_enabled=False,
                locale="en-US", premium_type=0, flags=0, bio="", phone=None))
            state._add_guild_from_data({
                "id": "1", "name": "server", "member_count": 70000, "owner_id": "9",
                "roles": [{"id": "1", "name": "@everyone", "permissions": "3072", "position": 0, "color": 0,
                           "hoist": False, "managed": False, "mentionable": False}],
                "channels": [
                    {"id": "2", "type": 0, "name": "mudae", "position": 0, "permission_overwrites": []},
                    {"id": "3", "type": 2, "name": "voice", "position": 1, "permission_overwrites": [],
                     "bitrate": 64000, "user_limit": 0}],
                "emojis": [], "stickers": [], "features": [], "presences": [], "voice_states": [], "threads": [],
                "members": [_member(self.OWN_ID)],
            })
            scenario(state, state._get_guild(1))
            await asyncio.sleep(0)

        asyncio.run(main())

    def test_member_events_of_others_are_not_kept(self):
        def scenario(state, guild):
            for user_id in range(100, 300):
                state.parse_guild_member_update(_member(user_id, guild_id="1"))
            for user_id in range(300, 500):
                state.parse_guild_member_add(_member(user_id, guild_id="1"))
            self.assertEqual(list(guild._members), [self.OWN_ID])

        self._run(scenario)

    def test_members_are_dropped_when_they_leave_voice(self):
        def scenario(state, guild):
            for channel_id in ("3", None):
                state.parse_voice_state_update({
                    "guild_id": "1", "channel_id": channel_id, "user_id": "100", "member": _member(100),
                    "session_id": "s", "deaf": False, "mute": False, "self_deaf": False, "self_mute": False,
                    "self_video": False, "suppress": False, "request_to_speak_timestamp": None})
            self.assertEqual(list(guild._members), [self.OWN_ID])

        self._run(scenario)

    def test_own_member_still_works(self):
        def scenario(state, guild):
            self.assertTrue(guild.get_channel(2).permissions_for(guild.me).send_messages)
            state.parse_guild_member_update(_member(self.OWN_ID, guild_id="1", nick="renamed"))
            self.assertEqual(guild.get_member(self.OWN_ID).display_name, "renamed")

        self._run(scenario)


class MemoryReportTests(unittest.TestCase):
    def test_report_lists_caches_and_types(self):
        guild = SimpleNamespace(_members={1: 1, 2: 2}, _channels={3: 3})
        state = SimpleNamespace(_guilds={9: guild}, _messages=[1, 2, 3], _interactions={},
                                _guild_presences={9: {1: 1, 2: 2, 3: 3, 4: 4}})
        client = SimpleNamespace(_connection=state, sniped_messages={5}, collected_rolls=[])
        line = memory_diag.memory_report(client)
        self.assertTrue(line.startswith("Memory: rss="))
        self.assertIn("guilds=1", line)
        self.assertIn("members=2", line)
        self.assertIn("guild_presences=4", line)
        self.assertIn("messages=3", line)
        self.assertIn("sniped_messages=1", line)
        self.assertNotIn("collected_rolls", line)
        self.assertIn("top=", line)

    def test_report_survives_a_bare_client(self):
        line = memory_diag.memory_report(SimpleNamespace(), include_types=False)
        self.assertTrue(line.startswith("Memory: rss="))
        self.assertNotIn("top=", line)


class ReleaseFreeMemoryTests(unittest.TestCase):
    def setUp(self):
        self.saved = memory_diag._malloc_trim
        self.addCleanup(setattr, memory_diag, "_malloc_trim", self.saved)

    def test_calls_malloc_trim_with_zero(self):
        calls = []
        memory_diag._malloc_trim = lambda pad: calls.append(pad) or 1
        self.assertTrue(memory_diag.release_free_memory())
        self.assertEqual(calls, [0])

    def test_does_nothing_without_glibc(self):
        memory_diag._malloc_trim = False
        self.assertFalse(memory_diag.release_free_memory())

    def test_never_raises_on_this_platform(self):
        memory_diag._malloc_trim = None
        self.assertIn(memory_diag.release_free_memory(), (True, False))

    def test_health_monitor_trims_hourly(self):
        import inspect
        import mudae_bot
        source = inspect.getsource(mudae_bot)
        self.assertIn("if checks % 60 == 5:", source)
        self.assertIn("release_free_memory()", source)


if __name__ == "__main__":
    unittest.main()
