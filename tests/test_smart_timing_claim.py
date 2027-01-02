"""Smart Timing must not keep rolling once the fresh claim has been used."""
import ast
import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core.runtime import can_resume_claim_interrupted_rolls
from mudae_core.status import ResetAnchor
from tests.test_roll_window_production import _build_runtime, _Channel, _install_authoritative_cycle


def _finalize_claim_branch():
    source = (Path(__file__).resolve().parents[1] / "mudae_bot.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "finalize_successful_claim":
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.If)
                    and isinstance(child.test, ast.Name)
                    and child.test.id == "consumes_claim"
                ):
                    return child
    raise AssertionError("consumes_claim branch of finalize_successful_claim not found")


class SmartTimingAfterClaimTests(unittest.TestCase):
    def test_used_claim_turns_timing_mode_off(self):
        branch = _finalize_claim_branch()
        cleared = False
        for stmt in branch.body:
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                continue
            target = stmt.targets[0]
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "is_timing_mode_active"
                and isinstance(target.value, ast.Name)
                and target.value.id == "client"
                and isinstance(stmt.value, ast.Constant)
                and stmt.value.value is False
            ):
                cleared = True
        self.assertTrue(cleared)

    def test_rolls_do_not_resume_after_timed_claim_is_used(self):
        client = SimpleNamespace(
            rolling_enabled=True,
            is_paused=False,
            key_limit_hit=False,
            pending_claim=None,
            rolls_left=12,
            key_mode=False,
            claim_right_available=False,
            rt_available=False,
            is_timing_mode_active=False,
        )
        self.assertFalse(can_resume_claim_interrupted_rolls(client))


class SmartTimingThresholdTests(unittest.IsolatedAsyncioTestCase):
    """The claim that just came back follows round 1, not the round that ended."""

    async def claimed_after_reset(self, values, *, ignore_limit=False, **preset):
        client = _build_runtime(**{
            "min_kakera": 300, "claim_interval": 180, "time_rolls_to_claim_reset": True,
            "claim_rounds_thresholds": [
                {"round": 1, "min_kakera": 300},
                {"round": 2, "min_kakera": 200},
                {"round": 3, "min_kakera": 100},
            ],
            **preset,
        })
        channel = _Channel(client.target_channel_id)
        clock = datetime.datetime.now(datetime.timezone.utc)

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock if tz is not None else clock.replace(tzinfo=None)

        boundary = clock + datetime.timedelta(minutes=7)
        cycle = ("roll", 500, 1)
        _install_authoritative_cycle(client, cycle, boundary, remaining=len(values))
        anchor = ResetAnchor("claim", client.claim_interval)
        anchor.observe(boundary, clock)
        client.claim_reset_anchor = anchor
        client.next_claim_reset_at_utc = anchor.next_boundary_at_utc
        client.claim_right_available = False
        client.roll_speed = 0.4
        client.humanization_enabled = False
        client.command_pacer.minimum_delay = client.command_pacer.maximum_delay = 0
        client.command_pacer._next_command_at = 0
        owner = client.normal_roll_action_owner
        owner.schedule(cycle_id=cycle, now_utc=clock)
        self.assertTrue(owner.start(cycle))
        client._normal_roll_transaction_cycle_id = cycle
        queue, tried = list(values), []

        async def fast_pause(_client, seconds, abort_on_pause=False):
            nonlocal clock
            clock += datetime.timedelta(seconds=seconds + 0.1)
            return True

        async def send_roll(content, **_kwargs):
            name, value = queue.pop(0)
            client._rolls_received += 1
            message_id = 100 + len(values) - len(queue)
            client.collected_rolls.append(SimpleNamespace(
                id=message_id, created_at=clock, components=[], content="", mentions=[],
                embeds=[SimpleNamespace(
                    author=SimpleNamespace(name=name), thumbnail=None, footer=None,
                    image=SimpleNamespace(url="https://example.invalid/a.png"),
                    description="Fate/Grand Order\n**{}**<:kakera:1>".format(value),
                )],
            ))
            return SimpleNamespace(id=message_id + 1000, created_at=clock)

        async def fetch_message(message_id):
            # Reached only for a roll the bot decided to claim.
            tried.extend(m.embeds[0].author.name for m in client.collected_rolls if m.id == message_id)
            return None

        channel.send = send_roll
        channel.fetch_message = fetch_message
        with mock.patch.object(mudae_bot.datetime, "datetime", Clock), \
                mock.patch.object(mudae_bot, "pause_interruptible_sleep", fast_pause), \
                mock.patch.object(mudae_bot.random, "uniform", return_value=0.15):
            # What a normal message or status check does during the last round.
            client._runtime_refresh_claim_thresholds()
            await client._runtime_start_roll_commands(
                client, channel, len(values), ignore_limit, False, cycle,
            )
        self.assertEqual(queue, [])
        self.assertTrue(client.claim_right_available)
        return tried

    async def test_last_round_minimum_does_not_spend_the_new_claim(self):
        self.assertEqual(await self.claimed_after_reset([("Okita Souji (Alter)", 103)]), [])

    async def test_roll_worth_the_first_round_minimum_is_claimed(self):
        tried = await self.claimed_after_reset([("Okita Souji (Alter)", 103), ("Chitoge Kirisaki", 333)])
        self.assertEqual(tried, ["Chitoge Kirisaki"])

    async def test_wished_roll_is_claimed_whatever_its_value(self):
        tried = await self.claimed_after_reset(
            [("Okita Souji (Alter)", 103)], wishlist=["Okita Souji (Alter)"])
        self.assertEqual(tried, ["Okita Souji (Alter)"])

    async def test_last_round_without_a_minimum_does_not_spend_the_new_claim(self):
        tried = await self.claimed_after_reset(
            [("Okita Souji (Alter)", 103)], ignore_limit=True,
            claim_rounds_thresholds=[{"round": 1, "min_kakera": 300}, {"round": 3, "min_kakera": 0}])
        self.assertEqual(tried, [])


if __name__ == "__main__":
    unittest.main()
