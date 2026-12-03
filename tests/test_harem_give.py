import asyncio
import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS

from mudae_core.account_state import AccountStateStore
from mudae_core.config import validate_preset
from mudae_core.harem_give import (
    HAREM_GIVE_DEFAULTS, HaremGiveSettings, HaremGiver, MainPartner, PageSelection, check_gift_question,
    main_receiving, parse_gift_done, parse_gift_question, parse_page_selection, parse_who_question,
    renumber_after_give, resolve_pages, round_message, split_rounds, validate_harem_give_settings,
)
from tests.test_harem_list import MMRK_DESCRIPTION, FakeClock, list_message, mmi_message

ALT_ID = "300000000000000003"
MAIN_ID = "100000000000000001"
OTHER_ID = "400000000000000004"
WHEN = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
CHANNEL = NS(id=555)
FREE = "(Enhanced multitrade: this gift is free)"


def who(giver=ALT_ID, receiver=MAIN_ID):
    return "<@{}>, Who do you want to give to <@{}> ?".format(giver, receiver)


def confirm(pages, giver="AltUser", extra=FREE, receiver=MAIN_ID):
    text = "<@{}>, **{}** wants to give you Harem page(s) n°{}. Do you confirm? (y/n/yes/no)".format(
        receiver, giver, ", ".join(map(str, pages)))
    return text + ("\n" + extra if extra else "")


def done(pages, receiver=MAIN_ID):
    return "Harem page(s) n°{} given to <@{}>".format(", ".join(map(str, pages)), receiver)


class FakeMudae:
    """Plays the game bot for both accounts; ``pages`` is the alt's current harem size in pages."""

    def __init__(self, ref, pages=10, *, script=None, owner="AltUser"):
        self.ref = ref
        self.pages = pages
        self.owner = owner
        self.script = script or {}
        self.alt_sent = []
        self.main_sent = []
        self.next_id = 1000
        self.pending = None

    def _emit(self, text=None, message=None):
        self.next_id += 1
        if message is None:
            message = NS(id=self.next_id, channel=CHANNEL, embeds=[], components=[], content=text, reference=None)
        else:
            message.id = self.next_id
        asyncio.get_running_loop().call_soon(self.ref[0].on_message, message, text or "")

    def _reply(self, key, default, sent_id):
        value = self.script.get(key, "DEFAULT")
        if isinstance(value, list):
            value = value.pop(0) if value else "DEFAULT"
        if value == "DEFAULT":
            value = default
        if value is None:
            return
        if value == "REFUSE":
            asyncio.get_running_loop().call_soon(self.ref[0].on_refused, sent_id)
            return
        self._emit(value)

    async def send(self, channel, text):
        self.alt_sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        if text == "$mm":
            self._emit(message=list_message(0, owner=self.owner, pages=self.pages))
        elif text == "$mmi":
            self._emit(message=mmi_message(0, owner=self.owner, total=self.pages * 15))
        elif text == "$mmrk":
            self._emit(message=list_message(0, owner=self.owner, description=MMRK_DESCRIPTION, pages=self.pages))
        elif text.startswith("$give"):
            self._reply("give", who(), my_id)
        elif text.startswith("Page "):
            self.pending = [int(value) for value in text.split()[1:]]
            self._reply("page", confirm(self.pending), my_id)
        elif text == "$exit":
            self._reply("exit", "The procedure has been stopped.", my_id)
        return NS(id=my_id)

    async def answer(self, channel_id, text):
        """The MAIN account's message in the same channel."""
        self.main_sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        if text == "Y":
            self.pages -= len(self.pending)
            self._reply("y", done(self.pending), my_id)
        return NS(id=my_id)


class PureTests(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(parse_who_question(who()), (ALT_ID, MAIN_ID))
        question = parse_gift_question(confirm([1]))
        self.assertEqual((question.receiver_id, question.giver_name, question.pages, question.free, question.extra),
                         (MAIN_ID, "AltUser", (1,), True, ""))
        self.assertEqual(parse_gift_question(confirm([1, 2, 3], extra="")).pages, (1, 2, 3))
        self.assertEqual(parse_gift_done(done([1, 2])), ((1, 2), MAIN_ID))
        self.assertIsNone(check_gift_question(question, main_id=MAIN_ID, giver_names=["altuser"], pages=[1]))
        costly = parse_gift_question(confirm([1], extra="This trade costs 500 kakera."))
        self.assertIn("free shape", check_gift_question(costly, main_id=MAIN_ID, giver_names=["AltUser"], pages=[1]))
        self.assertIn("giver", check_gift_question(question, main_id=MAIN_ID, giver_names=["Other"], pages=[1]))
        self.assertIn("instead of", check_gift_question(question, main_id=MAIN_ID, giver_names=["AltUser"], pages=[2]))
        self.assertIn("another account", check_gift_question(question, main_id=OTHER_ID, giver_names=["AltUser"], pages=[1]))

    def test_pages(self):
        self.assertEqual(parse_page_selection("").kind, "default")
        self.assertEqual(parse_page_selection("3"), PageSelection("first", count=3))
        self.assertEqual(parse_page_selection("2,4-6").pages, (2, 4, 5, 6))
        for bad in ("0", "3-1", "x", "1-a"):
            with self.assertRaises(ValueError):
                parse_page_selection(bad)
        self.assertEqual(resolve_pages(PageSelection("default"), 4), [1, 2, 3, 4])
        self.assertEqual(resolve_pages(PageSelection("default"), 10, keep_first=2), list(range(3, 11)))
        self.assertEqual(resolve_pages(parse_page_selection("2 4 50"), 10), [2, 4])
        self.assertEqual(resolve_pages(parse_page_selection("3"), 2), [1, 2])
        rounds = split_rounds(list(range(1, 1001)))
        self.assertGreater(len(rounds), 1)
        self.assertTrue(all(len(round_message(item)) <= 1900 for item in rounds))
        self.assertEqual(renumber_after_give([4, 6, 9], [1, 2, 3]), [1, 3, 6])

    def test_settings(self):
        settings = HaremGiveSettings.from_preset({})
        self.assertEqual((settings.enabled, settings.trigger, settings.pages, settings.check_hours,
                          settings.daily_cap, settings.keep_first, settings.check_command),
                         (False, "pages", 2, 6, 1, 0, "mm"))
        self.assertEqual(HaremGiveSettings.from_preset({"harem_give_trigger": "characters"}).check_command, "mmi")
        self.assertEqual(HaremGiveSettings.from_preset({"harem_give_trigger": "value"}).check_command, "mmrk")
        self.assertEqual(validate_harem_give_settings({}), [])
        self.assertEqual(validate_harem_give_settings(dict(HAREM_GIVE_DEFAULTS)), [])
        self.assertTrue(validate_harem_give_settings({"harem_check_hours": 0}))
        self.assertTrue(validate_harem_give_settings({"harem_give_pages_text": "a-b"}))
        self.assertTrue(validate_harem_give_settings({"harem_give_trigger": "kakera"}))
        self.assertTrue(validate_preset({"harem_give_daily_cap": 0}, require_runtime=False))


class Partner(MainPartner):
    """The running main account, answering through the fake game bot."""

    def __init__(self, fake, busy=None, user_id=MAIN_ID):
        super().__init__(user_id=user_id, name="MainUser", loop=None, answer=fake.answer,
                         busy_reason=lambda: self.busy)
        self.busy = busy


class FlowBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = []
        self.now = [WHEN]
        self.clock = FakeClock()
        self.counter = 0

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, pages=10, **kwargs):
        ref = [None]
        fake = FakeMudae(ref, pages, **kwargs)
        self.counter += 1
        store = AccountStateStore(os.path.join(self.tmp.name, "state{}.json".format(self.counter)))

        async def wait(seconds):
            self.clock.seconds += seconds
            return True

        async def click(button):
            return True

        giver = HaremGiver(key=ALT_ID, store=store, send=fake.send, click=click, wait=wait,
                           log=lambda message, level: self.logs.append((level, message)),
                           clock=lambda: self.now[0], monotonic=self.clock, step_timeout=0.3,
                           answer_delay=(0, 0), between_rounds=((0, 0), (0, 0)))
        giver.reader.reply_timeout = 0.3
        ref[0] = giver
        return giver, fake

    def give(self, giver, fake, settings=None, partner="DEFAULT", **overrides):
        options = dict(own_id=ALT_ID, own_names=("AltUser",), main_id=MAIN_ID,
                       partner=Partner(fake) if partner == "DEFAULT" else partner)
        options.update(overrides)
        settings = settings or HaremGiveSettings(enabled=True)
        return self.clock.run(giver.maybe_give(CHANNEL, settings, **options))


class HaremFlowTests(FlowBase):
    def test_gives_every_page_and_the_main_answers_y(self):
        giver, fake = self.make(pages=3)
        outcome = self.give(giver, fake)
        self.assertEqual(outcome.status, "given", outcome.reason)
        self.assertEqual(fake.alt_sent, ["$mm", "$give <@{}>".format(MAIN_ID), "Page 1 2 3"])
        self.assertEqual(fake.main_sent, ["Y"])  # the main answers, never the alt
        self.assertNotIn("Y", fake.alt_sent)
        self.assertEqual(giver.gives_today(), 1)
        self.assertFalse(main_receiving(MAIN_ID))
        self.assertTrue(any(level == "SUCCESS" and "gave 3 harem page(s)" in message for level, message in self.logs))

    def test_below_the_minimum_only_checks(self):
        giver, fake = self.make(pages=1)
        outcome = self.give(giver, fake)
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("1 pages is below 2", outcome.reason)
        self.assertEqual(fake.alt_sent, ["$mm"])
        self.assertEqual(fake.main_sent, [])
        outcome = self.give(giver, fake)
        self.assertIn("next harem check", outcome.reason)
        self.assertEqual(fake.alt_sent, ["$mm"])
        giver.check_soon()  # after a claim
        self.give(giver, fake)
        self.assertEqual(fake.alt_sent, ["$mm", "$mm"])
        self.now[0] = WHEN + datetime.timedelta(hours=6, minutes=1)
        self.assertIsNone(giver.blocker(HaremGiveSettings(enabled=True), own_id=ALT_ID, main_id=MAIN_ID,
                                        partner=Partner(fake)))

    def test_pages_to_give_and_keep_first(self):
        giver, fake = self.make(pages=6)
        settings = HaremGiveSettings(enabled=True, selection=parse_page_selection("2-5"), keep_first=2)
        outcome = self.give(giver, fake, settings)
        self.assertEqual(outcome.status, "given", outcome.reason)
        self.assertEqual(fake.alt_sent[-1], "Page 3 4 5")

    def test_characters_and_value_triggers(self):
        giver, fake = self.make(pages=4)
        settings = HaremGiveSettings(enabled=True, trigger="characters", characters=50)
        self.assertEqual(self.give(giver, fake, settings).status, "given")
        self.assertEqual(fake.alt_sent[:3], ["$mmi", "$mm", "$give <@{}>".format(MAIN_ID)])
        giver, fake = self.make(pages=4)
        settings = HaremGiveSettings(enabled=True, trigger="value", value=3_000_000)
        outcome = self.give(giver, fake, settings)
        self.assertIn("harem value 2,610,402 is below 3,000,000", outcome.reason)
        self.assertEqual(fake.alt_sent, ["$mmrk"])

    def test_long_list_in_rounds_reads_mm_again(self):
        giver, fake = self.make(pages=600)
        outcome = self.give(giver, fake)
        self.assertEqual(outcome.status, "given", outcome.reason)
        rounds = [text for text in fake.alt_sent if text.startswith("Page ")]
        self.assertGreater(len(rounds), 1)
        self.assertTrue(all(len(text) <= 1900 for text in rounds))
        self.assertTrue(rounds[1].startswith("Page 1 2 3"))  # renumbered after the first round
        self.assertEqual(fake.alt_sent.count("$mm"), len(rounds))
        self.assertEqual(fake.pages, 0)
        self.assertEqual(giver.gives_today(), 1)

    def test_wrong_question_main_answers_n(self):
        for script in ({"page": confirm([1, 2], extra="This trade costs 500 kakera.")},
                       {"page": confirm([1, 2], giver="SomeoneElse")},
                       {"page": confirm([1, 2, 3])}):
            giver, fake = self.make(pages=2, script=script)
            outcome = self.give(giver, fake)
            self.assertEqual(outcome.status, "stopped", script)
            self.assertEqual(fake.main_sent, ["n"], script)
            self.assertNotIn("$exit", fake.alt_sent)
            self.assertFalse(main_receiving(MAIN_ID))

    def test_refusal_and_stop_cancel_with_exit(self):
        giver, fake = self.make(pages=2, script={"give": "REFUSE"})
        outcome = self.give(giver, fake)
        self.assertIn("refused", outcome.reason)
        self.assertEqual(fake.alt_sent[-1], "$exit")
        self.assertEqual(fake.main_sent, [])
        giver, fake = self.make(pages=2, script={"page": "<@{}>, you can't trade right now.".format(ALT_ID)})
        outcome = self.give(giver, fake)
        self.assertEqual(outcome.status, "stopped")
        self.assertEqual(fake.alt_sent[-1], "$exit")
        giver, fake = self.make(pages=2, script={"give": None})
        outcome = self.give(giver, fake)
        self.assertIn("in time", outcome.reason)
        self.assertEqual(fake.alt_sent[-1], "$exit")

    def test_no_result_after_y_counts_toward_the_daily_cap(self):
        giver, fake = self.make(pages=2, script={"y": None})
        outcome = self.give(giver, fake)
        self.assertEqual(outcome.status, "stopped")
        self.assertEqual(giver.gives_today(), 1)

    def test_nothing_sent_when_off_alone_or_busy(self):
        cases = (
            (HaremGiveSettings(), {}, "off"),
            (None, dict(partner=None), "not running"),
            (None, dict(main_id=""), "no Main Account ID"),
            (None, dict(main_id=ALT_ID), "Main Account itself"),
            (None, dict(busy=lambda: "a perk-10 upgrade is in progress"), "busy: a perk-10 upgrade"),
            (None, dict(partner="BUSY"), "the main account is busy"),
        )
        for settings, overrides, expected in cases:
            giver, fake = self.make(pages=5)
            if overrides.get("partner") == "BUSY":
                overrides["partner"] = Partner(fake, busy="rolling or claiming")
            outcome = self.give(giver, fake, settings, **overrides)
            self.assertEqual(outcome.status, "skipped", expected)
            self.assertIn(expected, outcome.reason)
            self.assertEqual((fake.alt_sent, fake.main_sent), ([], []), expected)

    def test_another_running_main_is_not_used(self):
        giver, fake = self.make(pages=5)
        outcome = self.give(giver, fake, partner=Partner(fake, user_id=OTHER_ID))
        self.assertIn("not the account in Main Account ID", outcome.reason)
        self.assertEqual(fake.alt_sent, [])

    def test_main_busy_after_the_check_waits_and_checks_again_soon(self):
        giver, fake = self.make(pages=5)
        partner = Partner(fake)
        calls = []

        def busy():
            calls.append(1)
            return None if len(calls) == 1 else "you are using $mm by hand"

        outcome = self.give(giver, fake, partner=partner, busy=busy)
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(fake.alt_sent, ["$mm"])
        self.assertIsNone(giver.last_check())  # due again at the next wake

    def test_daily_cap(self):
        giver, fake = self.make(pages=3)
        self.assertEqual(self.give(giver, fake).status, "given")
        fake.pages = 3
        giver.check_soon()
        outcome = self.give(giver, fake)
        self.assertIn("daily limit", outcome.reason)


class MainPartnerTests(unittest.TestCase):
    def test_answer_runs_on_the_main_accounts_own_loop(self):
        main_loop = asyncio.new_event_loop()
        thread = threading.Thread(target=main_loop.run_forever, daemon=True)
        thread.start()
        try:
            seen = []

            async def answer(channel_id, text):
                seen.append((channel_id, text, asyncio.get_running_loop() is main_loop))
                return NS(id=77)

            partner = MainPartner(user_id=int(MAIN_ID), name="MainUser", loop=main_loop, answer=answer)
            self.assertTrue(partner.ready())
            self.assertEqual(partner.user_id, MAIN_ID)
            receipt = asyncio.run(partner.answer(555, "Y"))
            self.assertEqual(receipt.id, 77)
            self.assertEqual(seen, [(555, "Y", True)])
        finally:
            main_loop.call_soon_threadsafe(main_loop.stop)
            thread.join(2)
            main_loop.close()
        self.assertFalse(partner.ready())


if __name__ == "__main__":
    unittest.main()
