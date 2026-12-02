"""Any account of a profile claims any good roll; at most one $rt per roll.

The case: alt 1 rolled Joel (272 ka), min kakera 150, key mode on. Alt 1
and the main had no claim; another alt had one, and nobody claimed Joel.
Expected, in every mode and with key mode on or off:

A. a good roll of any account is claimed by an account with a claim
   (main to alt, alt to main, alt to alt);
B. with no claim anywhere, ONE account whose own $rt settings allow it uses
   $rt (never two accounts, never a claim and a $rt on the same card);
C. a good roll nobody takes logs one plain line saying why.

Two loops (one per account, like the real runtimes) and the real board,
ranking, $rt rules and lines of ``mudae_core.alt_roll_claim``; the model
follows ``mudae_bot`` (offer_own_roll_to_main, smart_share_own_roll,
share_with_other_alts, offer_one_main_roll, judge_alt_roll_for_main) step by
step, and ``BotWiring`` checks the bot calls those pieces at those places.
Made-up names and ids, no Discord.
"""

import asyncio
import threading
import unittest
from pathlib import Path

from mudae_core import alt_roll_claim as arc
from mudae_core import logs
from mudae_core import main_alt_coop as coop
from mudae_core.claiming import restore_rule

ROOT = Path(__file__).resolve().parents[1]
MAIN, ALT1, ALT2, ALT3 = "p#main", "p#alt1", "p#alt2", "p#alt3"
ORDER = [MAIN, ALT1, ALT2, ALT3]
LABELS = {MAIN: "the main", ALT1: "alt 1", ALT2: "alt 2", ALT3: "alt 3"}
JOEL = {"id": 272, "name": "Joel", "kakera": 272}
MIN_KAKERA = 150

SMART, WHEN_ALT, PREFER_MAIN = arc.MODE_SMART, arc.MODE_WHEN_ALT_PASSES, arc.MODE_PREFER_MAIN
ALL_MODES = (SMART, WHEN_ALT, PREFER_MAIN)


class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coroutine, timeout=30):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class Account:
    """One running account: its own claim rules, claim, $rt and $rt settings."""

    def __init__(self, key, thread, *, claim=False, rt=False, auto_rt=False, rt_only_self=False, rt_min=0,
                 valuable=False, valuable_min=300, min_kakera=MIN_KAKERA, wishlist=(), key_mode=True,
                 rolling=False, collected=(), paused=False, judge_delay=0.0):
        self.key = key
        self.thread = thread
        self.claim = claim
        self.rt = rt
        # The one $rt rule of an account (client_restore_rule).
        self.auto_rt, self.rt_min = restore_rule(auto_rt_enabled=auto_rt, rt_min_kakera=rt_min,
                                                 valuable_on=valuable, valuable_min=valuable_min)
        self.rt_only_self = rt_only_self
        self.min_kakera = min_kakera
        self.wishlist = list(wishlist)
        self.key_mode = key_mode
        self.rolling = rolling
        self.collected = list(collected)
        self.paused = paused
        self.judge_delay = judge_delay

    def interest(self, card):
        return arc.card_interest(name=card["name"], wishlist=self.wishlist, kakera=card["kakera"],
                                 min_kakera=self.min_kakera)

    def restore_min(self):
        return self.rt_min or self.min_kakera  # "Minimum Value for $rt" 0 = "Minimum Value to Claim"

    def rt_blocker(self, own_roll, card=None):
        wanted, why = self.interest(card) if card else (False, "")
        return arc.handoff_restore_blocker(
            rt_available=self.rt, auto_rt_enabled=self.auto_rt, rt_only_self_rolls=self.rt_only_self,
            own_roll=own_roll, kakera=card["kakera"] if card else None, restore_min_kakera=self.restore_min(),
            own_wish=bool(wanted and not arc.is_value_reason(why)), restore_for_wishlist=False)

    def handoff_claim_kind(self, own_roll=False):
        """_AccountLink.handoff_claim_kind: a quick look, value not checked yet."""
        if self.paused:
            return None, "is paused"
        kind, reason = arc.claim_kind(claim_available=self.claim, restore_blocker=self.rt_blocker(own_roll))
        if kind is None:
            return None, ("has no claim now" if reason == "has no claim and no $rt now" else reason)
        if self.rolling and coop.rolling_blocks_taking(self.key_mode):
            return None, "is rolling its own batch"
        return kind, None

    def would_claim_own(self, card, *, other_has_claim):
        """alt_would_claim_own_roll (claim_first)."""
        wanted, _ = self.interest(card)
        if not wanted or self.paused:
            return False
        if self.claim:
            return True
        kind = arc.RESTORE if self.rt_blocker(True, card) is None else None
        return arc.roller_keeps(good=True, kind=kind, other_has_claim=other_has_claim)


class Profile:
    def __init__(self, threads, mode=SMART, main_claims=True, alts_claim=True, **accounts):
        self.board = arc.AltRollBoard()
        self.mode = mode
        self.main_claims = main_claims
        self.alts_claim = alts_claim
        self.accounts = {key: accounts[key] for key in ORDER if key in accounts}
        self.threads = threads
        self.lock = threading.Lock()
        self.actions = []   # (who, "claim" | "rt+claim", card id): every click and $rt of the profile
        self.logs = []      # (who, line) at INFO level and above
        self.reserved_rt = set()

    # -- the shared world -------------------------------------------------
    def act(self, who, card, use_rt):
        with self.lock:
            if any(item[2] == card["id"] for item in self.actions):
                return False
            if use_rt:
                if card["id"] in self.reserved_rt:  # ClaimCoordinator.reserve_restore: one $rt per roll
                    return False
                self.reserved_rt.add(card["id"])
                self.accounts[who].rt = False
            else:
                self.accounts[who].claim = False
            self.actions.append((who, "rt+claim" if use_rt else "claim", card["id"]))
            return True

    def smart_on(self):
        return arc.smart_on(self.mode, self.main_claims, self.alts_claim)

    def others(self, roller):
        return [key for key in self.accounts if key != roller]

    def sibling_has_free_claim(self, roller, exclude=()):
        return any(self.accounts[key].handoff_claim_kind()[0] == arc.CLAIM
                   for key in self.others(roller) if key not in exclude)

    # -- judge_alt_roll_for_main ------------------------------------------
    async def judge(self, key, card, roller_label, trusted_why):
        account = self.accounts[key]
        if account.judge_delay:
            await asyncio.sleep(account.judge_delay)
        offer = self.board.get(card["id"])
        own_roll = getattr(offer, "offerer_key", None) == key
        if trusted_why:
            wanted, why = True, trusted_why
        else:
            wanted, why = account.interest(card)
        if not wanted:
            self.board.taker_pass(card["id"], key, why)
            return
        rt_reason = "" if account.claim else (account.rt_blocker(own_roll, card) or "")
        use_restore = not account.claim and not rt_reason
        blocker = arc.claim_blocker(
            paused=account.paused,
            claim_available=account.claim or use_restore,
            key_mode_kakera_only=account.key_mode and not account.claim and not account.rt,
            rolling=not own_roll and ((account.rolling and coop.rolling_blocks_taking(account.key_mode))
                                      or arc.collected_rolls_block(account.key_mode, account.collected,
                                                                   card["kakera"])),
            why=why)
        if blocker == "has no claim now" and rt_reason:
            blocker = rt_reason
        if blocker is not None:
            self.board.taker_pass(card["id"], key, blocker)
            return
        if not self.board.taker_commit(card["id"], key):
            return
        self.logs.append((key, arc.taken_line(card["name"], roller_label, why)))
        claimed = False
        try:
            await asyncio.sleep(0.005)  # snipe delay
            claimed = self.act(key, card, use_restore)
            if claimed and use_restore:
                self.logs.append((key, arc.rt_taken_line(card["name"], roller_label)))
        finally:
            self.board.taker_finish(card["id"], key, claimed)

    def start(self, key, card, roller_label, why):
        asyncio.run_coroutine_threadsafe(self.judge(key, card, roller_label, why), self.threads[key].loop)
        return True

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)
        return True

    async def offer(self, roller, card, takers, whys, candidates):
        return await self.board.offer_in_turn(
            card["id"], offerer_key=roller, offerer_label=LABELS[roller], card=card["name"], takers=takers,
            start=lambda key: self.start(key, card, LABELS[roller], whys.get(key)),
            sleep=self.sleep, candidates=candidates, decision_timeout=1.0, result_timeout=2.0, step=0.005)

    # -- smart_share_own_roll ---------------------------------------------
    async def smart_share(self, roller, card, exclude=None):
        exclude = dict(exclude or {})
        me = self.accounts[roller]
        own_wanted, own_why = me.interest(card)
        own_rt_blocker = me.rt_blocker(True, card)
        own_open = not me.paused and not (me.key_mode and not me.claim and not me.rt) and bool(
            me.claim or (own_wanted and own_rt_blocker is None))
        own_reason = None if own_open else ("has no claim now" if not own_wanted or me.claim
                                            else own_rt_blocker or "has no claim now")
        good, whys, can, reasons = {roller: own_wanted}, {roller: own_why}, {roller: own_open}, {roller: own_reason}
        restore_only = set() if (me.claim or not own_open) else {roller}
        for key in self.others(roller):
            good[key], whys[key] = self.accounts[key].interest(card)
            kind, why = (None, exclude[key]) if key in exclude else self.accounts[key].handoff_claim_kind()
            can[key], reasons[key] = kind is not None, why
            if kind == arc.RESTORE:
                restore_only.add(key)
        ranking = arc.smart_ranking(roller=roller, order=list(self.accounts), good=good, can_claim=can,
                                    restore_only=restore_only, main_key=MAIN)
        if not ranking:
            if any(good.values()):
                self.logs.append((roller, arc.nobody_line(card["name"], LABELS[roller],
                                                          [(LABELS[key], reasons.get(key)) for key in self.accounts],
                                                          kakera=card["kakera"])))
            return None
        if ranking[0] == roller and good[roller]:
            return None  # its own rules
        takers = []
        for key in ranking:
            if key == roller and good[roller]:
                break
            takers.append(key)
        first_why = next(whys[key] for key in self.accounts if good.get(key))
        state, taker = await self.offer(roller, card, takers,
                                        {key: whys[key] if good[key] else first_why for key in takers},
                                        self.others(roller))
        if state in (arc.CLAIMED, arc.TAKING):
            if state == arc.CLAIMED:
                reason = arc.smart_reason(taker, roller=roller, good=good, can_claim=can, labels=LABELS)
                self.logs.append((taker, arc.smart_line(card["name"], LABELS[roller], LABELS[taker], reason)))
            return True
        if state == arc.PASSED and not (good[roller] and can[roller]):
            passed = [(LABELS[key], why) for key, why in self.board.passes(card["id"])]
            self.logs.append((roller, arc.nobody_line(card["name"], LABELS[roller], passed, kakera=card["kakera"])))
        return False

    # -- offer_own_roll_to_main (old modes) + share_with_other_alts --------
    async def old_alt_roll(self, roller, card):
        me = self.accounts[roller]
        alt_wants = me.would_claim_own(card, other_has_claim=self.sibling_has_free_claim(roller))
        main = self.accounts.get(MAIN)
        if main is None:
            main_reason = "is not running"
        elif not self.main_claims:
            main_reason = "does not take alt rolls (Main claims good rolls made by its alts is off)"
        elif not arc.main_should_be_asked(self.mode, alt_wants):
            return None
        else:
            kind, why = main.handoff_claim_kind()
            main_reason = arc.main_kind_for_alt_roll(kind, why, others_have_claim=bool(
                me.claim or self.sibling_has_free_claim(roller, exclude={MAIN})))
        if main_reason:
            if alt_wants:
                return None
            return await self.share_with_other_alts(roller, card, {MAIN: main_reason} if main else {})
        if self.board.open(card["id"], taker_key=MAIN, offerer_key=roller, offerer_label=LABELS[roller],
                           card=card["name"]) is None:
            return None
        self.start(MAIN, card, LABELS[roller], None)
        state = await self.board.wait_for_taker(card["id"], roller, sleep=self.sleep, decision_timeout=1.0,
                                                result_timeout=2.0, step=0.005)
        if state in (arc.CLAIMED, arc.TAKING):
            return True
        if arc.fallback_to_alts(self.board.state(card["id"]), roller_keeps_it=alt_wants):
            passes = self.board.passes(card["id"])
            return await self.share_with_other_alts(roller, card, {MAIN: passes[-1][1] if passes else "passed"})
        return False

    async def share_with_other_alts(self, roller, card, exclude):
        if self.board.get(card["id"]) is not None and not self.board.reopen(card["id"], roller):
            return None
        return await self.smart_share(roller, card, exclude=exclude)

    # -- offer_own_roll_to_alts (old modes): main_roll_verdict_for_alts + offer_one_main_roll
    async def old_main_roll(self, card):
        main = self.accounts[MAIN]
        wanted, why = main.interest(card)
        if not wanted:
            return None
        restore_usable = main.rt_blocker(True, card) is None and not self.sibling_has_free_claim(MAIN)
        reason = arc.main_will_not_claim(claim_available=main.claim, restore_usable=restore_usable)
        if reason is None:
            return None
        kinds, reasons, takers = {}, [], []
        for key in self.others(MAIN):
            kind, why_not = self.accounts[key].handoff_claim_kind()
            if kind is None:
                reasons.append("{} {}".format(LABELS[key], why_not))
                continue
            kinds[key] = kind
            takers.append(key)
        takers = arc.claims_first(takers, kinds)
        if not takers:
            self.logs.append((MAIN, arc.nobody_line(card["name"], "the main",
                                                    [("the main", reason[len("the main "):])]
                                                    + [(text, "") for text in reasons], kakera=card["kakera"])))
            return False
        state, _ = await self.offer(MAIN, card, takers, {key: why for key in takers}, ())
        if state in (arc.CLAIMED, arc.TAKING):
            return True
        if state == arc.PASSED:
            passed = [(LABELS[key], why_not) for key, why_not in self.board.passes(card["id"])]
            self.logs.append((MAIN, arc.nobody_line(card["name"], "the main",
                                                    [("the main", reason[len("the main "):])] + passed,
                                                    kakera=card["kakera"])))
        return False

    # -- the roller's own claim paths after the hand-off -------------------
    def own_rules(self, roller, card):
        me = self.accounts[roller]
        if self.board.blocks_claim(card["id"], roller) or any(item[2] == card["id"] for item in self.actions):
            return
        wanted, _ = me.interest(card)
        if not wanted or me.paused:
            return
        if me.claim:
            self.act(roller, card, False)
        elif me.rt_blocker(True, card) is None:
            self.act(roller, card, True)

    async def roll(self, roller, card):
        """One roll of ``roller``: the hand-off of its mode, then its own claim paths."""
        left = None
        if self.smart_on():
            left = await self.smart_share(roller, card)
        elif roller == MAIN and (self.alts_claim):
            left = await self.old_main_roll(card)
        elif roller != MAIN and (self.main_claims or self.alts_claim):
            left = await self.old_alt_roll(roller, card)
        if left is not True:
            self.own_rules(roller, card)
        return left


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.threads = {key: LoopThread() for key in ORDER}

    def tearDown(self):
        for thread in self.threads.values():
            thread.stop()

    def profile(self, mode=SMART, main_claims=True, alts_claim=True, key_mode=True, **specs):
        accounts = {key: Account(key, self.threads[key], key_mode=key_mode, **spec) for key, spec in specs.items()}
        return Profile(self.threads, mode=mode, main_claims=main_claims, alts_claim=alts_claim, **accounts)

    def roll(self, profile, roller, card=JOEL):
        left = self.threads[roller].run(profile.roll(roller, card))
        for thread in self.threads.values():
            thread.run(asyncio.sleep(0.03))
        return left

    def assert_one(self, profile, who, how="claim", card=JOEL):
        self.assertEqual(profile.actions, [(who, how, card["id"])])

    # -- A: the owner's case and its mirrors, every mode, key mode on/off --
    def test_owner_case_alt2_claims_alt1s_roll_in_every_mode(self):
        for mode in ALL_MODES:
            for key_mode in (True, False):
                for switches in ((True, True), (True, False), (False, True)):
                    with self.subTest(mode=mode, key_mode=key_mode, switches=switches):
                        p = self.profile(mode, *switches, key_mode=key_mode,
                                         **{MAIN: {}, ALT1: {}, ALT2: {"claim": True}})
                        self.roll(p, ALT1)
                        self.assert_one(p, ALT2)

    def test_both_switches_off_nothing_is_shared(self):
        p = self.profile(SMART, False, False, **{MAIN: {}, ALT1: {}, ALT2: {"claim": True}})
        self.roll(p, ALT1)
        self.assertEqual(p.actions, [], "both switches off: each account only claims its own rolls (as before)")

    def test_alt_to_main_every_mode(self):
        for mode in ALL_MODES:
            with self.subTest(mode=mode):
                p = self.profile(mode, **{MAIN: {"claim": True}, ALT1: {}, ALT2: {}})
                self.roll(p, ALT1)
                self.assert_one(p, MAIN)

    def test_main_to_alt_every_mode(self):
        for mode in ALL_MODES:
            for key_mode in (True, False):
                with self.subTest(mode=mode, key_mode=key_mode):
                    p = self.profile(mode, key_mode=key_mode, **{MAIN: {}, ALT1: {}, ALT2: {"claim": True}})
                    self.roll(p, MAIN)
                    self.assert_one(p, ALT2)

    def test_alt_to_alt_when_the_main_is_not_running(self):
        for mode in ALL_MODES:
            with self.subTest(mode=mode):
                p = self.profile(mode, **{ALT1: {}, ALT2: {"claim": True}})
                self.roll(p, ALT1)
                self.assert_one(p, ALT2)

    def test_alt_to_alt_when_main_passes_for_its_own_rules(self):
        # The main's minimum is higher: the main passes, alt 2 (min 150) takes it.
        for mode in (WHEN_ALT, PREFER_MAIN):
            with self.subTest(mode=mode):
                p = self.profile(mode, **{MAIN: {"claim": True, "min_kakera": 500}, ALT1: {}, ALT2: {"claim": True}})
                self.roll(p, ALT1)
                self.assert_one(p, ALT2)

    def test_roller_with_a_claim_keeps_its_roll_in_old_modes(self):
        p = self.profile(WHEN_ALT, **{MAIN: {"claim": True}, ALT1: {"claim": True}, ALT2: {"claim": True}})
        self.roll(p, ALT1)
        self.assert_one(p, ALT1)
        p = self.profile(PREFER_MAIN, **{MAIN: {"claim": True}, ALT1: {"claim": True}, ALT2: {"claim": True}})
        self.roll(p, ALT1)
        self.assert_one(p, MAIN)

    def test_kept_rolls_do_not_lose_the_roll(self):
        # A taker in key mode keeping rolls (below the minimum) for the end of its batch.
        for mode in ALL_MODES:
            with self.subTest(mode=mode):
                p = self.profile(mode, **{MAIN: {}, ALT1: {}, ALT2: {"claim": True, "rolling": True,
                                                                      "collected": [90, 120]}})
                self.roll(p, ALT1)
                self.assert_one(p, ALT2)
        # Outside key mode a batch still in progress keeps the taker out (it is decided again later).
        p = self.profile(SMART, key_mode=False, **{MAIN: {}, ALT1: {}, ALT2: {"claim": True, "rolling": True}})
        self.roll(p, ALT1)
        self.assertEqual(p.actions, [])
        self.assertTrue(arc.is_transient_pass("is rolling its own batch"), "kept open and offered again")
        # A kept roll worth at least as much still blocks (its own better roll first).
        self.assertTrue(arc.collected_rolls_block(True, [300], 272))
        self.assertFalse(arc.collected_rolls_block(True, [90], 272))
        self.assertTrue(arc.collected_rolls_block(False, [90], 272))

    # -- B: one $rt when nobody has a claim --------------------------------
    def test_alt_rt_for_another_alts_roll(self):
        for mode in ALL_MODES:
            with self.subTest(mode=mode):
                p = self.profile(mode, **{MAIN: {}, ALT1: {}, ALT2: {"rt": True, "auto_rt": True}})
                self.roll(p, ALT1)
                self.assert_one(p, ALT2, "rt+claim")

    def test_alt_rt_for_the_mains_roll_and_main_rt_for_an_alts_roll(self):
        for mode in ALL_MODES:
            with self.subTest(mode=mode, direction="main to alt"):
                p = self.profile(mode, **{MAIN: {}, ALT1: {"rt": True, "auto_rt": True}})
                self.roll(p, MAIN)
                self.assert_one(p, ALT1, "rt+claim")
            with self.subTest(mode=mode, direction="alt to main"):
                p = self.profile(mode, **{MAIN: {"rt": True, "auto_rt": True}, ALT1: {}})
                self.roll(p, ALT1)
                self.assert_one(p, MAIN, "rt+claim")

    def test_a_free_claim_comes_before_any_rt(self):
        for mode in ALL_MODES:
            for roller in (MAIN, ALT1):
                with self.subTest(mode=mode, roller=roller):
                    specs = {MAIN: {"rt": True, "auto_rt": True}, ALT1: {"rt": True, "auto_rt": True},
                             ALT2: {"claim": True}}
                    p = self.profile(mode, **specs)
                    self.roll(p, roller)
                    self.assert_one(p, ALT2)
                    self.assertTrue(p.accounts[MAIN].rt and p.accounts[ALT1].rt, "no $rt was spent")

    def test_rt_race_exactly_one_account_acts(self):
        import random
        rng = random.Random(272)
        for index in range(24):
            mode = ALL_MODES[index % 3]
            specs = {key: {"rt": rng.random() < 0.8, "auto_rt": True, "claim": rng.random() < 0.2,
                           "judge_delay": rng.uniform(0, 0.02)} for key in ORDER}
            roller = rng.choice(ORDER)
            card = {"id": 1000 + index, "name": "Joel", "kakera": 272}
            with self.subTest(index=index, mode=mode, roller=roller):
                p = self.profile(mode, **specs)
                self.roll(p, roller, card)
                self.assertLessEqual(len(p.actions), 1, p.actions)
                if any(spec["claim"] or spec["rt"] for spec in specs.values()):
                    self.assertEqual(len(p.actions), 1, "someone could: exactly one acts")
                if any(spec["claim"] for spec in specs.values()):
                    self.assertEqual(p.actions[0][1], "claim", "a free claim before any $rt")

    def test_two_accounts_able_to_rt_one_does(self):
        p = self.profile(SMART, **{MAIN: {}, ALT1: {}, ALT2: {"rt": True, "auto_rt": True},
                                   ALT3: {"rt": True, "auto_rt": True}})
        self.roll(p, ALT1)
        self.assert_one(p, ALT2, "rt+claim")
        self.assertTrue(p.accounts[ALT3].rt, "alt 3 kept its $rt")

    def test_the_next_account_rts_when_the_first_one_s_rules_forbid_it(self):
        # alt 2 keeps its $rt for its own rolls; alt 3 may: alt 3 uses $rt.
        p = self.profile(SMART, **{MAIN: {}, ALT1: {}, ALT2: {"rt": True, "auto_rt": True, "rt_only_self": True},
                                   ALT3: {"rt": True, "auto_rt": True}})
        self.roll(p, ALT1)
        self.assert_one(p, ALT3, "rt+claim")

    def test_rt_settings_that_block_rt_across_accounts(self):
        cases = {
            "$rt only on own rolls": ({"rt": True, "auto_rt": True, "rt_only_self": True},
                                      "$rt only on own rolls keeps its $rt for its own rolls"),
            "Use $rt Automatically off": ({"rt": True}, "Use $rt Automatically is off"),
            "$rt minimum above the value": ({"rt": True, "auto_rt": True, "rt_min": 400},
                                            "272 ka is below its $rt minimum (400 ka)"),
            "Use $rt for a valuable roll below its value": ({"rt": True, "valuable": True, "valuable_min": 300},
                                                            "272 ka is below its $rt minimum (300 ka)"),
            "no $rt": ({}, "has no claim now"),
        }
        for name, (spec, reason) in cases.items():
            for mode in ALL_MODES:
                with self.subTest(setting=name, mode=mode):
                    p = self.profile(mode, **{MAIN: {}, ALT1: {}, ALT2: spec})
                    self.roll(p, ALT1)
                    self.assertEqual(p.actions, [])
                    lines = [line for who, line in p.logs if who == ALT1]
                    self.assertEqual(len(lines), 1, p.logs)
                    self.assertIn("nobody of this profile can claim it now", lines[0])
                    self.assertIn("alt 2", lines[0])
                    self.assertIn(reason, lines[0])
        # "Use $rt for a valuable roll" at or above its value: $rt is used even with Auto $rt off.
        p = self.profile(SMART, **{MAIN: {}, ALT1: {}, ALT2: {"rt": True, "valuable": True, "valuable_min": 250}})
        self.roll(p, ALT1)
        self.assert_one(p, ALT2, "rt+claim")

    def test_rt_only_self_still_allows_the_roller_its_own_roll(self):
        p = self.profile(SMART, **{MAIN: {}, ALT1: {"rt": True, "auto_rt": True, "rt_only_self": True}, ALT2: {}})
        self.roll(p, ALT1)
        self.assert_one(p, ALT1, "rt+claim")

    # -- C: one plain line --------------------------------------------------
    def test_one_line_when_nobody_can(self):
        for mode in ALL_MODES:
            for roller in (MAIN, ALT1):
                with self.subTest(mode=mode, roller=roller):
                    p = self.profile(mode, **{MAIN: {}, ALT1: {}, ALT2: {"paused": True}})
                    self.roll(p, roller)
                    self.assertEqual(p.actions, [])
                    lines = [line for who, line in p.logs]
                    self.assertEqual(len(lines), 1, lines)
                    self.assertIn("Not claiming Joel (rolled by {}, 272 ka)".format(LABELS[roller]), lines[0])
                    self.assertIn("alt 2 is paused", lines[0])

    def test_one_line_names_every_taker_that_passed(self):
        # Both alts were seen with a claim, then both lost it before judging.
        p = self.profile(SMART, key_mode=False, **{MAIN: {}, ALT1: {}, ALT2: {"claim": True}, ALT3: {"claim": True}})
        original = p.judge

        async def judge(key, card, roller_label, why):
            p.accounts[key].claim = False
            await original(key, card, roller_label, why)

        p.judge = judge
        self.roll(p, ALT1)
        self.assertEqual(p.actions, [])
        self.assertEqual(p.logs, [(ALT1, "Not claiming Joel (rolled by alt 1, 272 ka): nobody of this "
                                         "profile can claim it now - alt 2 has no claim and no $rt now; "
                                         "alt 3 has no claim and no $rt now")])

    def test_lines(self):
        self.assertEqual(arc.nobody_line("Joel", "alt 1", [("the main", "has no claim now"), ("alt 2 is paused", "")],
                                         kakera=272),
                         "Not claiming Joel (rolled by alt 1, 272 ka): nobody of this profile can claim it "
                         "now - the main has no claim now; alt 2 is paused")
        self.assertEqual(arc.rt_taken_line("Joel", "alt 1"), "took Joel rolled by alt 1 with $rt")


class PureRules(unittest.TestCase):
    def test_ranking_claims_before_rt(self):
        order = [MAIN, ALT1, ALT2]
        good = {MAIN: True, ALT1: True, ALT2: True}
        can = {MAIN: True, ALT1: True, ALT2: True}
        self.assertEqual(arc.smart_ranking(roller=ALT1, order=order, good=good, can_claim=can, main_key=MAIN,
                                           restore_only={MAIN, ALT1}), [ALT2, MAIN, ALT1])
        self.assertEqual(arc.smart_ranking(roller=ALT1, order=order, good=good, can_claim=can, main_key=MAIN),
                         [MAIN, ALT1, ALT2], "without $rt-only accounts: as before")
        # A claim not good for its owner still comes before a $rt of an account it is good for.
        self.assertEqual(arc.smart_ranking(roller=ALT1, order=order, good={ALT1: True}, can_claim=can,
                                           main_key=MAIN, restore_only={ALT1}), [MAIN, ALT2, ALT1])

    def test_restore_blocker(self):
        allowed = dict(rt_available=True, auto_rt_enabled=True, rt_only_self_rolls=False, kakera=272,
                       restore_min_kakera=150)
        self.assertIsNone(arc.handoff_restore_blocker(**allowed))
        self.assertIsNotNone(arc.handoff_restore_blocker(**dict(allowed, rt_only_self_rolls=True)))
        self.assertIsNone(arc.handoff_restore_blocker(**dict(allowed, rt_only_self_rolls=True, own_roll=True)))
        self.assertIsNotNone(arc.handoff_restore_blocker(**dict(allowed, restore_min_kakera=300)))
        self.assertIsNone(arc.handoff_restore_blocker(**dict(allowed, restore_min_kakera=300, own_wish=True,
                                                             restore_for_wishlist=True)))
        self.assertIsNotNone(arc.handoff_restore_blocker(**dict(allowed, rt_in_flight=True)))
        self.assertIsNone(arc.handoff_restore_blocker(**dict(allowed, kakera=None, restore_min_kakera=999)),
                          "the quick look does not know the value yet")

    def test_fallback_and_roller(self):
        self.assertTrue(arc.fallback_to_alts(arc.PASSED, roller_keeps_it=False))
        self.assertTrue(arc.fallback_to_alts(arc.GAVE_UP, roller_keeps_it=False))
        self.assertTrue(arc.fallback_to_alts(None, roller_keeps_it=False))
        self.assertFalse(arc.fallback_to_alts(arc.FAILED, roller_keeps_it=False), "the main acted: nobody else")
        self.assertFalse(arc.fallback_to_alts(arc.TAKING, roller_keeps_it=False))
        self.assertFalse(arc.fallback_to_alts(arc.PASSED, roller_keeps_it=True))
        self.assertTrue(arc.roller_keeps(good=True, kind=arc.CLAIM, other_has_claim=True))
        self.assertFalse(arc.roller_keeps(good=True, kind=arc.RESTORE, other_has_claim=True))
        self.assertTrue(arc.roller_keeps(good=True, kind=arc.RESTORE, other_has_claim=False))
        self.assertIsNone(arc.main_kind_for_alt_roll(arc.RESTORE, None, others_have_claim=False))
        self.assertIn("another account has a claim", arc.main_kind_for_alt_roll(arc.RESTORE, None, others_have_claim=True))
        self.assertEqual(arc.claims_first([ALT1, ALT2, ALT3], {ALT1: arc.RESTORE, ALT2: arc.CLAIM, ALT3: arc.RESTORE}),
                         [ALT2, ALT1, ALT3])

    def test_board_keeps_every_pass(self):
        board = arc.AltRollBoard()
        board.open(5, taker_key=ALT2, offerer_key=ALT1, candidates=[ALT3])
        board.taker_pass(5, ALT2, "is paused")
        board.pass_on(5, ALT1, ALT3)
        board.taker_pass(5, ALT3, "has no claim now")
        self.assertEqual(board.passes(5), [(ALT2, "is paused"), (ALT3, "has no claim now")])


class BotWiring(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")

    def part(self, start, end):
        return self.source[self.source.index(start):self.source.index(end)]

    def test_alt_roll_hook_and_alt_to_alt(self):
        hook = self.source[self.source.index(
            "if character_roll_origin is not None and (getattr(client, _alt_claim.SETTING, False)"):][:300]
        self.assertIn("alt_handoff_on()", hook, "alt to alt also with only Alts claim good rolls made by the main")
        offer = self.part("async def offer_own_roll_to_main", "async def finish_offer_to_main(")
        # Smart decides before any look at the main (alt to alt without a running main in this channel).
        self.assertLess(offer.index("return await smart_share_own_roll(message, background=background)"),
                        offer.index("main_link.channel_id != message.channel.id"))
        self.assertIn("_alt_claim.main_kind_for_alt_roll(", offer)
        self.assertIn("return await share_with_other_alts(", offer)
        self.assertIn("_alt_claim.fallback_to_alts(state, roller_keeps_it=alt_wants)", offer)
        beside = self.part("async def finish_offer_to_main_beside", "def schedule_kakera_share")
        self.assertIn("_alt_claim.fallback_to_alts(state, roller_keeps_it=alt_wanted)", beside)
        share = self.part("async def share_with_other_alts", "async def offer_own_roll_to_main")
        self.assertIn("_alt_roll_board.reopen(message.id, link.key)", share)
        self.assertIn("smart_share_own_roll(fresh, background=background, exclude=exclude)", share)

    def test_smart_claims_before_rt_and_one_line(self):
        smart = self.part("async def smart_share_own_roll", "async def alt_would_claim_own_roll")
        self.assertIn("restore_only=restore_only", smart)
        self.assertIn("handle.handoff_claim_kind()", smart)
        self.assertNotIn("ROLL_ON_SETTING", smart, "$rt by each account's own settings")
        self.assertEqual(smart.count("_alt_claim.nobody_line("), 2)
        self.assertNotIn("claim_character(", smart)

    def test_judge_rt_any_direction(self):
        judge = self.part("async def judge_alt_roll_for_main", "client._account_link.judge_alt_roll = ")
        self.assertIn("is_snipe=not own_roll", judge, "$rt only on own rolls is checked by claim_character")
        self.assertIn("_alt_claim.collected_rolls_block(", judge)
        self.assertIn("_alt_claim.rt_taken_line(card, roller_label)", judge)
        passed = judge[judge.index("if blocker is not None:"):][:400]
        self.assertIn('"DEBUG", client)', passed)
        restore = self.part("async def alt_restore_for_main_roll", "async def find_own_copy")
        self.assertIn("_alt_claim.handoff_restore_blocker(", restore)
        self.assertIn("auto_rt_enabled=restore_rule_now()[0]", restore, "the one client_restore_rule")
        self.assertNotIn("ROLL_ON_SETTING", restore)

    def test_main_roll_paths(self):
        verdict = self.part("async def main_roll_verdict_for_alts", "async def offer_own_roll_to_alts")
        self.assertIn("not sibling_has_free_claim(message.channel.id)", verdict, "its $rt only when no alt has a claim")
        takers = self.part("def alt_takers_for_this_main", "# Across the accounts of the profile")
        self.assertIn("_alt_claim.claims_first(", takers)
        one = self.part("async def offer_one_main_roll", "async def main_roll_verdict_for_alts")
        self.assertEqual(one.count("_alt_claim.nobody_line("), 2)

    def test_link_quick_look(self):
        link = self.part("    def alt_roll_precheck(self", "    def handoff_capacity(self")
        self.assertIn("_alt_claim.handoff_restore_blocker(", link)
        self.assertIn("auto_rt_enabled=client_rt_automatic(client)", link, "the one client_restore_rule")
        self.assertIn("rt_only_self_rolls", link)
        self.assertNotIn("ROLL_ON_SETTING", link)

    def test_own_path_stays_quiet_when_the_hand_off_explains(self):
        self.assertEqual(self.source.count('"DEBUG" if handoff_explains(message.id, message.channel.id) else "CLAIM"'), 1)

    def test_new_lines_classify_as_main_alt(self):
        bot_lines = (
            "nobody else of this profile took Joel; alt 1 follows its own rules.",
            "Main is paused at the key limit; no hand-off of Joel to the main.",
            "Main does not roll in this channel; no hand-off of Joel to the main.",
        )
        self.assertIn('f"nobody else of this profile took {card}; {roller_label} follows its own rules."', self.source)
        self.assertIn('f"Main {main_reason}; no hand-off of {card} to the main."', self.source)
        reasons = [("the main", "takes kakera only (no claim and no $rt)"), ("alt 1 is paused at the key limit", ""),
                   ("alt 2", arc.handoff_restore_blocker(rt_available=True, auto_rt_enabled=False,
                                                         rt_only_self_rolls=False)),
                   ("alt 3", arc.handoff_restore_blocker(rt_available=True, auto_rt_enabled=True,
                                                         rt_only_self_rolls=True))]
        for message in (arc.nobody_line("Joel", "alt 1", reasons, kakera=272), arc.nobody_line("Joel", "the main", []),
                        arc.rt_taken_line("Joel", "alt 1"), arc.rt_taken_line("Joel", "the main")) + bot_lines:
            for kind in ("INFO", "CLAIM", "DEBUG"):
                with self.subTest(message=message, kind=kind):
                    self.assertEqual(logs.classify_feature(message, kind), "main_alt")
        self.assertEqual(logs.classify_feature("Key limit reached: pausing.", "WARN"), "key_limit")

    def test_plain_ascii_lines(self):
        for line in (arc.nobody_line("Joel", "alt 1", [("the main", "has no claim now")], kakera=272),
                     arc.rt_taken_line("Joel", "alt 1"),
                     arc.handoff_restore_blocker(rt_available=True, auto_rt_enabled=False, rt_only_self_rolls=False),
                     arc.handoff_restore_blocker(rt_available=True, auto_rt_enabled=True, rt_only_self_rolls=True)):
            self.assertTrue(line.isascii(), line)


if __name__ == "__main__":
    unittest.main()
