import asyncio
import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace as NS

from mudae_core.account_state import AccountStateStore
from mudae_core.auto_give import (
    AUTO_GIVE_DEFAULTS, AutoGiveSettings, MainAccountGiver, kakera_to_give, parse_give_question,
    parse_give_success, receiver_problem, spheres_to_give, validate_auto_give_settings,
)
from mudae_core.config import validate_preset
from mudae_core.totals import KAKERA, SPHERES, AccountTotals
from tests.test_harem_list import FakeClock

ALT_ID = "300000000000000003"
MAIN_ID = "100000000000000001"
OTHER_ID = "400000000000000004"
WHEN = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
CHANNEL = NS(id=555)
KAKERA_EMOJI = "<:kakera:469835869059153940>"
SPHERE_EMOJI = "<:spU:1>"


def question(amount, emoji=KAKERA_EMOJI, name="AltUser"):
    return "{}, do you really want to give {} {} ? (y/n/yes/no)".format(name, amount, emoji)


def success(amount, emoji=KAKERA_EMOJI, sender=ALT_ID, receiver=MAIN_ID):
    return "<@{}> just gifted {} {} to <@{}>".format(sender, amount, emoji, receiver)


class FakeMudae:
    """Plays the game bot: each message the giver sends gets the scripted replies.

    A script entry is a list of reply texts or markers: ``REFUSE`` (refusal
    reaction on the message just sent), ``ACK`` (ack on it), ``ACK_COMMAND``
    (ack on the command message). A missing entry means no reply at all.
    """

    def __init__(self, ref, script):
        self.ref = ref
        self.script = list(script)
        self.sent = []
        self.next_id = 1000
        self.command_id = None

    def _emit(self, text, reference=None):
        self.next_id += 1
        message = NS(id=self.next_id, channel=CHANNEL, embeds=[], components=[], content=text,
                     reference=NS(message_id=reference) if reference else None)
        asyncio.get_running_loop().call_soon(self.ref[0].on_message, message, text)

    async def send(self, channel, text):
        self.sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        if self.command_id is None:
            self.command_id = my_id
        replies = self.script.pop(0) if self.script else None
        loop = asyncio.get_running_loop()
        for reply in replies or ():
            if reply == "REFUSE":
                loop.call_soon(self.ref[0].on_refused, my_id)
            elif reply == "ACK":
                loop.call_soon(self.ref[0].on_ack, my_id)
            elif reply == "ACK_COMMAND":
                loop.call_soon(self.ref[0].on_ack, self.command_id)
            else:
                self._emit(reply)
        return NS(id=my_id)


class PureTests(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(kakera_to_give(45132, 45000), 45132)
        self.assertEqual(kakera_to_give(45132, 45000, "amount"), 45000)
        self.assertIsNone(kakera_to_give(44999, 45000))
        self.assertIsNone(kakera_to_give(None, 45000))
        self.assertEqual(spheres_to_give(1250), 1250)
        self.assertEqual(spheres_to_give(1250, keep=250), 1000)
        self.assertIsNone(spheres_to_give(0))
        self.assertIsNone(spheres_to_give(250, keep=250))
        self.assertIsNone(spheres_to_give(None))

    def test_receiver(self):
        self.assertIn("no Main Account ID", receiver_problem(ALT_ID, ""))
        self.assertIn("itself", receiver_problem(MAIN_ID, MAIN_ID))
        self.assertIsNone(receiver_problem(ALT_ID, MAIN_ID))

    def test_parsers(self):
        asked = parse_give_question(question(45132))
        self.assertEqual((asked.amount, asked.kind, asked.mentions), (45132, KAKERA, ()))
        asked = parse_give_question(question("1,250", SPHERE_EMOJI))
        self.assertEqual((asked.amount, asked.kind), (1250, SPHERES))
        self.assertIsNone(parse_give_question("AltUser, do you really want to give 5 kakera?"))
        gift = parse_give_success(success(45132))
        self.assertEqual((gift.amount, gift.sender_id, gift.receiver_id, gift.kind), (45132, ALT_ID, MAIN_ID, KAKERA))
        self.assertEqual(parse_give_success(success(1250, SPHERE_EMOJI)).kind, SPHERES)

    def test_settings(self):
        settings = AutoGiveSettings.from_preset({})
        self.assertEqual((settings.give_kakera, settings.kakera_threshold, settings.kakera_mode,
                          settings.kakera_daily_cap, settings.give_spheres, settings.sphere_interval_min,
                          settings.spheres_keep), (False, 45000, "everything", 3, False, 30, 0))
        self.assertEqual(AutoGiveSettings.from_preset({"give_kakera_threshold": "50,000"}).kakera_threshold, 50000)
        self.assertEqual(AutoGiveSettings.from_preset({"give_kakera_amount_mode": "odd"}).kakera_mode, "everything")
        self.assertEqual(validate_auto_give_settings({}), [])
        self.assertEqual(validate_auto_give_settings(dict(AUTO_GIVE_DEFAULTS)), [])
        self.assertEqual(len(validate_auto_give_settings({
            "give_kakera_threshold": 0, "give_kakera_daily_cap": 0, "sphere_give_interval_min": 0,
            "spheres_keep": -1, "give_kakera_amount_mode": "half", "auto_give_kakera": "yes"})), 6)
        self.assertTrue(any("kakera" in error.casefold()
                            for error in validate_preset({"give_kakera_daily_cap": 0}, require_runtime=False)))


class FlowBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = AccountStateStore(os.path.join(self.tmp.name, "state.json"))
        self.logs = []
        self.now = [WHEN]
        self.clock = FakeClock()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, kind, script):
        ref = [None]
        fake = FakeMudae(ref, script)

        async def wait(seconds):
            self.clock.seconds += seconds
            return True

        giver = MainAccountGiver(kind, key=ALT_ID, store=self.store, send=fake.send, wait=wait,
                                 log=lambda message, level: self.logs.append((level, message)),
                                 clock=lambda: self.now[0], monotonic=self.clock,
                                 question_timeout=0.3, result_timeout=0.3, answer_delay=(0, 0))
        ref[0] = giver
        return giver, fake

    def totals(self, kakera=None, spheres=None):
        totals = AccountTotals("AltUser", clock=lambda: self.now[0])
        totals.set_total(KAKERA, kakera, "$tu")
        totals.set_total(SPHERES, spheres, "$tu")
        return totals

    def give(self, giver, totals, settings, **overrides):
        options = dict(own_id=ALT_ID, own_names=("AltUser",), main_id=MAIN_ID, totals=totals)
        options.update(overrides)
        return self.clock.run(giver.maybe_give(CHANNEL, settings, **options))


KAKERA_ON = AutoGiveSettings(give_kakera=True)
SPHERES_ON = AutoGiveSettings(give_spheres=True)


class KakeraFlowTests(FlowBase):
    def test_gives_everything_and_answers_y(self):
        giver, fake = self.make(KAKERA, [[question(45132)], [success(45132)]])
        totals = self.totals(kakera=45132)
        outcome = self.give(giver, totals, KAKERA_ON)
        self.assertEqual(outcome.status, "given", outcome.reason)
        self.assertEqual(fake.sent, ["$givek <@{}> 45132".format(MAIN_ID), "Y"])
        self.assertEqual(totals.kakera, 0)
        self.assertEqual(giver.gives_today(), 1)
        self.assertTrue(any(level == "SUCCESS" and "gave 45,132 kakera" in message for level, message in self.logs))

    def test_only_the_amount(self):
        giver, fake = self.make(KAKERA, [[question(45000)], [success(45000)]])
        totals = self.totals(kakera=45132)
        outcome = self.give(giver, totals, AutoGiveSettings(give_kakera=True, kakera_mode="amount"))
        self.assertEqual(outcome.status, "given", outcome.reason)
        self.assertEqual(fake.sent[0], "$givek <@{}> 45000".format(MAIN_ID))
        self.assertEqual(totals.kakera, 132)

    def test_ack_on_the_command_or_on_y_after_answering(self):
        for marker in ("ACK", "ACK_COMMAND"):
            giver, fake = self.make(KAKERA, [[question(45132)], [marker]])
            self.assertEqual(self.give(giver, self.totals(kakera=45132), KAKERA_ON).status, "given", marker)

    def test_early_ack_before_the_question_proves_nothing(self):
        giver, fake = self.make(KAKERA, [["ACK"], None])
        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
        self.assertEqual(outcome.status, "stopped")
        self.assertEqual(fake.sent, ["$givek <@{}> 45132".format(MAIN_ID)])

    def test_wrong_amount_answers_n(self):
        giver, fake = self.make(KAKERA, [[question(99999)], None])
        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
        self.assertEqual(outcome.status, "stopped")
        self.assertIn("answered n", outcome.reason)
        self.assertEqual(fake.sent[-1], "n")
        self.assertNotIn("Y", fake.sent)

    def test_question_about_spheres_or_another_user_answers_n(self):
        for text in (question(45132, SPHERE_EMOJI),
                     "AltUser, do you really want to give 45132 {} to <@{}> ? (y/n/yes/no)".format(KAKERA_EMOJI, OTHER_ID),
                     "AltUser, do you really want to give 45132 ? (y/n/yes/no)"):
            giver, fake = self.make(KAKERA, [[text], None])
            outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
            self.assertEqual(outcome.status, "stopped", text)
            self.assertEqual(fake.sent[-1], "n", text)

    def test_refusal_text_and_reaction(self):
        giver, fake = self.make(KAKERA, [["AltUser, you don't have enough kakera."]])
        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
        self.assertEqual((outcome.status, outcome.reason), ("stopped", "the game bot refused the give"))
        self.assertEqual(fake.sent, ["$givek <@{}> 45132".format(MAIN_ID)])
        giver, fake = self.make(KAKERA, [["REFUSE"]])
        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
        self.assertIn("refused the command", outcome.reason)

    def test_other_replies_to_this_account_are_skipped(self):
        tu = "**AltUser**, you __can__ claim right now! The next claim reset is in **2h 10** min."
        giver, fake = self.make(KAKERA, [[tu, question(45132)], [success(45132)]])
        self.assertEqual(self.give(giver, self.totals(kakera=45132), KAKERA_ON).status, "given")

    def test_no_result_after_y_counts_and_forgets_the_stock(self):
        giver, fake = self.make(KAKERA, [[question(45132)], None])
        totals = self.totals(kakera=45132)
        outcome = self.give(giver, totals, KAKERA_ON)
        self.assertEqual(outcome.status, "stopped")
        self.assertIsNone(totals.kakera)
        self.assertEqual(giver.gives_today(), 1)

    def test_backoff_after_a_failure(self):
        giver, fake = self.make(KAKERA, [None])
        self.assertEqual(self.give(giver, self.totals(kakera=45132), KAKERA_ON).status, "stopped")
        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON)
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("backing off", outcome.reason)
        self.assertEqual(len(fake.sent), 1)

    def test_daily_cap(self):
        giver, fake = self.make(KAKERA, [[question(45132)], [success(45132)]])
        settings = AutoGiveSettings(give_kakera=True, kakera_daily_cap=1)
        self.assertEqual(self.give(giver, self.totals(kakera=45132), settings).status, "given")
        outcome = self.give(giver, self.totals(kakera=50000), settings)
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("daily limit", outcome.reason)
        self.now[0] = WHEN + datetime.timedelta(days=1)
        self.assertIsNone(giver.blocker(settings, own_id=ALT_ID, main_id=MAIN_ID, value=50000))

    def test_nothing_is_sent_when_blocked(self):
        cases = (
            (AutoGiveSettings(), dict(), "off"),
            (KAKERA_ON, dict(main_id=""), "no Main Account ID"),
            (KAKERA_ON, dict(main_id=ALT_ID), "Main Account itself"),
            (KAKERA_ON, dict(busy=lambda: "rolling or claiming"), "busy: rolling or claiming"),
            (KAKERA_ON, dict(totals=self.totals(kakera=None)), "unknown"),
            (KAKERA_ON, dict(totals=self.totals(kakera=44999)), "below"),
        )
        for settings, overrides, expected in cases:
            giver, fake = self.make(KAKERA, [])
            totals = overrides.pop("totals", self.totals(kakera=45132))
            outcome = self.give(giver, totals, settings, **overrides)
            self.assertEqual(outcome.status, "skipped", expected)
            self.assertIn(expected, outcome.reason)
            self.assertEqual(fake.sent, [], expected)

    def test_became_busy_before_y_answers_n(self):
        giver, fake = self.make(KAKERA, [[question(45132)], None])
        calls = []

        def busy():
            calls.append(1)
            return None if len(calls) == 1 else "you are using $tu by hand"

        outcome = self.give(giver, self.totals(kakera=45132), KAKERA_ON, busy=busy)
        self.assertIn("became busy", outcome.reason)
        self.assertEqual(fake.sent[-1], "n")


class SphereFlowTests(FlowBase):
    def test_gives_all_spheres_with_no_minimum(self):
        giver, fake = self.make(SPHERES, [[question(37, SPHERE_EMOJI)], [success(37, SPHERE_EMOJI)]])
        totals = self.totals(spheres=37)
        outcome = self.give(giver, totals, SPHERES_ON)
        self.assertEqual(outcome.status, "given", outcome.reason)
        self.assertEqual(fake.sent, ["$givesp <@{}> 37".format(MAIN_ID), "Y"])
        self.assertEqual(totals.spheres, 0)

    def test_keep_and_interval(self):
        settings = AutoGiveSettings(give_spheres=True, spheres_keep=200, sphere_interval_min=30)
        giver, fake = self.make(SPHERES, [[question(1050, SPHERE_EMOJI)], ["ACK"]])
        totals = self.totals(spheres=1250)
        self.assertEqual(self.give(giver, totals, settings).status, "given")
        self.assertEqual(fake.sent[0], "$givesp <@{}> 1050".format(MAIN_ID))
        self.assertEqual(totals.spheres, 200)
        outcome = self.give(giver, self.totals(spheres=900), settings)
        self.assertIn("less than 30 min", outcome.reason)
        self.now[0] = WHEN + datetime.timedelta(minutes=31)
        self.assertIsNone(giver.blocker(settings, own_id=ALT_ID, main_id=MAIN_ID, value=900))
        self.assertIn("no spheres above", giver.blocker(settings, own_id=ALT_ID, main_id=MAIN_ID, value=200))

    def test_games_first_and_perk10_keeps_spheres(self):
        giver, fake = self.make(SPHERES, [])
        outcome = self.give(giver, self.totals(spheres=900), SPHERES_ON, games=lambda: "sphere games are still available ($oh 1)")
        self.assertIn("sphere games first", outcome.reason)
        outcome = self.give(giver, self.totals(spheres=900), AutoGiveSettings(give_spheres=True, perk10_on=True))
        self.assertIn("perk-10 upgrade is on", outcome.reason)
        self.assertEqual(fake.sent, [])
        self.assertTrue(any("perk-10 upgrade is on" in message for _, message in self.logs))

    def test_question_about_kakera_answers_n(self):
        giver, fake = self.make(SPHERES, [[question(900)], None])
        outcome = self.give(giver, self.totals(spheres=900), SPHERES_ON)
        self.assertEqual(outcome.status, "stopped")
        self.assertEqual(fake.sent[-1], "n")

    def test_kakera_line_does_not_prove_a_sphere_give(self):
        giver, fake = self.make(SPHERES, [[question(900, SPHERE_EMOJI)], [success(900)]])
        outcome = self.give(giver, self.totals(spheres=900), SPHERES_ON)
        self.assertEqual(outcome.status, "stopped")


if __name__ == "__main__":
    unittest.main()
