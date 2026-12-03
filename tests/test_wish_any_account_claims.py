"""A card wished by an account of the profile is claimed by exactly one account.

The report: the main rolled a card with a sphere that spawned a second card
(285 ka, below the 300 ka minimum) wished by the main. The main had a free
claim (its $rt had just been acknowledged). Alt 3 took the card through
"Main Account Sync", its click did not land, it retried once, and nobody else
was asked; the player claimed it by hand. Every other claim path of the app
(the main's too) skipped the card silently because alt 3 held it in the
process-wide claim lock.

Expected now, for a card wished by ANY account of the profile and rolled by
ANYONE: one account claims it, asked in this order: the wisher with a free
claim, the wisher with its own $rt (its $rt settings), any other account with a
free claim, any other account whose $rt rules allow; a click that does not land
lets the next account try inside the claim window; a wish ignores the minimum
kakera value; a skip logs one line with each account's reason. The same rule
holds for another player's roll that two or more accounts may snipe.

Real board, ranking and lines of ``mudae_core.alt_roll_claim``; one loop per
account like the real runtimes; ``BotWiring`` checks the bot calls them at those
places. Made-up names and ids, no Discord.
"""

import asyncio
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from mudae_core import alt_roll_claim as arc

ROOT = Path(__file__).resolve().parents[1]
MAIN, ALT1, ALT2, ALT3 = "q#main", "q#alt1", "q#alt2", "q#alt3"
ORDER = [MAIN, ALT1, ALT2, ALT3]
LABELS = {MAIN: "the main", ALT1: "alt 1", ALT2: "alt 2", ALT3: "alt 3"}
CLAIM, RT = arc.CLAIM, arc.RESTORE


class WishRanking(unittest.TestCase):
    def test_the_wisher_with_a_free_claim_comes_first(self):
        # The log: the main wished it and had a claim; alt 3 had a claim too.
        kinds = {MAIN: CLAIM, ALT1: CLAIM, ALT2: CLAIM, ALT3: CLAIM}
        self.assertEqual(arc.wish_ranking(ORDER, {MAIN}, kinds), [MAIN, ALT1, ALT2, ALT3])
        self.assertEqual(arc.wish_ranking(ORDER, {ALT3}, kinds)[0], ALT3)

    def test_the_wisher_with_only_its_rt_comes_before_the_others(self):
        kinds = {MAIN: RT, ALT1: CLAIM, ALT2: None, ALT3: RT}
        self.assertEqual(arc.wish_ranking(ORDER, {MAIN}, kinds), [MAIN, ALT1, ALT3])

    def test_without_the_wisher_free_claims_before_rt(self):
        kinds = {MAIN: None, ALT1: RT, ALT2: None, ALT3: CLAIM}
        self.assertEqual(arc.wish_ranking(ORDER, {MAIN}, kinds), [ALT3, ALT1])

    def test_nobody_or_not_wished(self):
        self.assertEqual(arc.wish_ranking(ORDER, {MAIN}, {}), [])
        self.assertEqual(arc.wish_ranking(ORDER, set(), {MAIN: CLAIM}), [])

    def test_two_wishers(self):
        kinds = {MAIN: RT, ALT1: CLAIM, ALT2: CLAIM, ALT3: None}
        self.assertEqual(arc.wish_ranking(ORDER, {MAIN, ALT2}, kinds), [ALT2, MAIN, ALT1])

    def test_snipe_ranking_only_the_accounts_its_settings_allow(self):
        kinds = {MAIN: RT, ALT1: CLAIM, ALT2: CLAIM, ALT3: CLAIM}
        self.assertEqual(arc.snipe_ranking(ORDER, {MAIN, ALT2}, kinds), [ALT2, MAIN])
        self.assertEqual(arc.snipe_ranking(ORDER, {ALT1}, {ALT1: None}), [])

    def test_a_wish_ignores_the_minimum_kakera(self):
        # 285 ka, minimum 300: still wanted (the minimum was not the cause).
        wanted, why = arc.card_interest(name="Card", wished=True, kakera=285, min_kakera=300)
        self.assertTrue(wanted)
        self.assertFalse(arc.is_value_reason(why))
        self.assertFalse(arc.card_interest(name="Card", kakera=285, min_kakera=300)[0])

    def test_lines(self):
        line = arc.nobody_line("Card", "another player", [("the main", "is paused"), ("alt 3", "has no claim now")],
                               kakera=285, wished_by="the main")
        self.assertIn("(rolled by another player, wished by the main, 285 ka)", line)
        self.assertIn("the main is paused; alt 3 has no claim now", line)
        self.assertEqual(arc.wish_taken_line("Card", "another player", "the main", "alt 3"),
                         "Card (wished by the main, rolled by another player) - claimed by alt 3")
        # The roll line is unchanged without ``wished_by``.
        self.assertNotIn("wished", arc.nobody_line("Card", "alt 1", [], kakera=1))


class LogFeature(unittest.TestCase):
    def test_the_new_lines_belong_to_main_alt(self):
        from mudae_core.logs import classify_feature

        lines = [
            arc.wish_taken_line("Manual Card", "another player", "the main", "alt 3"),
            arc.nobody_line("Card", "another player", [("the main", "is paused")], kakera=285, wished_by="the main"),
            "Card: alt 3 clicked it, but someone else owns it now.",
            "Wish hand-off error: made-up",
            arc.smart_line("Card", "another player", "alt 1", "snipe, 300 ka"),
        ]
        for line in lines:
            self.assertEqual(classify_feature(line, "CLAIM"), "main_alt", line)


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


class FailOver(unittest.TestCase):
    """The board: one account at a time; a click that did not land lets the next try."""

    def setUp(self):
        self.threads = {key: LoopThread() for key in ORDER}

    def tearDown(self):
        for thread in self.threads.values():
            thread.stop()

    def drive(self, kind, lands, takers=(MAIN, ALT3, ALT1)):
        board = arc.AltRollBoard()
        clicks, lock = [], threading.Lock()
        active = {"now": 0, "most": 0}
        waiting = []

        async def judge(key):
            if not board.main_commit(77, key):
                return
            with lock:
                active["now"] += 1
                active["most"] = max(active["most"], active["now"])
                clicks.append(key)
                # Is another account still to try after this one?
                waiting.append(board.another_taker_waits(77, key))
            await asyncio.sleep(0.05)
            with lock:
                active["now"] -= 1
            board.main_finish(77, key, lands.get(key, False), "" if lands.get(key) else "its claim did not land")

        def start(key):
            asyncio.run_coroutine_threadsafe(judge(key), self.threads[key].loop)
            return True

        async def sleep(seconds):
            await asyncio.sleep(seconds)
            return True

        result = self.threads[ORDER[0]].run(board.offer_in_turn(
            77, offerer_key=ALT3, offerer_label="another player", card="Card", takers=list(takers),
            start=start, sleep=sleep, step=0.01, candidates=ORDER, kind=kind))
        return result, clicks, active["most"], board, waiting

    def test_the_next_account_tries_when_a_wish_click_does_not_land(self):
        (state, taker), clicks, most, board, waiting = self.drive(arc.WISH_OFFER, {ALT3: True})
        self.assertEqual((state, taker), (arc.CLAIMED, ALT3))
        self.assertEqual(clicks, [MAIN, ALT3], "one after the other, never two at once")
        self.assertEqual(most, 1)
        self.assertEqual(waiting, [True, True], "the main does not retry on its own: alt 3 is next")
        self.assertEqual(board.passes(77), [(MAIN, "its claim did not land")])
        self.assertTrue(board.blocks_claim(77, MAIN), "after its attempt the main leaves the card")

    def test_everybody_failed(self):
        (state, taker), clicks, _, board, waiting = self.drive(arc.WISH_OFFER, {})
        self.assertEqual(state, arc.FAILED)
        self.assertEqual(clicks, [MAIN, ALT3, ALT1])
        self.assertEqual(waiting, [True, True, False], "the last one may retry by itself")

    def test_snipe_fails_over_too(self):
        (state, taker), clicks, _, _, _ = self.drive(arc.SNIPE_OFFER, {ALT1: True})
        self.assertEqual((state, taker, clicks), (arc.CLAIMED, ALT1, [MAIN, ALT3, ALT1]))

    def test_a_roll_of_the_profile_keeps_its_rule(self):
        (state, taker), clicks, _, board, waiting = self.drive(arc.ROLL_OFFER, {ALT3: True})
        self.assertEqual((state, taker, clicks), (arc.FAILED, MAIN, [MAIN]), "an own roll: nobody else tries")
        self.assertEqual(waiting, [False])
        self.assertIsNone(arc.AltRollBoard().kind(5))


class ReportedScenario(unittest.TestCase):
    """The reported card with the real ranking: the wisher (main) is asked first, not alt 3."""

    def test_main_first_even_while_rolling(self):
        import mudae_bot

        def link(rolling, claim=True):
            client = SimpleNamespace(
                is_paused=False, key_limit_hit=False, claim_right_available=claim, rt_available=False,
                auto_rt_enabled=False, rt_min_kakera=0, rt_valuable_roll_enabled=False, rt_only_self_rolls=False,
                _rt_command_in_flight=None, is_claiming=False, pending_claim=None,
                is_actively_rolling=rolling, key_mode=False, user=SimpleNamespace(id=9001),
                is_ready=lambda: True, target_channel_id=5,
            )
            handle = mudae_bot._AccountLink(client, "made-up", {})
            handle.judge_alt_roll = object()
            return handle

        main = link(rolling=True)
        # A roll hand-off: the main, rolling its batch, does not count as able to take a card.
        self.assertEqual(main.handoff_claim_kind(), (None, "is rolling its own batch"))
        # A wish is claimed mid-batch, as the main's own real-time claim does.
        self.assertEqual(main.handoff_claim_kind(rolling_blocks=False), (arc.CLAIM, None))
        kinds = {MAIN: main.handoff_claim_kind(rolling_blocks=False)[0],
                 ALT3: link(rolling=False).handoff_claim_kind(rolling_blocks=False)[0]}
        self.assertEqual(arc.wish_ranking([MAIN, ALT3], {MAIN}, kinds), [MAIN, ALT3])

    def test_wish_ids_from_the_raw_mention(self):
        import mudae_bot

        message = SimpleNamespace(content="Wished by <@9001>", mentions=[SimpleNamespace(id=9001)])
        self.assertEqual(mudae_bot.profile_wish_user_ids(message, {9001: MAIN, 9002: ALT3}), {9001})
        message = SimpleNamespace(content="Deseado por <@9002>", mentions=[SimpleNamespace(id=9002)])
        self.assertEqual(mudae_bot.profile_wish_user_ids(message, [9001, 9002]), {9002})
        self.assertEqual(mudae_bot.profile_wish_user_ids(
            SimpleNamespace(content="hello <@9001>", mentions=[SimpleNamespace(id=9001)]), [9001]), set())

    def test_the_value_kept_for_the_retry(self):
        import mudae_bot

        self.assertEqual(mudae_bot.parsed_kakera_value("285"), 285)
        self.assertEqual(mudae_bot.parsed_kakera_value("1,285"), 1285)
        self.assertEqual(mudae_bot.parsed_kakera_value(None), 0)


class ManualRtFromAnotherServer(unittest.TestCase):
    """The same Discord account runs in two profiles on two servers: its $rt on one server
    must not restore the claim of the other ("Manual $rt acknowledged" was logged in both)."""

    def tearDown(self):
        import mudae_bot

        link = getattr(getattr(self, "bot", None), "_account_link", None)
        if link is not None:
            mudae_bot._profile_accounts.unregister(link)
            mudae_bot._side_roll_coordinator.unregister(link)

    def test_only_this_accounts_channels(self):
        from tests.test_kakera_snipe_ownership import _create_test_client

        bot, channel = _create_test_client()
        self.bot = bot
        cells = dict(zip(bot.events["on_message"].__code__.co_freevars, bot.events["on_message"].__closure__))
        observe = cells["observe_manual_rt_command"].cell_contents
        bot.claim_right_available = False
        bot.rt_available = True
        elsewhere = SimpleNamespace(id=5551, author=bot.user, content="$rt", channel=SimpleNamespace(id=424242))
        self.assertFalse(observe(elsewhere))
        self.assertIsNone(getattr(bot, "_rt_command_in_flight", None))
        here = SimpleNamespace(id=5552, author=bot.user, content="$rt", channel=channel)
        self.assertTrue(observe(here))
        self.assertEqual(bot._rt_command_in_flight["message_id"], 5552)


class BotWiring(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "mudae_bot.py").read_text(encoding="utf-8")

    def part(self, start, end):
        return self.source[self.source.index(start):self.source.index(end)]

    def on_message(self):
        return self.part("    async def on_message(message):", "    async def send_loot_command(channel, content):")

    def test_the_profile_decides_before_the_hand_off_and_the_old_sync(self):
        body = self.on_message()
        shared = body.index("profile_card_shared = await share_profile_card(message, character_roll_origin)")
        self.assertLess(shared, body.index("await offer_own_roll_to_main(message, character_roll_origin"))
        sync = body[body.index("if client.main_account_id and"):body.index("Main Account Sync (wished by Main)")]
        self.assertIn("not profile_card_shared", sync)
        self.assertIn("not main_runs_in_channel(main_id, message.channel.id)", sync,
                      "the alt claims for a pasted main id only when that main does not run here")

    def test_own_paths_leave_a_card_the_profile_decides(self):
        body = self.on_message()
        self.assertNotIn("already_in_progress = _claim_coordinator.is_reserved(message.id)", body)
        self.assertEqual(body.count("already_in_progress = claim_held_elsewhere(message.id)"), 7)
        held = self.part("    def claim_held_elsewhere(message_id):", "    def main_runs_in_channel(")
        self.assertIn("_alt_roll_board.blocks_claim(message_id, _account_link_key(client))", held)

    def test_driver(self):
        driver = self.part("    async def share_profile_card(message, roll_origin):",
                           "    async def share_with_other_alts(")
        self.assertIn("_alt_claim.wish_ranking(order, wishers, kinds)", driver)
        self.assertIn("_alt_claim.snipe_ranking(order, eligible, kinds)", driver)
        self.assertIn("rolling_blocks=False", driver)
        self.assertIn("kind=kind)", driver, "wish/snipe offers fail over")
        self.assertIn("if len(eligible) < 2:", driver)
        self.assertEqual(driver.count("_alt_claim.nobody_line("), 2)
        self.assertIn("kakera_snipe_threshold", driver)
        self.assertNotIn("current_min_kakera_for_roll_claim", driver, "a wish ignores the minimum value")
        self.assertNotIn("claim_character(", driver, "only the judge clicks (one decision point)")

    def test_judge_fails_over_and_claims_mid_batch(self):
        judge = self.part("    async def judge_alt_roll_for_main(", "client._account_link.judge_alt_roll = ")
        self.assertIn("rolling=bool(board.kind(message_id) in (None, _alt_claim.ROLL_OFFER)", judge)
        self.assertIn("landed, why_not = await wish_claim_landed(message)", judge)
        landed = self.part("    async def wish_claim_landed(message):", "    async def judge_alt_roll_for_main(")
        self.assertIn("client._claim_outcomes.pop(message.id, None)", landed)
        claim = self.part("    async def claim_character(", "    def remember_claim_outcome(")
        self.assertEqual(claim.count("remember_claim_outcome(msg.id, claim_outcome)"), 2)
        retry = self.part("    def retry_pending_claim_from_cached_state(", "    async def retry_pending_claim_after_release(")
        self.assertIn("_alt_roll_board.another_taker_waits(message_id, _account_link_key(client))", retry)

    def test_edited_wish_goes_through_the_profile(self):
        edited = self.part("    async def process_edited_wish(message):", "    async def on_message_edit(")
        self.assertIn("if await share_profile_card(message, (owner_id, owner_name)):", edited)

    def test_rt_success_frees_the_claim_and_only_this_servers_rt_counts(self):
        ack = self.part("    def apply_rt_acknowledgement(source=None):", "    async def send_rt_command(")
        self.assertIn("client.claim_right_available = True", ack)
        send = self.part("    async def send_rt_command(", "    async def guarded_click(")
        self.assertIn("apply_rt_acknowledgement(source=source)", send)
        manual = self.part("    def observe_manual_rt_command(message):", "    def defer_claim_until_manual_rt_ack(")
        self.assertIn("not is_bot_command_channel(rt_channel_id)", manual,
                      "the same account in another profile on another server: its $rt restores nothing here")

    def test_pending_claim_keeps_the_value(self):
        claim = self.part("    async def claim_character(", "    def remember_claim_outcome(")
        self.assertNotIn("kakera_value or 0", claim)
        self.assertEqual(claim.count("kakera_value or parsed_kakera_value(val)"), 2)


if __name__ == "__main__":
    unittest.main()
