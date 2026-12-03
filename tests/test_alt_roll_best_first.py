"""A good free roll of a batch is never lost to a worse roll of the same batch.

Example batch: the main rolls Rui Kamishiro (251 ka, free), Canute (96,
owned), GLaDOS (162, free) and Masked; the main has no claim, its alt has one
but is busy for a moment when Rui is offered. Offered only once, Rui was
dropped and the alt took the worse GLaDOS a few seconds later. Now a roll
passed for a passing reason stays open while its claim window lasts, and a
better open roll is offered again before a worse one.

Made-up names and ids, fakes only; nothing talks to Discord.
"""

import asyncio
import unittest
from pathlib import Path

from mudae_core import alt_roll_claim as arc
from mudae_core import claiming

ROOT = Path(__file__).resolve().parents[1]
MAIN, ALT = "profile#main", "profile#alt1"

# The batch: (id, name, kakera, free when rolled)
RUI = {"id": 101, "name": "Rui Kamishiro", "kakera": 251, "free": True}
CANUTE = {"id": 102, "name": "Canute", "kakera": 96, "free": False}
GLADOS = {"id": 103, "name": "GLaDOS", "kakera": 162, "free": True}
MASKED = {"id": 104, "name": "Masked", "kakera": 60, "free": True}
BATCH = [RUI, CANUTE, GLADOS, MASKED]

MIN_KAKERA = 150
ROLL_SECONDS = 9.0


class PureRules(unittest.TestCase):
    def test_lines_are_plain_and_name_the_reason(self):
        self.assertIn("claim window closed 50s", arc.window_closed_line("Rui Kamishiro", 50))
        line = arc.reoffer_line("Rui Kamishiro", 251, "GLaDOS", 162)
        self.assertIn("(251 ka) again before", line)
        self.assertIn("better roll of this batch", line)
        self.assertIn("is busy claiming", arc.kept_open_line("Rui", "alt 1 is busy claiming"))

    def test_transient_reasons(self):
        for reason in ("is busy claiming", "is rolling its own batch", "this account did not see the roll",
                       "no answer in time", "alt 1 is busy claiming"):
            self.assertTrue(arc.is_transient_pass(reason), reason)
        for reason in ("has no claim now", "is paused", "below min kakera (96 < 150 ka)",
                       "is in key mode (kakera only)", "on the avoid list", ""):
            self.assertFalse(arc.is_transient_pass(reason), reason)

    def test_main_busy_claiming_hands_the_next_roll_on(self):
        self.assertIsNone(arc.main_will_not_claim(claim_available=True))
        self.assertEqual(arc.main_will_not_claim(claim_available=True, busy_claiming=True),
                         "the main is claiming another roll of this batch")
        self.assertIsNone(arc.main_will_not_claim(claim_available=True, busy_claiming=True, keeping_for_reset=True))

    def test_open_rolls_better_first_and_window(self):
        rolls = arc.OpenRolls()
        rolls.note(1, card="A", value=251, deadline=39.0)
        rolls.note(2, card="B", value=200, deadline=50.0)
        rolls.note(3, card="C", value=100, deadline=50.0)
        rolls.note(4, card="W", value=10, wish=True, deadline=50.0)
        self.assertEqual([item["message_id"] for item in rolls.better_than(162, now=10.0)], [4, 1, 2])
        self.assertEqual([item["message_id"] for item in rolls.better_than(251, now=10.0)], [4])
        self.assertEqual([item["message_id"] for item in rolls.better_than(162, now=40.0)], [4, 2],
                         "a roll whose window closed is never offered again")
        self.assertNotIn(1, rolls)
        self.assertEqual([item["message_id"] for item in rolls.better_than(
            162, now=10.0, claimable=lambda item: item["message_id"] != 2)], [4])
        self.assertNotIn(2, rolls, "a roll someone took is forgotten")
        self.assertEqual(rolls.better_than(5, now=10.0, exclude=4, claimable=None)[0]["message_id"], 3)

    def test_board_reopen(self):
        board = arc.AltRollBoard()
        self.assertTrue(board.reopen(7, MAIN), "nothing to reopen: free to offer")
        board.open(7, taker_key=ALT, offerer_key=MAIN, offerer_label="the main", card="Rui")
        self.assertFalse(board.reopen(7, MAIN), "a pending offer stays")
        board.taker_pass(7, ALT, "is busy claiming")
        self.assertFalse(board.reopen(7, ALT), "only the offerer reopens")
        self.assertTrue(board.reopen(7, MAIN))
        self.assertIsNone(board.get(7))
        board.open(8, taker_key=ALT, offerer_key=MAIN, offerer_label="the main", card="X")
        board.taker_commit(8, ALT)
        board.taker_finish(8, ALT, False)
        self.assertFalse(board.reopen(8, MAIN), "a failed click is never offered again")


# ---------------------------------------------------------------------------
# Main + alt: the hand-off (AltRollBoard + OpenRolls, as wired in mudae_bot)
# ---------------------------------------------------------------------------

class FakeAccount:
    def __init__(self, key, *, claim=True, busy_for=()):
        self.key = key
        self.claim = claim
        self.busy_for = set(busy_for)  # card ids for which it is busy the first time it is asked


class HandOff:
    """offer_main_rolls_to_alts / offer_one_main_roll / keep_roll_open, one loop, fake clock."""

    def __init__(self, test, *, main_claim, alt, fixed=True):
        self.test = test
        self.board = arc.AltRollBoard()
        self.open = arc.OpenRolls()
        self.main_claim = main_claim
        self.main_busy = False
        self.alt = alt
        self.fixed = fixed
        self.clicks = []
        self.now = 0.0
        self.appeared = {}
        self.taken = set()
        self.log = []

    def claimable(self, card):
        return (card["free"] and card["id"] not in self.taken
                and self.now - self.appeared[card["id"]] <= arc.CLAIM_WINDOW_SECONDS - arc.CLAIM_SAFETY_MARGIN_SECONDS)

    async def judge(self, card):
        reason = None
        if card["id"] in self.alt.busy_for:
            self.alt.busy_for.discard(card["id"])
            reason = "is busy claiming"
        blocker = reason or arc.claim_blocker(claim_available=self.alt.claim, why="min kakera, 1 ka")
        if blocker:
            self.board.taker_pass(card["id"], self.alt.key, blocker)
            return
        if not self.board.taker_commit(card["id"], self.alt.key):
            return
        self.alt.claim = False
        self.clicks.append((self.alt.key, card["name"]))
        self.taken.add(card["id"])
        self.board.taker_finish(card["id"], self.alt.key, True)

    async def offer_one(self, card):
        loop = asyncio.get_running_loop()

        def start(_key):
            loop.create_task(self.judge(card))
            return True

        async def sleep(seconds):
            await asyncio.sleep(seconds)
            return True

        state, _ = await self.board.offer_in_turn(
            card["id"], offerer_key=MAIN, offerer_label="the main", card=card["name"], takers=[self.alt.key],
            start=start, sleep=sleep, decision_timeout=0.5, result_timeout=1.0, step=0.005)
        offer = self.board.get(card["id"])
        reason = getattr(offer, "reason", "")
        if self.fixed and (state == arc.GAVE_UP or (state == arc.PASSED and arc.is_transient_pass(reason))):
            self.open.note(card["id"], card=card["name"], value=card["kakera"],
                           deadline=self.appeared[card["id"]] + arc.CLAIM_WINDOW_SECONDS - arc.CLAIM_SAFETY_MARGIN_SECONDS,
                           payload=card)
            self.log.append(arc.kept_open_line(card["name"], reason))
        else:
            self.open.drop(card["id"])

    async def offer(self, card):
        if self.fixed:
            for item in self.open.better_than(card["kakera"], now=self.now, exclude=card["id"],
                                              claimable=lambda item: self.claimable(item["payload"])):
                self.log.append(arc.reoffer_line(item["card"], item["value"], card["name"], card["kakera"]))
                self.test.assertTrue(self.board.reopen(item["message_id"], MAIN))
                await self.offer_one(item["payload"])
        await self.offer_one(card)

    async def roll(self, card, at):
        """The main's own roll: it claims at once when it can, else the alt is offered it."""
        self.now = at
        self.appeared[card["id"]] = at
        if not card["free"] or card["kakera"] < MIN_KAKERA:
            return
        reason = arc.main_will_not_claim(claim_available=self.main_claim, busy_claiming=self.main_busy)
        if reason is None:
            self.main_claim = False
            self.main_busy = True  # its claim click is being verified
            self.clicks.append((MAIN, card["name"]))
            self.taken.add(card["id"])
            return
        await self.offer(card)

    def run(self, rolls=BATCH, step=ROLL_SECONDS):
        async def go():
            for index, card in enumerate(rolls):
                await self.roll(card, index * step)
        asyncio.run(go())
        return self.clicks


class MainAndAlt(unittest.TestCase):
    def test_offered_once_alt_takes_glados_and_rui_is_lost(self):
        flow = HandOff(self, main_claim=False, alt=FakeAccount(ALT, busy_for={RUI["id"]}), fixed=False)
        self.assertEqual(flow.run(), [(ALT, "GLaDOS")], "offered once: one claim spent on the worse roll")

    def test_rui_offered_again_before_glados(self):
        flow = HandOff(self, main_claim=False, alt=FakeAccount(ALT, busy_for={RUI["id"]}))
        self.assertEqual(flow.run(), [(ALT, "Rui Kamishiro")])
        self.assertTrue(any("again before" in line and "GLaDOS" in line for line in flow.log))

    def test_alt_free_takes_rui_at_once(self):
        flow = HandOff(self, main_claim=False, alt=FakeAccount(ALT))
        self.assertEqual(flow.run(), [(ALT, "Rui Kamishiro")])

    def test_both_have_claims_best_to_the_first(self):
        flow = HandOff(self, main_claim=True, alt=FakeAccount(ALT))
        self.assertEqual(flow.run(), [(MAIN, "Rui Kamishiro"), (ALT, "GLaDOS")])

    def test_rui_window_closed_glados_is_fine(self):
        # Rolls 40 s apart: Rui's window is over when GLaDOS comes, so GLaDOS may take the claim.
        flow = HandOff(self, main_claim=False, alt=FakeAccount(ALT, busy_for={RUI["id"]}))
        self.assertEqual(flow.run(step=20.0), [(ALT, "GLaDOS")])

    def test_alt_without_claim_takes_nothing(self):
        flow = HandOff(self, main_claim=False, alt=FakeAccount(ALT, claim=False))
        self.assertEqual(flow.run(), [])
        self.assertEqual(len(flow.open.better_than(0, now=0.0)), 0, "'has no claim now' is not offered again")


# ---------------------------------------------------------------------------
# Wiring in mudae_bot.py
# ---------------------------------------------------------------------------

class Wiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")

    def section(self, start, end):
        return self.source[self.source.index(start):self.source.index(end)]

    def test_closed_window_is_said(self):
        judge = self.section("async def judge_alt_roll_for_main", "async def roll_interest_here")
        # One copy of each helper (mudae_core.claiming), shared with the panic-window skip.
        self.assertIn('roll_age_seconds(getattr(message, "created_at", None))', judge)
        self.assertIn("window_closed_line(card, age)", judge)
        self.assertIs(arc.window_closed_line, claiming.window_closed_line)
        self.assertEqual(arc.CLAIM_WINDOW_SECONDS, claiming.CLAIM_WINDOW_SECONDS)

    def test_every_skip_is_logged(self):
        claim = self.section("async def claim_character(", "# Check lock and register")
        self.assertIn("it is offered to another account of this profile", claim)
        collected = self.section("async def handle_mudae_messages(", "def regular_kakera_filter_reason")
        self.assertIn("here: it is offered to another account of this profile", collected)

    def test_hand_offs_offer_the_better_roll_first(self):
        mirror = self.section("async def offer_main_rolls_to_alts(items):", "async def main_roll_verdict_for_alts")
        self.assertIn("reoffer_better_open_rolls(", mirror)
        self.assertIn("keep_roll_open(", mirror)
        self.assertIn("async with handoff_offer_lock():", mirror)
        self.assertIn("deadline=open_roll_deadline(message)", mirror)
        smart = self.section("async def smart_share_own_roll", "async def alt_would_claim_own_roll")
        self.assertIn("reoffer_better_open_rolls(", smart)
        self.assertIn("keep_roll_open(", smart)
        self.assertIn("own_busy", smart)
        verdict = self.section("async def main_roll_verdict_for_alts", "async def offer_own_roll_to_alts")
        self.assertIn("busy_claiming=", verdict)


if __name__ == "__main__":
    unittest.main()
