"""Use $rt for a valuable roll, and the log line when $rt is not used.

Fakes only: made-up names and values, nothing talks to Discord.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core import claiming
from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES, configure_client
from mudae_core.claiming import restore_rule, restore_skip_reason, rt_not_used_line
from mudae_core.config import validate_preset
from tests.test_kakera_snipe_ownership import _create_test_client, _build_roll_message

ROOT = Path(__file__).resolve().parents[1]


def configured(**preset):
    client = SimpleNamespace(hourly_tu_refresh=False)
    configure_client(client, "test", dict(preset, channel_id=1), bot_name="MudaRemote",
                     claim_emojis=[], kakera_emojis=[], sphere_emojis=[], slash_available=True)
    return client


class Settings(unittest.TestCase):
    def test_defaults_and_live_reload(self):
        client = configured()
        self.assertFalse(client.rt_valuable_roll_enabled)
        self.assertEqual(client.rt_valuable_roll_min_kakera, 300)
        new = configured(rt_valuable_roll_enabled=True, rt_valuable_roll_min_kakera=250)
        self.assertTrue(new.rt_valuable_roll_enabled)
        self.assertEqual(new.rt_valuable_roll_min_kakera, 250)
        for key in (claiming.VALUABLE_RT_SETTING, claiming.VALUABLE_RT_MIN_SETTING):
            self.assertIn(key, LIVE_CONFIG_ATTRIBUTES)

    def test_validation(self):
        self.assertEqual(claiming.validate_valuable_rt_settings({}), [])
        self.assertTrue(claiming.validate_valuable_rt_settings({"rt_valuable_roll_min_kakera": -1}))
        self.assertTrue(claiming.validate_valuable_rt_settings({"rt_valuable_roll_min_kakera": "300"}))
        self.assertTrue(claiming.validate_valuable_rt_settings({"rt_valuable_roll_enabled": "yes"}))
        errors = validate_preset({"rt_valuable_roll_min_kakera": -5}, require_runtime=False)
        self.assertTrue(any("Worth at least" in str(error) for error in errors))

    def test_rule_table(self):
        table = [
            ((True, 0, False, 300), (True, 0)),
            ((False, 0, False, 300), (False, 0)),
            ((True, 500, False, 300), (True, 500)),
            ((False, 0, True, 300), (True, 300)),
            ((True, 150, True, 400), (True, 400)),
        ]
        for (auto, rt_min, on, minimum), expected in table:
            with self.subTest(auto=auto, rt_min=rt_min, on=on, minimum=minimum):
                self.assertEqual(restore_rule(auto_rt_enabled=auto, rt_min_kakera=rt_min,
                                              valuable_on=on, valuable_min=minimum), expected)

    def test_reasons_and_lines(self):
        base = dict(rt_available=True, kakera_value=250, restore_minimum=300)
        self.assertEqual(restore_skip_reason(auto_rt_enabled=True, **dict(base, kakera_value=400)), None)
        self.assertEqual(restore_skip_reason(auto_rt_enabled=True, **dict(base, rt_available=False)), "no $rt available")
        self.assertEqual(restore_skip_reason(auto_rt_enabled=False, **base), "Use $rt Automatically is off")
        self.assertEqual(restore_skip_reason(auto_rt_enabled=False, valuable_rt=True, **dict(base, kakera_value=400)), None)
        self.assertEqual(restore_skip_reason(auto_rt_enabled=True, **base), "below the $rt minimum of 300")
        self.assertEqual(restore_skip_reason(auto_rt_enabled=True, valuable_rt=True, **base),
                         "below the Worth at least value of 300 ka")
        self.assertEqual(restore_skip_reason(auto_rt_enabled=True, is_snipe=True, rt_only_self_rolls=True, **base),
                         "Private Restore is on and it is not your roll")
        self.assertEqual(rt_not_used_line("Rem", 250, "no $rt available"),
                         "Not claiming Rem (250 ka): the claim is used and $rt was not used: no $rt available.")


class Claim(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.channel = _create_test_client()
        self.bot.claim_right_available = False
        self.bot.rt_available = True
        self.bot.min_kakera = 100
        self.bot.wishlist = []
        self.bot.rt_ignore_min_kakera_for_wishlist = False
        self.bot.rt_min_kakera = 0
        self.bot.auto_rt_enabled = True
        self.bot.rt_valuable_roll_enabled = False
        self.bot.rt_valuable_roll_min_kakera = 300
        self.message, _ = _build_roll_message(self.channel, 98301, 8302, "other")
        button = SimpleNamespace(emoji=SimpleNamespace(name="\U0001f496"), disabled=False, custom_id="claim")
        self.message.components = [SimpleNamespace(children=[button])]
        self.channel.fetch_message = mock.AsyncMock(return_value=self.message)

    async def snipe_worth(self, value):
        self.channel.sent.clear()
        self.bot.rt_available = True
        self.message.embeds[0].description = "Made-up Series\n**%d**<:kakera:1>" % value
        try:
            await asyncio.wait_for(self.bot._runtime_claim_character(
                self.bot, self.channel, self.message, is_snipe=True), 1)
        except asyncio.TimeoutError:
            pass
        return [text for text in self.channel.sent if "$rt" in str(text)]

    async def test_switch_off_keeps_the_older_rule(self):
        self.assertNotEqual(await self.snipe_worth(150), [])
        self.bot.auto_rt_enabled = False
        self.assertEqual(await self.snipe_worth(900), [])

    async def test_switch_on_uses_its_minimum_and_ignores_auto_rt(self):
        self.bot.rt_valuable_roll_enabled = True
        self.bot.auto_rt_enabled = False
        self.assertEqual(await self.snipe_worth(250), [])
        self.assertNotEqual(await self.snipe_worth(400), [])

    async def test_skip_reason_is_logged(self):
        self.bot.rt_min_kakera = 500
        with mock.patch.object(mudae_bot.BotLogger, "log") as log:
            self.assertEqual(await self.snipe_worth(250), [])
        lines = [str(call.args[0]) for call in log.call_args_list]
        self.assertTrue(any("$rt was not used: below the $rt minimum of 500" in line for line in lines), lines)


class Surfaces(unittest.TestCase):
    def test_editor_and_schema(self):
        source = (ROOT / "mudae_preset_editor.py").read_text(encoding="utf-8")
        self.assertIn('"rt_valuable_roll_enabled": False,', source)
        self.assertIn('self.create_subframe(char_snipe_frame.content, valuable_rt_var, "rt_valuable_roll_enabled")', source)
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, str(ROOT / "android" / "generate_schema.py"), str(ROOT), out],
                           check=True, capture_output=True)
            with open(os.path.join(out, "android_schema.json"), encoding="utf-8") as handle:
                fields = json.load(handle)["fields"]
        self.assertEqual(fields["rt_valuable_roll_enabled"]["type"], "boolean")
        self.assertEqual(fields["rt_valuable_roll_min_kakera"]["default"], 300)
        for key in ("rt_valuable_roll_enabled", "rt_valuable_roll_min_kakera"):
            self.assertEqual(fields[key]["section"], "Claiming")
        example = json.loads((ROOT / "presets.example.json").read_text(encoding="utf-8"))
        preset = next(iter(example.values())) if "rt_min_kakera" not in example else example
        self.assertIs(preset["rt_valuable_roll_enabled"], False)
        self.assertEqual(preset["rt_valuable_roll_min_kakera"], 300)


if __name__ == "__main__":
    unittest.main()
