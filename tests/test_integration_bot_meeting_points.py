"""Joined features on the real bot wiring (fakes and made-up data only)."""
import unittest
import unittest.mock
from types import SimpleNamespace

import mudae_bot
from mudae_core import best_roll_claim as brc
from mudae_core import claiming
from tests.test_kakera_snipe_ownership import _create_test_client


def _cell(function, name):
    return dict(zip(function.__code__.co_freevars, function.__closure__))[name].cell_contents


def _find_nested(bot, name):
    """A nested function of run_bot, found through the closures of the functions run_bot exposes."""
    seen, todo = set(), [getattr(bot, attr) for attr in dir(bot) if attr.startswith("_runtime_")]
    while todo:
        function = todo.pop()
        if not callable(function) or id(function) in seen or not getattr(function, "__closure__", None):
            continue
        seen.add(id(function))
        for cell_name, cell in zip(function.__code__.co_freevars, function.__closure__):
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if cell_name == name:
                return value
            if callable(value) and getattr(value, "__closure__", None):
                todo.append(value)
    raise LookupError(name)


class OneHelperTests(unittest.TestCase):
    def test_bot_uses_the_claiming_helpers(self):
        # The alt-claims board once had its own roll_age_seconds(message) that shadowed the panic-window one.
        self.assertIs(mudae_bot.roll_age_seconds, claiming.roll_age_seconds)
        self.assertIs(mudae_bot.window_closed_line, claiming.window_closed_line)
        self.assertEqual(mudae_bot._alt_claim.CLAIM_WINDOW_SECONDS, claiming.CLAIM_WINDOW_SECONDS)


class OneRtRuleTests(unittest.TestCase):
    def account(self, **values):
        base = dict(auto_rt_enabled=False, rt_min_kakera=0, rt_valuable_roll_enabled=False,
                    rt_valuable_roll_min_kakera=300)
        base.update(values)
        return SimpleNamespace(**base)

    def test_valuable_roll_rule_makes_rt_automatic_for_alt_capacity(self):
        client = self.account(rt_valuable_roll_enabled=True)
        self.assertEqual(mudae_bot.client_restore_rule(client), (True, 300))
        kind = mudae_bot._coop.alt_capacity(
            ready=True, same_channel=True, can_be_asked=True, claim_available=False, rt_available=True,
            auto_rt_enabled=mudae_bot.client_rt_automatic(client))
        self.assertEqual(kind, mudae_bot._coop.CAPACITY_RT)

    def test_older_pair_unchanged(self):
        self.assertEqual(mudae_bot.client_restore_rule(self.account(auto_rt_enabled=True, rt_min_kakera=150)),
                         (True, 150))
        self.assertFalse(mudae_bot.client_rt_automatic(self.account()))


class BestRollAndAltClaimsTests(unittest.TestCase):
    def test_best_roll_round_skips_a_roll_offered_to_another_account(self):
        bot, channel = _create_test_client()
        bot._account_link = SimpleNamespace(key="test-best-roll-main")
        drive = _cell(bot._runtime_note_best_roll, "drive_best_roll_round")
        excluded = _cell(drive, "best_roll_excluded")
        message_id = 99881
        candidate = brc.Candidate(message_id, "Rem", 170, channel.id, 0.0)
        self.assertIsNone(excluded(candidate))
        mudae_bot._alt_roll_board.open(message_id, taker_key="test-best-roll-alt",
                                       offerer_key="test-best-roll-main", card="Rem")
        self.assertEqual(excluded(candidate), "it is offered to another account of this profile")



class GiveReceiverHoldTests(unittest.IsolatedAsyncioTestCase):
    """contrib-auto-give-all x contrib-main-alt-coop: an alt's harem give and the main's own rolls."""

    def test_coop_rules(self):
        coop = mudae_bot._coop
        self.assertTrue(coop.receiver_holds_rolls(False, receiving=True, confirming=False))
        self.assertFalse(coop.receiver_holds_rolls(True, receiving=True, confirming=False))
        self.assertTrue(coop.receiver_holds_rolls(True, receiving=True, confirming=True))
        self.assertTrue(coop.receiver_busy_rolling(False, claiming=False, rolling=True))
        self.assertFalse(coop.receiver_busy_rolling(True, claiming=False, rolling=True))
        self.assertTrue(coop.receiver_busy_rolling(True, claiming=True, rolling=False))

    def flow_reason(self, bot):
        start = bot._runtime_start_roll_commands
        return _cell(start, "give_flow_busy_reason")

    @staticmethod
    def harem_give_of(function):
        # The harem_give module the bot's own code uses (another test may re-import the modules).
        return SimpleNamespace(**function.__globals__["main_receiving"].__globals__)

    async def test_main_rolls_hold_for_the_whole_give_outside_key_mode_and_for_y_in_key_mode(self):
        bot, _channel = _create_test_client()
        flow = self.flow_reason(bot)
        harem_give = self.harem_give_of(flow)
        user_id = bot.user.id
        self.assertTrue(harem_give._claim_main(user_id))
        try:
            bot.key_mode = False
            self.assertIsNotNone(flow(for_rolls=True))
            bot.key_mode = True
            self.assertIsNone(flow(for_rolls=True), "key mode: receiving alone does not hold the batch")
            self.assertIsNotNone(flow(), "other flows still wait for the whole give")
            harem_give._set_confirming(user_id, True)
            self.assertIsNotNone(flow(for_rolls=True), "key mode: answering Y holds the batch")
        finally:
            harem_give._set_confirming(user_id, False)
            harem_give._release_main(user_id)
        self.assertIsNone(flow(for_rolls=True))

    async def test_key_mode_batch_holds_while_the_main_answers_y(self):
        from unittest import mock
        bot, _channel = _create_test_client()
        hold = _cell(bot._runtime_start_roll_commands, "hold_while_answering_give")
        harem_give = self.harem_give_of(hold)
        bot_globals = hold.__globals__
        sleeps = mock.AsyncMock(return_value=True)
        bot.key_mode = True
        harem_give._set_confirming(bot.user.id, True)
        try:
            with mock.patch.dict(bot_globals, {"pause_interruptible_sleep": sleeps}), \
                    mock.patch.object(bot_globals["_coop"], "CONFIRM_HOLD_MAX_SECONDS", 1.0):
                self.assertTrue(await hold())
            self.assertEqual(sleeps.await_count, 5)  # capped: 1 s in 0.2 s steps
        finally:
            harem_give._set_confirming(bot.user.id, False)
        bot.key_mode = False
        sleeps.reset_mock()
        with mock.patch.dict(bot_globals, {"pause_interruptible_sleep": sleeps}):
            self.assertTrue(await hold())
        sleeps.assert_not_awaited()



class GiveReceiverIdTests(unittest.TestCase):
    """Auto give names the main by Main Account ID; main/alt claims by the first token: one answer."""

    def setUp(self):
        self.bot, _channel = _create_test_client()
        self.receiver = _find_nested(self.bot, "give_receiver_id")

    def test_single_account_uses_main_account_id(self):
        self.bot.main_account_id = "4242"
        self.assertEqual(self.receiver(), "4242")

    def test_alt_gives_to_the_running_first_token(self):
        main_link = SimpleNamespace(user_id=5151)
        self.bot._account_link = SimpleNamespace(account_index=2)
        self.bot.main_account_id = "4242"
        with unittest.mock.patch.object(mudae_bot._profile_accounts, "main_of", return_value=main_link):
            self.assertEqual(self.receiver(), "5151")
        self.assertTrue(self.bot._main_id_mismatch_logged)
        with unittest.mock.patch.object(mudae_bot._profile_accounts, "main_of", return_value=None):
            self.assertEqual(self.receiver(), "4242", "the main does not run here: Main Account ID")


if __name__ == "__main__":
    unittest.main()
