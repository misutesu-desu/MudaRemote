"""Claim the best roll when nothing meets the minimum (``claim_best_when_nothing_qualifies``).

A fake monotonic clock drives one account's round; the model below follows
mudae_bot.drive_best_roll_round / claim_best_roll: the same board calls in the
same order. Names, ids and values are made up.
"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from mudae_core import best_roll_claim as brc
from mudae_core.bot_config import LIVE_CONFIG_ATTRIBUTES, configure_client
from mudae_core.config import validate_preset

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = {"bot_name": "MudaRemote", "claim_emojis": ["c"], "kakera_emojis": ["k"],
           "sphere_emojis": ["s"], "slash_available": True}
KEY = "account-test"
WINDOW_END = brc.CLAIM_WINDOW_SECONDS - brc.CLAIM_SAFETY_MARGIN_SECONDS  # 39 s


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def rt(rt_min_kakera=150, auto_rt_enabled=True, rt_available=True):
    return {"rt_min_kakera": rt_min_kakera, "auto_rt_enabled": auto_rt_enabled, "rt_available": rt_available}


class Account:
    """The model: one account with its claim and $rt state, a click log and a log."""

    def __init__(self, *, claim=True, policy=True, floor=0, excluded=None, restore=None):
        self.clock = Clock()
        self.board = brc.BestRollBoard()
        self.claim = claim
        self.restore = restore or rt(rt_min_kakera=0)
        self.policy = policy
        self.floor = floor
        self.excluded = dict(excluded or {})
        self.rolling = False
        self.clicks = []
        self.logs = []
        self.ids = 0
        self.drivers = 0

    def roll(self, card, kakera, *, qualifies=False):
        self.ids += 1
        if qualifies:
            start = self.board.mark_qualified(KEY, f"{card} met the claim rules")
        else:
            start = self.board.add(KEY, brc.Candidate(self.ids, card, kakera, 7, self.clock()), floor=self.floor)
        self.drivers += int(start)
        return self.ids

    def step(self):
        restore_possible = (self.restore["rt_min_kakera"] > 0 and self.restore["auto_rt_enabled"]
                            and self.restore["rt_available"])
        decision = self.board.step(
            KEY, self.clock(), rolling=self.rolling, policy_allows=self.policy,
            exclude=lambda candidate: self.excluded.get(candidate.message_id),
            lead=brc.expiry_lead(claim_available=self.claim, restore_possible=restore_possible),
        )
        candidate = decision.candidate
        if decision.kind == "let_go":
            self.logs.append(brc.let_go_line(candidate.card, candidate.kakera))
        elif decision.kind == "below_floor":
            self.logs.append(brc.below_floor_line(candidate.card, candidate.kakera, self.floor))
        elif decision.kind == "claim":
            if self.claim:
                self.clicks.append(candidate.card)
                self.logs.append(brc.claiming_line(candidate.card, candidate.kakera))
            else:
                why = brc.restore_blocker(kakera=candidate.kakera, **self.restore)
                if why is None and not brc.restore_in_time(self.clock(), candidate.deadline):
                    why = brc.RT_TOO_LATE
                if why == brc.RT_MIN_UNSET:
                    self.logs.append(brc.not_claiming_line(candidate.card, candidate.kakera, "the claim is used"))
                elif why is not None:
                    self.logs.append(brc.restore_not_used_line(candidate.card, candidate.kakera, why))
                else:
                    self.clicks.append((candidate.card, "$rt"))
                    self.logs.append(brc.restore_claiming_line(candidate.card, candidate.kakera))
            self.board.finish(KEY)
        return decision

    def run(self, seconds, step=0.5):
        """Advance the clock, stepping like the driver; returns the decisions that did something."""
        done = []
        end = self.clock.now + seconds
        while self.clock.now < end:
            decision = self.step()
            if decision.kind not in ("wait", "idle"):
                done.append(decision)
            self.clock.now += step
        return done


class RoundTests(unittest.TestCase):
    def test_batch_end_claims_the_best_roll(self):
        a = Account()
        a.rolling = True
        for card, value in (("Low", 30), ("Best", 90), ("Mid", 60)):
            a.roll(card, value)
            a.run(1)
        a.rolling = False
        decisions = a.run(5)
        self.assertEqual(a.clicks, ["Best"])
        self.assertEqual([d.kind for d in decisions], ["claim"])
        self.assertEqual(a.logs[-1], "Nothing met the minimum this round: claiming the best roll, Best (90 ka).")

    def test_roll_expiring_mid_batch_is_let_go_and_next_best_tracked(self):
        a = Account()
        a.rolling = True
        a.roll("Early", 90)
        a.run(WINDOW_END + 1)
        a.roll("Late", 40)
        a.rolling = False
        a.run(5)
        self.assertIn(brc.let_go_line("Early", 90), a.logs)
        self.assertEqual(a.clicks, ["Late"])

    def test_better_roll_arriving_later_wins(self):
        a = Account()
        a.rolling = True
        a.roll("First", 20)
        a.run(2)
        a.roll("Second", 80)
        a.rolling = False
        a.run(5)
        self.assertEqual(a.clicks, ["Second"])

    def test_expiring_best_is_claimed_when_the_batch_is_over(self):
        board = brc.BestRollBoard(settle_seconds=600)
        board.add(KEY, brc.Candidate(1, "Card", 50, 7, 0.0))
        self.assertEqual(board.step(KEY, 1.0, rolling=False, policy_allows=True).kind, "wait")
        decision = board.step(KEY, WINDOW_END, rolling=False, policy_allows=True)
        self.assertEqual((decision.kind, decision.reason), ("claim", "about to expire"))

    def test_qualifying_roll_stands_the_round_down(self):
        a = Account()
        a.rolling = True
        a.roll("Cheap", 20)
        a.roll("Wanted", 500, qualifies=True)
        a.roll("After", 30)
        a.run(2)
        a.rolling = False
        decisions = a.run(5)
        self.assertEqual(a.clicks, [])
        self.assertEqual([d.kind for d in decisions], ["stand_down"])
        # the later roll of the same batch joined the stood-down round instead of opening a new one
        self.assertEqual(a.board.round_number(KEY), 1)
        self.assertEqual(a.drivers, 1)

    def test_a_claim_stands_the_round_down(self):
        a = Account()
        a.roll("Card", 50)
        self.assertTrue(a.board.note_claimed(KEY))
        decisions = a.run(5)
        self.assertEqual([d.kind for d in decisions], ["stand_down"])
        self.assertEqual(a.clicks, [])
        # no open round: nothing to stand down, no round opened
        self.assertFalse(a.board.note_claimed(KEY))

    def test_policy_last_round_not_now(self):
        a = Account(policy=False)
        a.roll("Card", 50)
        decisions = a.run(5)
        self.assertEqual([d.kind for d in decisions], ["not_now"])
        self.assertEqual(a.clicks, [])

    def test_floor(self):
        a = Account(floor=100)
        a.roll("Cheap", 99)
        a.roll("Cheaper", 10)
        decisions = a.run(5)
        self.assertEqual([d.kind for d in decisions], ["below_floor"])
        self.assertEqual(a.logs[-1], brc.below_floor_line("Cheap", 99, 100))
        b = Account(floor=100)
        b.roll("Cheap", 99)
        b.roll("Enough", 100)
        b.run(5)
        self.assertEqual(b.clicks, ["Enough"])

    def test_floor_zero_means_any_value(self):
        a = Account(floor=0)
        a.roll("Zero", 0)
        a.run(5)
        self.assertEqual(a.clicks, ["Zero"])

    def test_tie_goes_to_the_newest(self):
        a = Account()
        a.roll("Older", 80)
        a.clock.now += 1
        a.roll("Newer", 80)
        a.run(5)
        self.assertEqual(a.clicks, ["Newer"])

    def test_excluded_best_falls_back_to_next(self):
        a = Account(excluded={2: "it is already claimed"})
        a.roll("Second", 50)
        a.roll("Owned", 90)
        a.run(5)
        self.assertEqual(a.clicks, ["Second"])
        b = Account(excluded={1: "someone is already claiming it"})
        b.roll("Taken", 60)
        self.assertEqual([d.kind for d in b.run(5)], ["empty"])

    def test_exactly_one_claim_action_per_round(self):
        a = Account()
        for value in (10, 20, 30, 40):
            a.roll(f"C{value}", value)
        decisions = a.run(10)
        self.assertEqual(len(a.clicks), 1)
        self.assertEqual(sum(1 for d in decisions if d.kind == "claim"), 1)
        self.assertEqual(a.board.step(KEY, a.clock(), rolling=False, policy_allows=True).kind, "idle")
        board = brc.BestRollBoard(settle_seconds=0)
        board.add(KEY, brc.Candidate(1, "A", 5, 7, 0.0))
        board.add(KEY, brc.Candidate(2, "B", 4, 7, 0.0))
        self.assertEqual(board.step(KEY, 1.0, rolling=False, policy_allows=True).kind, "claim")
        # while the claim is being sent, nothing else is decided and no new round opens
        self.assertEqual(board.step(KEY, 1.5, rolling=False, policy_allows=True).kind, "idle")
        self.assertFalse(board.add(KEY, brc.Candidate(3, "C", 9, 7, 1.5)))
        self.assertTrue(board.finish(KEY))
        self.assertFalse(board.finish(KEY))

    def test_new_round_after_done(self):
        a = Account()
        a.roll("One", 10)
        a.run(5)
        a.roll("Two", 20)
        self.assertEqual(a.board.round_number(KEY), 2)
        a.run(5)
        self.assertEqual(a.clicks, ["One", "Two"])
        self.assertEqual(a.drivers, 2)

    def test_one_driver_per_round(self):
        board = brc.BestRollBoard()
        self.assertTrue(board.add(KEY, brc.Candidate(1, "A", 1, 7, 0.0)))
        self.assertFalse(board.add(KEY, brc.Candidate(2, "B", 1, 7, 0.0)))
        self.assertFalse(board.mark_qualified(KEY))

    def test_close_ends_an_open_round(self):
        board = brc.BestRollBoard()
        board.add(KEY, brc.Candidate(1, "A", 1, 7, 0.0))
        board.close(KEY)
        self.assertEqual(board.step(KEY, 1.0, rolling=False, policy_allows=True).kind, "idle")


class RestoreTests(unittest.TestCase):
    """$rt for the best roll: only with no claim and an explicit Minimum Value for $rt."""

    def test_claim_used_rt_minimum_met_uses_rt(self):
        a = Account(claim=False, restore=rt())
        a.roll("Between", 170)
        a.run(5)
        self.assertEqual(a.clicks, [("Between", "$rt")])
        self.assertEqual(a.logs[-1], "Nothing met the minimum this round and the claim is used: "
                                     "claiming the best roll with $rt, Between (170 ka).")

    def test_zero_rt_minimum_never_rt(self):
        a = Account(claim=False, restore=rt(rt_min_kakera=0))
        a.roll("Card", 900)
        a.run(5)
        self.assertEqual(a.clicks, [])
        self.assertNotIn("$rt", a.logs[-1])
        self.assertEqual(brc.restore_blocker(kakera=900, **rt(rt_min_kakera=0)), brc.RT_MIN_UNSET)

    def test_below_the_rt_minimum_is_logged(self):
        a = Account(claim=False, restore=rt())
        a.roll("Cheap", 149)
        a.run(5)
        self.assertEqual(a.clicks, [])
        self.assertEqual(a.logs[-1], "Nothing met the minimum this round: not claiming Cheap (149 ka), the claim is "
                                     "used and $rt was not used: below the $rt minimum of 150.")

    def test_a_normal_claim_comes_first(self):
        a = Account(claim=True, restore=rt())
        a.roll("Card", 170)
        a.run(5)
        self.assertEqual(a.clicks, ["Card"])

    def test_auto_rt_off_or_no_rt(self):
        for settings, why in ((rt(auto_rt_enabled=False), "Use $rt Automatically is off"),
                              (rt(rt_available=False), "no $rt available")):
            with self.subTest(why=why):
                self.assertEqual(brc.restore_blocker(kakera=170, **settings), why)

    def test_private_restore_and_rt_in_flight(self):
        self.assertIsNone(brc.restore_blocker(kakera=170, rt_only_self_rolls=True, own_roll=True, **rt()))
        self.assertEqual(brc.restore_blocker(kakera=170, rt_only_self_rolls=True, own_roll=False, **rt()),
                         "Private Restore is on and it is not your roll")
        self.assertEqual(brc.restore_blocker(kakera=200, rt_in_flight=True, **rt()), "a $rt is already being sent")

    def test_floor_still_applies(self):
        a = Account(claim=False, restore=rt(), floor=200)
        a.roll("Card", 170)
        self.assertEqual([d.kind for d in a.run(5)], ["below_floor"])
        self.assertEqual(a.clicks, [])

    def test_rt_route_is_decided_early_enough(self):
        board = brc.BestRollBoard(settle_seconds=600)
        start = 1000.0
        board.add(KEY, brc.Candidate(1, "Card", 170, 7, start))
        at = start + WINDOW_END - brc.RESTORE_LEAD_SECONDS
        self.assertEqual(board.step(KEY, at - 0.5, rolling=False, policy_allows=True,
                                    lead=brc.RESTORE_LEAD_SECONDS).kind, "wait")
        decision = board.step(KEY, at, rolling=False, policy_allows=True, lead=brc.RESTORE_LEAD_SECONDS)
        self.assertEqual((decision.kind, decision.reason), ("claim", "about to expire"))
        self.assertTrue(brc.restore_in_time(at, decision.candidate.deadline))
        # still rolling at that moment: let go, as for a normal claim
        board2 = brc.BestRollBoard(settle_seconds=600)
        board2.add(KEY, brc.Candidate(1, "Card", 170, 7, start))
        self.assertEqual(board2.step(KEY, at, rolling=True, policy_allows=True,
                                     lead=brc.RESTORE_LEAD_SECONDS).kind, "let_go")

    def test_lead_only_when_rt_is_the_one_way(self):
        self.assertEqual(brc.expiry_lead(claim_available=True, restore_possible=True), 0.0)
        self.assertEqual(brc.expiry_lead(claim_available=False, restore_possible=False), 0.0)
        self.assertEqual(brc.expiry_lead(claim_available=False, restore_possible=True), brc.RESTORE_LEAD_SECONDS)

    def test_too_late_for_rt(self):
        self.assertFalse(brc.restore_in_time(100.0, 100.0 + brc.RESTORE_MIN_SECONDS - 0.1))
        self.assertTrue(brc.restore_in_time(100.0, 100.0 + brc.RESTORE_MIN_SECONDS))


class LastRoundTests(unittest.TestCase):
    def test_last_round_detection(self):
        now = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
        reset = now + datetime.timedelta(minutes=50)
        minute = datetime.timedelta(minutes=1)
        # the next batch starts after the claim reset: last round
        self.assertTrue(brc.is_last_round(now=now, claim_reset_at=reset, next_batches=[(now + 60 * minute, minute)]))
        # the next batch finishes before the reset: not the last round
        self.assertFalse(brc.is_last_round(now=now, claim_reset_at=reset, next_batches=[(now + 30 * minute, minute)]))
        # a batch starting just before the reset but finishing after it: last round
        self.assertTrue(brc.is_last_round(now=now, claim_reset_at=reset, next_batches=[(now + 49 * minute, 2 * minute)]))
        # unknown reset or unknown next batch: not the last round (no claim)
        self.assertFalse(brc.is_last_round(now=now, claim_reset_at=None, next_batches=[]))
        self.assertFalse(brc.is_last_round(now=now, claim_reset_at=reset, next_batches=[(None, minute)]))
        # not rolling any more: no batch before the reset
        self.assertTrue(brc.is_last_round(now=now, claim_reset_at=reset, next_batches=[]))


class SettingTests(unittest.TestCase):
    def test_defaults_off_and_validation(self):
        client = SimpleNamespace(command_prefix="!", hourly_tu_refresh=False, preset_name="P")
        configure_client(client, "P", {"token": "made-up", "channel_id": 1}, **OPTIONS)
        self.assertFalse(client.claim_best_when_nothing_qualifies)
        self.assertEqual(client.claim_best_when, brc.WHEN_LAST_ROUND)
        self.assertEqual(client.claim_best_min_kakera, 0)
        configure_client(client, "P", {"token": "made-up", "channel_id": 1, "claim_best_when_nothing_qualifies": True,
                                       "claim_best_when": "every round", "claim_best_min_kakera": 75}, **OPTIONS)
        self.assertTrue(client.claim_best_when_nothing_qualifies)
        self.assertEqual(client.claim_best_when, brc.WHEN_EVERY_ROUND)
        self.assertEqual(client.claim_best_min_kakera, 75)
        for key in (brc.SETTING, brc.WHEN_SETTING, brc.FLOOR_SETTING):
            self.assertIn(key, LIVE_CONFIG_ATTRIBUTES)
        self.assertEqual(brc.validate_best_roll_settings({"claim_best_when": "sometimes"}),
                         ["Best roll timing must be last round or every round."])
        self.assertTrue(brc.validate_best_roll_settings({"claim_best_min_kakera": -1}))
        self.assertTrue(brc.validate_best_roll_settings({"claim_best_min_kakera": "many"}))
        self.assertEqual(brc.validate_best_roll_settings({"claim_best_when": "last round", "claim_best_min_kakera": 0}), [])
        self.assertIn("Best roll timing must be last round or every round.",
                      validate_preset({"claim_best_when": "sometimes"}, require_runtime=False))

    def test_example_preset_keeps_it_off(self):
        with open(ROOT / "presets.example.json", encoding="utf-8") as handle:
            example = json.load(handle)
        presets = example.values() if all(isinstance(value, dict) for value in example.values()) else [example]
        for preset in presets:
            self.assertIs(preset.get("claim_best_when_nothing_qualifies"), False)
            self.assertEqual(preset.get("claim_best_when"), "last round")
            self.assertEqual(preset.get("claim_best_min_kakera"), 0)

    def test_window_constants(self):
        self.assertEqual(brc.CLAIM_WINDOW_SECONDS, 45)
        self.assertEqual(brc.claim_deadline(100.0), 139.0)

    def test_android_schema(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, str(ROOT / "android" / "generate_schema.py"), str(ROOT), out],
                           check=True, capture_output=True)
            with open(os.path.join(out, "android_schema.json"), encoding="utf-8") as handle:
                fields = json.load(handle)["fields"]
        self.assertEqual(fields["claim_best_when_nothing_qualifies"]["type"], "boolean")
        self.assertIs(fields["claim_best_when_nothing_qualifies"]["default"], False)
        self.assertEqual(fields["claim_best_when"]["default"], "last round")
        self.assertEqual(set(fields["claim_best_when"]["choices"]), {"last round", "every round"})
        self.assertEqual(fields["claim_best_min_kakera"]["default"], 0)
        for key in ("claim_best_when_nothing_qualifies", "claim_best_when", "claim_best_min_kakera"):
            self.assertEqual(fields[key]["section"], "Claiming")


if __name__ == "__main__":
    unittest.main()
