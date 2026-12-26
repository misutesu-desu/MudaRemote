import asyncio
import datetime
import os
import random
import tempfile
import unittest
from dataclasses import replace

from mudae_core.account_state import AccountStateStore
from mudae_core.max_perks import (
    LEVEL_PRICES, MAX_PAID, MAX_PERKS_DEFAULTS, MaxPerksSettings, MaxPerksUpgrader, Share, lines_fit,
    parse_spend_question, perk_lines, plan_spheres, question_problem, validate_max_perks_settings, who_is_meant,
)
from mudae_core.perk_upgrade import Perk10Settings, PerkUpgrader, _Turns
from mudae_core.totals import SPHERES, AccountTotals
from tests.max_perks_mudae import CHANNEL, FULL, MaxPerksMudae, finished, levels_for, paid_for
from tests.test_perk_upgrade import FakeMudae

WHEN = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=datetime.timezone.utc)
ALWAYS = MaxPerksSettings(enabled=True, min_spheres=200, daily_cap=50)
QUESTION = ("Do you really want to spend **3,000** <:sp:12> for **Alpha Made Up**?\n(y/n/yes/no)\nPerks upgraded:\n\n"
            "[**2**] (x5)  Base value increased")


class CalculatorTests(unittest.TestCase):
    def shares(self, listed, free):
        return [(share.name, share.gets) for share in plan_spheres(listed, free)]

    def test_the_first_is_finished_and_the_next_gets_the_rest(self):
        self.assertEqual(self.shares([("A", 20_000), ("B", 0)], 15_000), [("A", 10_000), ("B", 5_000)])

    def test_borders(self):
        self.assertEqual(self.shares([("A", 20_000), ("B", 0)], 10_000), [("A", 10_000)])
        self.assertEqual(self.shares([("A", 20_000), ("B", 0)], 10_199), [("A", 10_000)])  # 199 buy nothing
        self.assertEqual(self.shares([("A", 20_000), ("B", 0)], 10_200), [("A", 10_000), ("B", 200)])
        self.assertEqual(self.shares([("A", 20_000)], 199), [])
        self.assertEqual(self.shares([("A", 20_000)], 0), [])
        self.assertEqual(self.shares([("A", 20_000)], None), [])
        self.assertEqual(self.shares([], 50_000), [])

    def test_finished_characters_are_left_out(self):
        listed = [("A", 30_000), ("B", 30_200), ("C", 29_800), ("D", None)]
        self.assertEqual(self.shares(listed, 40_000), [("C", 200), ("D", 30_000)])

    def test_random_plans(self):
        chance = random.Random(7)
        for _ in range(500):
            listed = [("C{}".format(index), chance.randrange(0, 151) * 200) for index in range(chance.randrange(0, 40))]
            free = chance.randrange(0, 400_000)
            plan = plan_spheres(listed, free)
            spent = sum(share.gets for share in plan)
            missing = sum(MAX_PAID - paid for _name, paid in listed)
            self.assertLessEqual(spent, free)
            self.assertEqual(spent, min(spent + 199, free, missing) if spent < free - 199 else spent)
            self.assertTrue(all(0 < share.gets <= share.missing for share in plan))
            self.assertTrue(all(share.to_go == 0 for share in plan[:-1]))  # only the last may stay unfinished
            order = [name for name, paid in listed if paid < MAX_PAID]
            self.assertEqual([share.name for share in plan], order[:len(plan)])

    def test_the_price_table(self):
        self.assertEqual(paid_for(FULL), MAX_PAID)
        self.assertEqual(sum(LEVEL_PRICES), 5_000)
        for paid in (200, 1_200, 6_000, 15_600, 23_200, 29_000):
            self.assertEqual(paid_for(levels_for(paid)), paid)


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(MaxPerksSettings.from_preset({}), MaxPerksSettings())
        self.assertEqual(MaxPerksSettings().min_spheres, 30_000)
        self.assertEqual(validate_max_perks_settings(dict(MAX_PERKS_DEFAULTS)), [])

    def test_wrong_values(self):
        for key, value in (("max_perks_min_spheres", 199), ("max_perks_min_spheres", "many"), ("max_perks_daily_cap", 0),
                           ("max_perks_keep_spheres", -1), ("max_perks_list", "mm"), ("max_perks_keep_spheres", True)):
            with self.subTest(key=key, value=value):
                self.assertEqual(len(validate_max_perks_settings({key: value})), 1)
                self.assertEqual(MaxPerksSettings.from_preset({key: value}), MaxPerksSettings())


class QuestionTests(unittest.TestCase):
    SENT = (Share("Alpha Made Up", 6_000), Share("Beta, Made (Up)", 6_000), Share("Gamma", 0))

    def problem(self, text):
        problem, meant = question_problem(parse_spend_question(text), self.SENT)
        return problem, [share.name for share in meant]

    def test_a_name_names_or_a_number(self):
        for whom, meant in (
                ("**Alpha Made Up**", ["Alpha Made Up"]), ("Alpha Made Up", ["Alpha Made Up"]), ("**GAMMA**", ["Gamma"]),
                ("**1** character", ["Alpha Made Up"]), ("**2** characters", ["Alpha Made Up", "Beta, Made (Up)"]),
                ("2 characters (**Alpha Made Up**, **Gamma**)", ["Alpha Made Up", "Gamma"]),
                ("**Alpha Made Up**, **Beta, Made (Up)** and **Gamma**", [share.name for share in self.SENT]),
                ("**Alpha Made Up** $ **Gamma**", ["Alpha Made Up", "Gamma"]),
                ("Alpha Made Up\nGamma", ["Alpha Made Up", "Gamma"]),
                ("**Alpha Made Up** and 2 others", [share.name for share in self.SENT])):
            with self.subTest(whom=whom):
                self.assertEqual(self.problem(QUESTION.replace("**Alpha Made Up**", whom)), (None, meant))

    def test_what_is_never_answered_with_yes(self):
        for old, new in (
                ("**Alpha Made Up**", "**Somebody Else**"), ("**Alpha Made Up**", "**Alpha Made Up (Winter)**"),
                ("**Alpha Made Up**", "**4** characters"), ("**Alpha Made Up**", "**0** characters"),
                ("**Alpha Made Up**", "**Alpha Made Up** and 3 others"), ("**Alpha Made Up**", "3 characters (**Gamma**)"),
                ("**3,000**", "**0**"), ("**3,000**", "**24,200**"), ("<:sp:12>", "<:kakera:12>"),
                ("spend", "divorce"), (" for **Alpha Made Up**", "")):
            with self.subTest(new=new):
                self.assertIsNotNone(self.problem(QUESTION.replace(old, new))[0])

    def test_a_name_that_ends_in_marks(self):
        names = ["Who Is It?", "9S", "Dot. (Two)", "Star*", "Mary/Nora"]
        for name in names:
            question = parse_spend_question("Do you really want to spend 200 <:sp:1> for {}? (y/n/yes/no)".format(name))
            self.assertEqual(who_is_meant(question.whom, names), ((name,), 1))
            bold = parse_spend_question("Do you really want to spend 200 <:sp:1> for **{}**? (y/n/yes/no)".format(name))
            self.assertEqual(who_is_meant(bold.whom, names), ((name,), 1), name)

    def test_the_perks_named_must_be_able_to_cost_the_amount(self):
        self.assertEqual(perk_lines(QUESTION), ((2, 5),))
        self.assertEqual(perk_lines("Do you really want to spend 5 for X? [2]"), ())
        for lines, cost, characters, fits in (
                (((2, 5),), 3_000, 1, True), (((2, 5),), 4_800, 1, True), (((2, 5),), 3_200, 1, False),
                (((2, 1),), 2_000, 1, True), (((2, 7),), 7_000, 1, False), (((2, 7),), 5_200, 2, True),
                (((6, 1), (1, 2)), 1_600, 1, True), (((6, 2),), 2_000, 1, False), (((6, 2),), 2_000, 2, True),
                (((11, 1),), 1_000, 1, False), ((), 123, 1, True)):
            with self.subTest(lines=lines, cost=cost):
                self.assertEqual(lines_fit(lines, cost, characters), fits)


class FlowBase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.logs = []
        self.now = [WHEN]
        self.clock = [0.0]
        self.turns = _Turns()
        self.made = 0

    def make(self, harem, stock, **options):
        """(upgrader, the made-up Mudae, the account's totals)."""
        mudae = MaxPerksMudae(harem, stock, **options)
        self.made += 1

        async def wait(_seconds):
            await asyncio.sleep(0)
            return True
        upgrader = MaxPerksUpgrader(
            key="test#1", store=AccountStateStore(os.path.join(self.folder.name, "{}.json".format(self.made))),
            send=mudae.send, click=mudae.click, wait=wait, log=lambda text, level: self.logs.append((level, text)),
            clock=lambda: self.now[0], question_timeout=0.05, ack_timeout=0.05, followup_timeout=0.03,
            answer_delay=(0, 0), between_commands=(0, 0), turns=self.turns)
        for name in ("reply_timeout", "edit_timeout"):
            setattr(upgrader.reader, name, 0.05)
        upgrader.reader.click_delay = upgrader.reader.retry_delay = (0, 0)
        mudae.upgrader = upgrader
        totals = AccountTotals("TestUser", clock=lambda: self.now[0])
        totals.set_total(SPHERES, stock, "$tu")
        return upgrader, mudae, totals

    def run_once(self, upgrader, totals, settings=ALWAYS, **overrides):
        options = {"own_id": "20", "own_names": ("TestUser",), "totals": totals, **overrides}
        return asyncio.run(upgrader.maybe_upgrade(CHANNEL, settings, **options))

    def said(self, *levels):
        return [text for level, text in self.logs if not levels or level in levels]


class FlowTests(FlowBase):
    def test_the_owners_example(self):
        """Two characters with 6,000 paid and 4,221 spheres: one is asked about, 3,000 are spent, the other is left out."""
        first, second = [6, 0, 0, 0, 0, 1, 0, 0, 0, 0], [6, 0, 0, 0, 0, 1, 0, 0, 0, 0]
        upgrader, mudae, totals = self.make({"Alpha Made Up": first, "Beta Made Up": second}, 4_221)
        mudae.plan = lambda names: [(names[0], 1, price) for price in LEVEL_PRICES[:5]]
        outcome = self.run_once(upgrader, totals)
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up", "yes"])  # 24,000 are missing there already
        self.assertEqual((outcome.status, outcome.cost, totals.spheres), ("upgraded", 3_000, 1_221))
        self.assertEqual(self.said("SUCCESS"), [
            "Max perks: spent 3,000 spheres: Alpha Made Up got 3,000 (21,000 to go); 1,221 left (1 today)."])
        self.assertEqual(self.said("WARN", "ERROR"), [])

    def test_a_character_the_spheres_do_not_reach_may_be_left_out(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 29_000, "Beta Made Up": 25_000}, 1_221 + 1_000)
        mudae.plan = lambda names: [("Alpha Made Up", 9, 1_000)]
        outcome = self.run_once(upgrader, totals)
        self.assertEqual(mudae.commands, ["$oiall Alpha Made Up $ Beta Made Up"])
        self.assertEqual((outcome.status, mudae.answers, totals.spheres), ("upgraded", ["yes"], 1_221))
        self.assertIn("1 character(s) finished (Alpha Made Up); 1,221 left", self.said("SUCCESS")[0])

    def test_the_owners_calculation(self):
        upgrader, mudae, totals = self.make({"Beta Made Up": 200, "Alpha Made Up": 20_000}, 14_800, buys="skip")
        self.assertEqual(self.run_once(upgrader, totals).status, "upgraded")
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up $ Beta Made Up", "yes"])
        self.assertEqual((mudae.paid("Alpha Made Up"), mudae.paid("Beta Made Up"), mudae.stock), (30_000, 5_000, 0))
        self.assertEqual(self.said("SUCCESS"), [
            "Max perks: spent 14,800 spheres: 1 character(s) finished (Alpha Made Up), "
            "Beta Made Up got 4,800 (25,000 to go); 0 left (1 today)."])

    def test_every_way_mudae_may_buy_and_ask(self):
        for buys in ("number", "skip", "cheapest", "whole"):
            for turns in ("one", "round"):
                for says in ("auto", "names", "count"):
                    with self.subTest(buys=buys, turns=turns, says=says):
                        self.logs.clear()
                        upgrader, mudae, totals = self.make(
                            {"Alpha Made Up": 23_200, "Beta Made Up": 20_000, "Gamma": 200, "Delta": 30_000}, 20_600,
                            buys=buys, turns=turns, says=says)
                        outcome = self.run_once(upgrader, totals)
                        self.assertEqual(outcome.status, "upgraded", (outcome, self.logs))
                        self.assertEqual(mudae.commands, ["$oiall Alpha Made Up $ Beta Made Up $ Gamma"])
                        self.assertEqual(totals.spheres, mudae.stock)
                        self.assertEqual(self.said("WARN", "ERROR"), [])
                        self.assertTrue(all(text.startswith("Max perks") for text in self.said()), self.said())

    def test_a_hundred_characters_over_many_pages(self):
        harem = {"Finished {}".format(index): 30_000 for index in range(100)}
        harem.update({"Nearly {}".format(index): 29_000 for index in range(100)})
        harem.update({"New {}".format(index): 200 for index in range(100)})
        upgrader, mudae, totals = self.make(harem, 129_800)
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, totals.spheres), ("upgraded", 0), outcome)
        self.assertEqual(mudae.clicks, 13)  # 100 finished, 100 nearly, one new: page 14
        self.assertEqual(len(mudae.commands), 1)
        self.assertEqual(len(finished(mudae)), 201)
        self.assertEqual(upgrader.upgrades_today(), 1)
        self.assertEqual(self.said("WARN", "ERROR"), [])

    def test_a_text_too_long_for_one_message_is_split(self):
        harem = {"A Rather Long Made Up Character Name Number {:03d} (Variant)".format(index): 29_000 for index in range(60)}
        upgrader, mudae, totals = self.make(harem, 59_400)
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, outcome.characters, totals.spheres), ("upgraded", 59, 400))
        self.assertEqual(len(mudae.commands), 2)
        self.assertTrue(all(len(text) < 2_000 for text in mudae.commands))
        self.assertEqual((mudae.answers, upgrader.upgrades_today()), (["yes", "yes"], 1))

    def test_the_stock_is_spent_elsewhere_while_the_pages_are_read(self):
        upgrader, mudae, totals = self.make(dict.fromkeys(("Alpha Made Up", "Beta Made Up"), MAX_PAID), 15_000, per_page=1)
        open_list = mudae._open_list
        mudae._open_list = lambda kind: (totals.set_total(SPHERES, 0, "$tu"), open_list(kind))
        self.assertEqual(self.run_once(upgrader, totals).status, "waiting")
        self.assertIsNone(upgrader.empty_since(ALWAYS))

    def test_not_upgraded_yet(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=200, list_kind="mmz-", daily_cap=9)
        for numbers in (True, False):
            upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000, "Gamma": 0}, 31_000, numbers=numbers)
            self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
            self.assertEqual(mudae.sent, ["$mmz-", "$oiall Gamma", "yes"])
            self.assertEqual(totals.spheres, 1_000)

    def test_the_upgraded_route_stops_at_the_first_one_without_an_upgrade(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=200, daily_cap=9)
        fresh = {"Fresh {}".format(chr(65 + number)): 0 for number in range(26)}
        upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000, "Beta Made Up": 1_000, **fresh}, 500_000, strict=True)
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
        self.assertEqual(mudae.commands, ["$oiall Alpha Made Up $ Beta Made Up"])
        self.assertEqual(mudae.clicks, 0)
        upgrader, mudae, totals = self.make(fresh, 500_000, strict=True)
        outcome = self.run_once(upgrader, totals, settings)
        self.assertEqual((outcome.status, outcome.reason), ("empty", "$mmz%-z= lists no upgraded character"))
        self.assertEqual(mudae.commands, [])

    def test_hybrid_goes_on_with_the_not_upgraded_ones(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=200, list_kind="hybrid", daily_cap=9)
        harem = {"Alpha Made Up": 20_000, "Beta Made Up": MAX_PAID, "Gamma": 0}
        # Enough for the first list alone: the second is not asked for.
        upgrader, mudae, totals = self.make(harem, 10_000, strict=True)
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up", "yes"])
        # More than that: both lists, the upgraded one first.
        upgrader, mudae, totals = self.make(harem, 41_000, strict=True)
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
        self.assertEqual(mudae.sent[:3], ["$mmz%-z=", "$mmz-", "$oiall Alpha Made Up $ Gamma"])
        self.assertEqual(totals.spheres, 1_000)
        # Nobody left on either.
        upgrader, mudae, totals = self.make({"Beta Made Up": MAX_PAID}, 41_000, strict=True)
        outcome = self.run_once(upgrader, totals, settings)
        self.assertEqual((outcome.status, outcome.reason), ("empty", "$mmz%-z= and $mmz- lists no character"))
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$mmz-"])

    def test_hybrid_without_an_answer_to_the_first_list(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=200, list_kind="hybrid", daily_cap=9)
        upgrader, mudae, totals = self.make({"Gamma": 0}, 31_000, strict=True)
        send = upgrader.reader._send

        async def silent_first(channel, text):
            if text == "$mmz%-z=":
                mudae.sent.append(text)
                mudae.next_id += 1
                return type("Sent", (), {"id": mudae.next_id})()
            return await send(channel, text)
        upgrader.reader._send = silent_first
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$mmz-", "$oiall Gamma", "yes"])

    HAREM = {"Gamma": 0, "Done": MAX_PAID, "Alpha Made Up": 20_000, "Beta Made Up": 1_000}

    def test_without_perk_10(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=200, list_kind="mmz-10", daily_cap=9)
        upgrader, mudae, totals = self.make(self.HAREM, 90_000, strict=True)
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded")
        self.assertEqual(mudae.sent[0], "$mmz-10")
        self.assertEqual(len(finished(mudae)), 4)

    def test_a_command_the_player_added(self):
        for command, names in (("$mmrz", "Alpha Made Up $ Beta Made Up $ Gamma"), ("$mmz%-z", "Alpha Made Up $ Beta Made Up")):
            settings = MaxPerksSettings.from_preset({"auto_max_perks": True, "max_perks_min_spheres": 200, "max_perks_list": command})
            upgrader, mudae, totals = self.make(self.HAREM, 90_000, strict=True)
            self.assertEqual(self.run_once(upgrader, totals, settings).status, "upgraded", command)
            self.assertEqual(mudae.sent[:2], [command, "$oiall " + names])
            self.assertEqual(self.said("WARN", "ERROR"), [])
        upgrader, mudae, totals = self.make({"Done": MAX_PAID}, 90_000, strict=True)
        self.assertEqual(self.run_once(upgrader, totals, settings).status, "empty")
        self.assertIsNotNone(upgrader.empty_since(settings))
        self.assertIsNone(upgrader.empty_since(replace(settings, list_kind="$mmz-20")))  # another list is looked at right away

    def test_names_that_cannot_be_sent(self):
        upgrader, mudae, totals = self.make({"Coin $ Purse": 29_000, "Mr. 5-0 [x] (TV)": 28_000}, 2_000)
        self.assertEqual(self.run_once(upgrader, totals).status, "upgraded")
        self.assertEqual(mudae.commands, ["$oiall Mr. 5-0 [x] (TV)"])
        self.assertEqual(len([text for text in self.said("WARN") if "Coin $ Purse" in text]), 1)

    def test_names_that_are_not_found(self):
        harem = {"Alpha Made Up": 29_000, "Beta Made Up": 28_000, "Gamma": 20_000}
        upgrader, mudae, totals = self.make(harem, 3_000, unknown=["Alpha Made Up"])
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, outcome.cost, mudae.answers), ("upgraded", 2_000, ["yes"]))
        self.assertEqual(upgrader.not_found_names(), ("alpha made up",))
        # The next run takes the names after it.
        totals.set_total(SPHERES, 2_000, "$tu")
        mudae.stock = 2_000
        self.assertEqual(self.run_once(upgrader, totals).status, "upgraded")
        self.assertEqual(mudae.commands[-1], "$oiall Gamma")
        upgrader, mudae, totals = self.make(harem, 1_000, unknown=["Alpha Made Up"])
        outcome = self.run_once(upgrader, totals)
        self.assertIn("none of the names were found", outcome.reason)
        self.assertEqual((mudae.answers, totals.spheres), ([], 1_000))

    def test_everybody_is_finished(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 30_000}, 40_000)
        self.assertEqual(self.run_once(upgrader, totals).status, "empty")
        self.assertIn("has its 30,000 spheres", self.said("INFO")[-1])
        self.assertEqual(self.run_once(upgrader, totals).status, "skipped")
        self.assertEqual(mudae.sent, ["$mmz%-z="])
        other = MaxPerksSettings(enabled=True, min_spheres=200, list_kind="mmz-")
        self.assertEqual(self.run_once(upgrader, totals, other).status, "empty")  # the other list is looked at
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$mmz-"])

    def test_a_page_that_cannot_be_turned_is_no_empty_list(self):
        harem = {"Finished {}".format(index): 30_000 for index in range(20)}
        upgrader, mudae, totals = self.make({**harem, "Gamma": 0}, 40_000)

        async def dead(_button):
            return True
        upgrader.reader._click = dead
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, mudae.commands), ("stopped", []))
        self.assertIsNone(upgrader.empty_since())

    def test_the_sixth_level_is_not_reached(self):
        """What is left over starts nothing new until the stock has grown by 1,000."""
        upgrader, mudae, totals = self.make({"Alpha Made Up": [6, 0, 0, 0, 0, 1, 0, 0, 0, 0]}, 4_221)
        self.assertEqual(self.run_once(upgrader, totals).cost, 3_000)
        sent = len(mudae.sent)
        for stock in (1_221, 2_220):
            mudae.stock = stock
            totals.set_total(SPHERES, stock, "$tu")
            outcome = self.run_once(upgrader, totals)
            self.assertEqual((outcome.status, len(mudae.sent)), ("skipped", sent))
            self.assertIn("from {:,} to 2,221".format(stock), outcome.reason)
        mudae.stock = 2_221
        totals.set_total(SPHERES, 2_221, "$tu")
        self.assertEqual(self.run_once(upgrader, totals).cost, 2_200)  # the sixth level, and one of the next perk

    def test_leftovers_that_were_spent_elsewhere_count_from_there(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200, "Beta Made Up": 200}, 4_000, buys="whole")
        self.run_once(upgrader, totals)  # five perks of 1,000 would fit, a whole perk 1 (5,000) does not
        upgrader.store.put(upgrader.key, "max_perks", {"left": 4_000})
        for stock, runs in ((100, False), (1_099, False), (1_100, True)):
            mudae.stock = stock
            totals.set_total(SPHERES, stock, "$tu")
            self.assertEqual(self.run_once(upgrader, totals).status == "upgraded", runs, stock)


class WhatIsLeftTests(FlowBase):
    """Only spheres Mudae could not use wait for more; a run that ended before that is followed by the next one."""

    WANTED = MaxPerksSettings(enabled=True, min_spheres=29_800, daily_cap=9)

    def next_run(self, upgrader, totals):
        upgrader._retry_at = None
        return self.run_once(upgrader, totals, self.WANTED)

    def test_rolls_came_due_between_two_commands(self):
        harem = {"A Rather Long Made Up Character Name Number {:03d} (Variant)".format(index): 25_000 for index in range(60)}
        upgrader, mudae, totals = self.make(harem, 300_000)
        outcome = self.run_once(upgrader, totals, self.WANTED, busy=lambda: "rolls are due" if mudae.answers else None)
        self.assertEqual((outcome.status, outcome.reason, len(mudae.commands)), ("upgraded", "rolls are due", 1))
        self.assertGreater(totals.spheres, 100_000)
        self.assertEqual((self.next_run(upgrader, totals).status, totals.spheres), ("upgraded", 0))

    def test_a_page_did_not_turn(self):
        harem = {"Nearly {}".format(index): 29_000 for index in range(15)}
        upgrader, mudae, totals = self.make({**harem, "Gamma": 200, "Delta": 200}, 74_600)

        async def dead(_button):
            return True
        turn, upgrader.reader._click = upgrader.reader._click, dead
        self.assertEqual((self.run_once(upgrader, totals, self.WANTED).cost, totals.spheres), (15_000, 59_600))
        upgrader.reader._click = turn
        self.assertEqual((self.next_run(upgrader, totals).cost, totals.spheres), (59_600, 0))

    def test_a_name_was_not_found(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200, "Beta Made Up": 200, "Gamma": 200}, 59_600, unknown=["Alpha Made Up"])
        self.assertEqual((self.run_once(upgrader, totals, self.WANTED).cost, totals.spheres), (29_800, 29_800))
        self.assertEqual((self.next_run(upgrader, totals).cost, totals.spheres), (29_800, 0))
        self.assertEqual(mudae.commands[-1], "$oiall Gamma")

    def test_the_second_command_was_refused(self):
        harem = {"A Rather Long Made Up Character Name Number {:03d} (Variant)".format(index): 25_000 for index in range(60)}
        upgrader, mudae, totals = self.make(harem, 300_000, script={"ask": ["as usual", "refuse"]})
        self.assertEqual((self.run_once(upgrader, totals, self.WANTED).status, len(mudae.commands)), ("stopped", 2))
        self.assertEqual((self.next_run(upgrader, totals).status, totals.spheres), ("upgraded", 0))

    def test_mudae_cannot_stop_at_what_is_free_in_the_second_command(self):
        """Then it is known how much has to be free, and it is not asked again before."""
        harem = {"A Rather Long Made Up Character Name Number {:03d} (Variant)".format(index): 25_000 for index in range(31)}
        upgrader, mudae, totals = self.make({**harem, "Another Long Made Up Name That Goes Into The Second Command": 200}, 185_000)
        settings = MaxPerksSettings(enabled=True, min_spheres=200, daily_cap=9, keep=20_000)
        outcome = self.run_once(upgrader, totals, settings)
        self.assertEqual((outcome.cost, len(mudae.commands), mudae.answers), (155_000, 2, ["yes", "n"]))
        self.assertIn("starts at 29,800 free spheres", self.run_once(upgrader, totals, settings).reason)
        self.assertEqual(len(mudae.commands), 2)

    def test_everybody_got_everything(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200}, 69_800)
        self.assertEqual((self.run_once(upgrader, totals, self.WANTED).cost, totals.spheres), (29_800, 40_000))
        self.assertIn("grows from 40,000 to 41,000", self.next_run(upgrader, totals).reason)
        self.assertEqual(mudae.sent.count("$mmz%-z="), 1)


class OtherListTests(FlowBase):
    def test_what_one_list_left_over_does_not_hold_back_the_other(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 29_000, "Beta Made Up": 0}, 1_900, buys="skip")
        mudae.unknown = {"Beta Made Up"}
        upgrader._keep(left=1_900, left_list="mmz=")
        self.assertIn("the last run left the rest over", self.run_once(upgrader, totals).reason)
        self.assertEqual(mudae.sent, [])
        self.run_once(upgrader, totals, MaxPerksSettings(True, 200, "mmz-"))
        self.assertEqual(mudae.sent[0], "$mmz-")


class OneChannelTests(FlowBase):
    """Accounts that share a channel see every message there, and the game bot's questions name nobody."""

    def share(self, *mudaes):
        """Every message is numbered in one row and reaches all these accounts."""
        last = [1000]

        class Everybody:
            def __getattr__(_self, event):
                return lambda *args: [getattr(upgrader, event)(*args) for upgrader in upgraders]
        upgraders = [mudae.upgrader for mudae in mudaes]
        for mudae in mudaes:
            mudae.upgrader = Everybody()
            mudae.__class__ = type("Shared", (type(mudae),), {
                "next_id": property(lambda _self: last[0], lambda _self, value: last.__setitem__(0, value))})

    def perk10(self, names, stock):
        """The same as ``make`` for an account that upgrades perk 10."""
        class Perk10Mudae(FakeMudae):
            upgrader = property(lambda self: self.ref[0], lambda self, value: self.ref.__setitem__(0, value))
        upgrader, _mudae, totals = self.make({}, stock)
        mudae = Perk10Mudae([None], [names], owner="Second")
        mudae.upgrader = PerkUpgrader(
            key="second#1", store=upgrader.store, send=mudae.send, click=mudae.click, wait=upgrader._wait, log=upgrader._log,
            question_timeout=0.05, ack_timeout=0.05, followup_timeout=0.03, answer_delay=(0, 0), between_commands=(0, 0))
        mudae.upgrader._turns = self.turns
        return mudae.upgrader, mudae, totals

    def both(self, first, second, late, **options):
        """Runs both; the second one starts ``late`` steps after the first (before it when negative)."""
        async def start(start_, settings, name, steps, totals):
            for _ in range(max(0, steps)):
                await asyncio.sleep(0)
            return await start_(CHANNEL, settings, own_id=name, own_names=(name,), totals=totals, **options)

        async def go():
            return await asyncio.gather(start(*first[:2], "TestUser", -late, first[2]), start(*second[:2], "Second", late, second[2]))
        return asyncio.run(go())

    def test_perk_10_and_max_perks_do_not_read_each_others_question(self):
        for late in range(-12, 13, 2):
            with self.subTest(late=late):
                self.logs.clear()
                upgrader, mudae, totals = self.make({"Alpha Made Up": 25_000, "Beta Made Up": 25_000}, 12_000, says="count")
                perk10, other, others_totals = self.perk10(["Gamma", "Delta"], 2_000)
                self.share(mudae, other)
                outcomes = self.both((upgrader.upgrade_now, ALWAYS, totals), (perk10.upgrade_now, Perk10Settings(), others_totals),
                                     late, poll_seconds=0)
                self.assertEqual([outcome.status for outcome in outcomes], ["upgraded", "upgraded"], self.logs)
                self.assertEqual((totals.spheres, others_totals.spheres), (2_000, 0))
                self.assertEqual(self.said("WARN", "ERROR"), [])

    def test_runs_that_start_by_themselves(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 25_000}, 5_000)
        perk10, other, others_totals = self.perk10(["Gamma", "Delta"], 2_000)
        self.share(mudae, other)
        runs = (upgrader.maybe_upgrade, ALWAYS, totals), (perk10.maybe_upgrade, Perk10Settings(enabled=True), others_totals)
        self.assertEqual([outcome.status for outcome in self.both(*runs, 1)], ["upgraded", "skipped"])
        self.assertEqual((other.sent, perk10.status), ([], "Perk 10 waits: another account is upgrading in this channel."))
        self.assertIsNone(perk10.others_first(CHANNEL))  # it is free again
        self.assertEqual(self.both(*runs, 1)[1].status, "upgraded")
        upgrader, mudae, totals = self.make({"Alpha Made Up": 25_000}, 5_000)
        perk10, other, others_totals = self.perk10(["Gamma", "Delta"], 2_000)
        self.share(mudae, other)
        runs = (upgrader.maybe_upgrade, ALWAYS, totals), (perk10.maybe_upgrade, Perk10Settings(enabled=True), others_totals)
        self.assertEqual([outcome.status for outcome in self.both(*runs, -1)], ["skipped", "upgraded"])
        self.assertEqual(mudae.sent, [])

    def test_the_button_on_two_accounts(self):
        """One press reaches every account of the profile at the same moment."""
        first, second = (self.make({name: 25_000}, 5_000, owner=owner)
                         for name, owner in (("Alpha Made Up", "TestUser"), ("Beta Made Up", "Second")))
        self.share(first[1], second[1])
        outcomes = self.both(*((upgrader.upgrade_now, MaxPerksSettings(), totals) for upgrader, _mudae, totals in (first, second)),
                             0, poll_seconds=0)
        self.assertEqual([outcome.status for outcome in outcomes], ["upgraded", "upgraded"], self.logs)
        self.assertEqual((first[2].spheres, second[2].spheres), (0, 0))
        self.assertEqual(len([text for text in self.said("INFO") if "deferred while another account is upgrading" in text]), 1)
        self.assertFalse(self.turns.taken(("channel", CHANNEL.id)))

    def test_a_button_that_gives_up_leaves_the_channel_to_the_others(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 25_000}, 5_000)
        self.turns.take("another account", ("channel", CHANNEL.id))
        options = {"own_id": "20", "own_names": ("TestUser",), "totals": totals, "poll_seconds": 0, "busy_wait_seconds": 0.02}
        outcome = asyncio.run(upgrader.upgrade_now(CHANNEL, ALWAYS, **options))
        self.assertEqual((outcome.status, mudae.sent), ("stopped", []))
        self.assertIn("still busy (another account is upgrading in this channel)", outcome.reason)
        self.assertTrue(self.turns.taken(("channel", CHANNEL.id)))
        self.turns.leave("another account")
        totals.set_total(SPHERES, 100, "$tu")
        upgrader._manual_pressed_at = None
        self.assertEqual(asyncio.run(upgrader.upgrade_now(CHANNEL, ALWAYS, **options)).status, "skipped")  # too few spheres
        self.assertFalse(self.turns.taken(("channel", CHANNEL.id)))


class WhenItRunsTests(FlowBase):
    def test_from_the_owners_amount_on_and_then_everything(self):
        settings = MaxPerksSettings(enabled=True)
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200, "Beta Made Up": 200}, 29_999)
        self.assertIn("below 30,000", self.run_once(upgrader, totals, settings).reason)
        self.assertEqual(mudae.sent, [])
        mudae.stock = 44_600
        totals.set_total(SPHERES, 44_600, "$tu")
        self.assertEqual(self.run_once(upgrader, totals, settings).cost, 44_600)

    def test_what_is_left_untouched_does_not_count(self):
        settings = MaxPerksSettings(enabled=True, min_spheres=10_000, keep=5_000)
        upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000}, 14_999)
        outcome = self.run_once(upgrader, totals, settings)
        self.assertIn("9,999 are below 10,000 (5,000 stay untouched)", outcome.reason)
        mudae.stock = 15_000
        totals.set_total(SPHERES, 15_000, "$tu")
        self.assertEqual(self.run_once(upgrader, totals, settings).cost, 10_000)
        self.assertEqual(totals.spheres, 5_000)

    def test_off_busy_games_unknown_stock_and_the_daily_cap(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 0}, 40_000)
        self.assertEqual(self.run_once(upgrader, totals, MaxPerksSettings()).reason, "off")
        self.assertIn("rolling", self.run_once(upgrader, totals, busy=lambda: "rolling").reason)
        self.assertIn("$oh", self.run_once(upgrader, totals, games=lambda: "$oh 1").reason)
        upgrader.store.put(upgrader.key, "max_perks_runs", {"day": WHEN.date().isoformat(), "count": 50})
        self.assertIn("daily limit", self.run_once(upgrader, totals).reason)
        totals.set_total(SPHERES, None, "$tu")
        self.assertIn("unknown", self.run_once(upgrader, totals).reason)
        self.assertEqual(mudae.sent, [])

    def test_a_run_ends_when_the_account_becomes_busy(self):
        harem = {"Finished {}".format(index): 30_000 for index in range(40)}
        for calls, sent in ((2, ["$mmz%-z="]), (4, ["$mmz%-z="]), (5, ["$mmz%-z=", "$oiall Gamma", "n"])):
            upgrader, mudae, totals = self.make({**harem, "Gamma": 200}, 30_000)
            asked = []

            def busy():
                asked.append(1)
                return "rolls are due" if len(asked) > calls else None
            outcome = self.run_once(upgrader, totals, busy=busy)
            self.assertEqual((outcome.status, mudae.sent), ("waiting", sent), calls)
            self.assertIn("rolls are due", upgrader.status)
            self.assertIsNone(upgrader._retry_at)  # nothing went wrong: no pause
            self.assertEqual(totals.spheres, 30_000)

    def test_two_accounts_in_one_channel_take_turns(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200}, 30_000)
        self.turns.take("another account", ("channel", CHANNEL.id))
        self.assertEqual(self.run_once(upgrader, totals).status, "skipped")
        self.assertEqual(mudae.sent, [])
        self.turns.leave("another account")
        self.assertEqual(self.run_once(upgrader, totals).status, "upgraded")
        self.assertFalse(self.turns.taken(("channel", CHANNEL.id)))

    def test_the_button(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 200}, 200, buys="skip")
        upgrader.store.put(upgrader.key, "max_perks_runs", {"day": WHEN.date().isoformat(), "count": 99})
        upgrader.store.put(upgrader.key, "max_perks", {"left": 200})

        def press(**more):
            upgrader._manual_pressed_at = None
            return asyncio.run(upgrader.upgrade_now(CHANNEL, MaxPerksSettings(), own_id="20", own_names=("TestUser",),
                                                    totals=totals, poll_seconds=0.01, busy_wait_seconds=0.05, **more))
        self.assertEqual(press().cost, 200)
        self.assertIn("a perk needs at least 200", (press(), upgrader.status)[1])
        self.assertTrue(all(text.startswith("Max perks") for text in self.said()))


class WhatMudaeSaysTests(FlowBase):
    HAREM = {"Alpha Made Up": 20_000, "Beta Made Up": 200}

    def run_with(self, stock=14_800, settings=ALWAYS, **options):
        upgrader, mudae, totals = self.make(self.HAREM, stock, **options)
        return upgrader, mudae, totals, self.run_once(upgrader, totals, settings)

    def nothing_more(self, upgrader, mudae, totals, stock):
        """Whatever comes in later: the same command is not sent again."""
        sent = len(mudae.commands)
        for known in (None, stock, stock + 900):
            upgrader._retry_at = None
            totals.set_total(SPHERES, known, "$tu")
            self.run_once(upgrader, totals)
        self.assertEqual(len(mudae.commands), sent)

    def test_the_tick_on_the_command_and_words(self):
        for answer in ("tick on the command", "bought in words"):
            _upgrader, mudae, totals, outcome = self.run_with(script={"yes": [answer]})
            self.assertEqual((outcome.status, totals.spheres, mudae.stock), ("upgraded", 0, 0), answer)

    def test_an_unknown_result_is_never_tried_again(self):
        for answer in ("bought in silence", "not bought", "refuse", "says You can't do that.", "says Not enough spheres."):
            with self.subTest(answer=answer):
                upgrader, mudae, totals, outcome = self.run_with(script={"yes": [answer]})
                self.assertEqual((outcome.status, mudae.answers), ("stopped", ["yes"]))
                self.assertIsNone(totals.spheres)
                self.nothing_more(upgrader, mudae, totals, 14_800)

    def test_a_run_that_is_cut_off_after_the_yes(self):
        upgrader, mudae, totals = self.make(self.HAREM, 14_800, script={"yes": ["bought in silence"]})
        upgrader.ack_timeout, upgrader.attempt_deadline = 30, 0.2
        self.assertEqual(self.run_once(upgrader, totals).status, "stopped")
        self.assertIsNone(totals.spheres)
        self.nothing_more(upgrader, mudae, totals, 14_800)

    def test_before_the_question(self):
        for script, reason, known in ((None, "did not ask", True), ("refuse", "refusal reaction", True), ("tick", "reacted to", False),
                                      ("You don't have enough spheres!", "not enough", False),
                                      ("**TestUser**, something else entirely", "did not ask", True)):
            with self.subTest(script=script):
                self.logs.clear()
                upgrader, mudae, totals, outcome = self.run_with(script={"ask": [script]})
                self.assertEqual((outcome.status, mudae.answers), ("stopped", []))
                self.assertIn(reason, outcome.reason)
                self.assertEqual(totals.spheres is not None, known)
                self.assertIsNotNone(upgrader._retry_at)
                if not known:
                    self.nothing_more(upgrader, mudae, totals, 14_800)

    def test_a_line_for_another_player_before_the_question(self):
        for line in ("You don't have enough spheres!", "You don't have enough kakera!"):
            _upgrader, mudae, _totals, outcome = self.run_with(script={"ask": [[line, "the question"]]})
            self.assertEqual((outcome.status, mudae.answers), ("upgraded", ["yes"]), line)

    def test_a_line_about_kakera_after_the_yes_is_not_ours(self):
        upgrader, mudae, totals = self.make(self.HAREM, 14_800, script={"yes": ["tick after a stranger's line"]})
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, totals.spheres, mudae.stock), ("upgraded", 0, 0))

    def test_a_tu_answer_in_between_is_not_a_refusal(self):
        tu = ("**TestUser**, you __can't__ claim for another **40** min.\nYou have **8** rolls left.\n"
              "Next rolls reset in **20** min.\n$daily is available!\nYou can react to kakera right now!")
        _upgrader, _mudae, _totals, outcome = self.run_with(script={"ask": [[tu, "the question"]]})
        self.assertEqual(outcome.status, "upgraded", outcome)

    def test_questions_that_are_answered_with_no(self):
        good = "Do you really want to spend **{}** <:sp:1> for **{}**? (y/n/yes/no)"
        for text, reason in ((good.format("5,000", "Somebody Else"), "not about the characters"),
                             (good.format("40,200", "Beta Made Up"), "can take only"),
                             (good.format("0", "Alpha Made Up"), "no spheres"),
                             ("Do you want to divorce **Alpha Made Up**? (y/n)", None)):
            with self.subTest(text=text):
                self.logs.clear()
                upgrader, mudae, totals, outcome = self.run_with(script={"ask": [text]})
                if reason is None:  # not a question about spheres: whose it is cannot be known
                    self.assertNotIn("yes", mudae.answers)
                    continue
                self.assertEqual((outcome.status, mudae.answers, totals.spheres), ("stopped", ["n"], 14_800))
                self.assertIn(reason, outcome.reason)
                self.assertIn("Bot said: Do you", self.said("WARN")[-1])

    def test_another_players_question(self):
        other = "**Somebody**, do you really want to spend **900** <:sp:1> for **Alpha Made Up**? (y/n/yes/no)"
        _upgrader, mudae, _totals, outcome = self.run_with(script={"ask": [[other, "the question"]]})
        self.assertEqual((outcome.status, mudae.spent), ("upgraded", [14_800]))
        # Two questions that could both be ours: no yes, whichever of them came first.
        fits = "Do you really want to spend **900** <:sp:1> for **Alpha Made Up**? (y/n/yes/no)"
        for order in ([fits, "the question"], ["the question", fits]):
            _upgrader, mudae, totals, outcome = self.run_with(script={"ask": [order]})
            self.assertEqual((outcome.status, mudae.answers, totals.spheres), ("stopped", ["n"], 14_800))
            self.assertIn("second question", outcome.reason)

    def test_perks_that_do_not_add_up_are_only_noted(self):
        text = "Do you really want to spend **1,200** <:sp:1> for **Alpha Made Up**? (y/n/yes/no)\nPerks upgraded:\n[**2**] (x1)"
        _upgrader, mudae, _totals, outcome = self.run_with(script={"ask": [text]})
        self.assertEqual((outcome.status, mudae.answers), ("upgraded", ["yes"]))
        self.assertEqual(len([line for line in self.said("WARN") if "does not add up to 1,200" in line]), 1)

    def test_the_player_answers(self):
        upgrader, mudae, totals = self.make(self.HAREM, 14_800)
        wait = upgrader._wait

        async def by_hand(seconds):
            if upgrader.state == "answering":
                upgrader.user_answered()
            return await wait(seconds)
        upgrader._wait = by_hand
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, mudae.answers, totals.spheres), ("stopped", [], None))

    def test_the_stock_falls_while_the_question_is_open(self):
        upgrader, mudae, totals = self.make(self.HAREM, 14_800)
        wait = upgrader._wait

        async def spent(seconds):
            if upgrader.state == "answering":
                totals.set_total(SPHERES, 14_799, "$tu")
            return await wait(seconds)
        upgrader._wait = spent
        self.assertIn("above the free spheres (14,799)", self.run_once(upgrader, totals).reason)
        self.assertEqual(mudae.answers, ["n"])


class HeldBackTests(FlowBase):
    """Mudae knows nothing of the spheres the player leaves untouched."""

    KEEP = MaxPerksSettings(enabled=True, min_spheres=200, keep=20_000, daily_cap=9)

    def test_asked_again_with_fewer_names(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000, "Beta Made Up": 200}, 35_000)
        outcome = self.run_once(upgrader, totals, self.KEEP)
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up $ Beta Made Up", "n", "$oiall Alpha Made Up", "yes"])
        self.assertEqual((outcome.status, outcome.cost, totals.spheres), ("upgraded", 10_000, 25_000))
        self.assertEqual(upgrader.upgrades_today(), 1)
        self.assertEqual(self.said("WARN", "ERROR"), [])

    def test_nobody_can_be_finished_with_what_is_free(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000}, 25_000)
        for _ in range(3):
            self.run_once(upgrader, totals, self.KEEP)
        self.assertEqual(mudae.sent, ["$mmz%-z=", "$oiall Alpha Made Up", "n"])
        self.assertEqual(len([text for text in self.said("INFO") if "always uses the whole stock" in text]), 1)
        self.assertEqual((self.said("WARN", "ERROR"), totals.spheres), ([], 25_000))
        self.assertIn("starts at 10,000 free spheres (20,000 stay untouched)", upgrader.status)
        mudae.stock = 30_000
        totals.set_total(SPHERES, 30_000, "$tu")
        self.assertEqual(self.run_once(upgrader, totals, self.KEEP).cost, 10_000)
        self.assertEqual(totals.spheres, 20_000)

    def test_nothing_is_held_back(self):
        upgrader, mudae, totals = self.make({"Alpha Made Up": 20_000}, 35_000)
        totals.set_total(SPHERES, 9_000, "$tu")  # an old reading
        outcome = self.run_once(upgrader, totals)
        self.assertEqual((outcome.status, mudae.answers), ("stopped", ["n"]))
        self.assertIn("10,000 is above the 9,000 free spheres", outcome.reason)


class StopTests(FlowBase):
    def test_a_stop_at_any_moment_ends_the_run_before_its_next_step(self):
        """Also when it comes together with a page or with the question (Python before 3.12 lost such a stop)."""
        async def stop_after(ticks):
            upgrader, mudae, totals = self.make({"Made Up {}".format(index): 29_000 for index in range(20)}, 50_000)
            run = asyncio.ensure_future(upgrader.maybe_upgrade(
                CHANNEL, ALWAYS, own_id="20", own_names=("TestUser",), totals=totals))
            for _ in range(ticks):
                await asyncio.sleep(0)
            if run.done():
                return None
            before = list(mudae.sent)
            run.cancel()
            with self.assertRaises(asyncio.CancelledError, msg=(ticks, mudae.sent)):
                await run
            self.assertFalse(upgrader.active)
            return [text for text in mudae.sent[len(before):] if text != "n"], mudae.answers, totals.spheres
        ticks, seen = 0, set()
        while True:
            result = asyncio.run(stop_after(ticks))
            if result is None:
                break
            sent, answers, stock = result
            self.assertLessEqual(len(sent), 1, (ticks, sent))   # what was already being sent when the stop came
            self.assertIn((answers, stock), (([], 50_000), (["n"], 50_000), (["n"], None),   # None: a yes was on its way
                                             (["yes"], None), (["yes"], 30_000)), ticks)
            seen.add((tuple(answers), stock))
            ticks += 1
        self.assertGreater(ticks, 20)
        self.assertLessEqual({((), 50_000), (("n",), None), (("yes",), None)}, seen)


class RandomTests(FlowBase):
    def test_whatever_mudae_does(self):
        """Never more than is free, never a finished character, never a command again after an unknown result."""
        chance = random.Random(2412)
        for round_ in range(120):
            harem = {"Made Up {}-{}".format(round_, index): chance.choice((30_000, 29_000, 25_000, 6_000, 1_200, 200, 0))
                     for index in range(chance.randrange(1, 60))}
            stock = chance.randrange(0, 200_000)
            upgrader, mudae, totals = self.make(
                harem, stock, buys=chance.choice(("number", "skip", "cheapest", "whole")),
                turns=chance.choice(("one", "round")), says=chance.choice(("auto", "names", "count")),
                unknown=chance.sample(sorted(harem), min(len(harem), chance.choice((0, 0, 1, 3)))),
                script={"yes": chance.choices(("as usual", "bought in silence", "not bought", "bought in words", "refuse",
                                               "tick on the command"), (8, 1, 1, 1, 1, 2), k=6),
                        "ask": chance.choices(("as usual", None, "refuse"), (9, 1, 1), k=8)})
            settings = MaxPerksSettings(enabled=True, min_spheres=chance.choice((200, 5_000, 30_000)), daily_cap=9,
                                        list_kind=chance.choice(("mmz=", "mmz=", "mmz-", "hybrid")),
                                        keep=chance.choice((0, 0, 5_000, 40_000)))
            unknown_at = None  # the stock when a result stayed unknown
            for _run in range(5):
                upgrader._retry_at = None
                free = max(0, (totals.spheres or 0) - settings.keep)
                paid = {name: mudae.paid(name) for name in harem}
                before, sent, real = len(mudae.commands), len(mudae.answers), mudae.stock
                outcome = self.run_once(upgrader, totals, settings)
                spent = real - mudae.stock
                story = (round_, outcome, mudae.commands[before:], self.logs[-3:])
                self.assertLessEqual(spent, free, story)
                for command in mudae.commands[before:]:
                    names = command[len("$oiall "):].split(" $ ")
                    self.assertTrue(all(paid[name] < MAX_PAID for name in names), story)
                    self.assertEqual(len(names), len(set(names)), story)
                if unknown_at is not None:
                    self.assertEqual(mudae.commands[before:], [], story)
                if outcome.status == "upgraded":
                    self.assertEqual((outcome.cost, totals.spheres), (spent, mudae.stock), story)
                elif "yes" in mudae.answers[sent:]:
                    self.assertIsNone(totals.spheres, story)
                    unknown_at = real
                # The next $tu tells the real stock; it grew by less than 1,000, or by much more.
                grown = 0 if unknown_at is not None and mudae.stock == unknown_at else chance.choice((0, 900, 12_000))
                mudae.stock += grown
                if grown == 12_000:
                    unknown_at = None
                totals.set_total(SPHERES, mudae.stock, "$tu")
                if unknown_at is not None and mudae.stock < unknown_at:
                    unknown_at = None  # the spheres went: what came of it is known


if __name__ == "__main__":
    unittest.main()
