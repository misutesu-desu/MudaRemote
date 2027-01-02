"""The automatic shop upgrade, against a made-up shop (tests/shop_cards.py): nothing is sent anywhere."""

import asyncio
import datetime
import os
import tempfile
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace as NS

from mudae_core.account_state import AccountStateStore
from mudae_core.component_cards import Button, command_id
from mudae_core.shop_upgrade import (
    Goal, ShopSettings, ShopUpgrader, SpheresAboveReserve, _Turns, _within, cost_between, names_new_level, next_goal,
    automatic_order, normalize_perks, nothing_left, parse_shop_card, perks_to_raise, price_of, question_problem, shop_facts, shows_max, unknown_perk, validate_shop_settings,
)
from mudae_core.totals import SPHERES, AccountTotals
from tests.shop_cards import (
    BOT_ID, CHANNEL, COMMAND_ID, FOREIGN_TEXTS, FakeShop, OTHER_ID, OWN_ID, PRICED, RecordedShop, TEXTS, card, embed_card,
    recorded_card, text_message,
)

START = {1: 0, 2: 2, 3: 3, 4: 10, 5: 6, 6: 10, 7: 2, 8: 0, 9: 1, 10: 4}
ON = ShopSettings(enabled=True, perks=(5,), save_up=True, keep=0)


class MathTests(unittest.TestCase):
    def test_prices(self):
        self.assertEqual([price_of(level) for level in (1, 6, 7, 10)], [4000, 24000, 28000, 40000])
        self.assertEqual(cost_between(6, 10), 136_000)
        self.assertEqual(cost_between(0, 10), 220_000)
        self.assertEqual(cost_between(10, 10), 0)

    def test_the_goal_follows_the_players_order(self):
        self.assertEqual(next_goal(START, (4, 5, 3)), Goal(5, 6, 10, 136_000))   # 4 is at level 10 already
        self.assertEqual(next_goal(START, (3, 5)), Goal(3, 3, 10, cost_between(3, 10)))
        self.assertEqual(next_goal(START, (3, 5), save_up=False), Goal(3, 3, 4, 16_000))
        self.assertIsNone(next_goal(START, (4, 6)))
        self.assertIsNone(next_goal(START, ()))

    def test_a_perk_that_cannot_be_read_keeps_its_turn(self):
        known = {perk: level for perk, level in START.items() if perk != 8}
        self.assertIsNone(next_goal(known, (4, 8, 3)))
        self.assertEqual(unknown_perk(known, (4, 8, 3)), 8)
        self.assertEqual(nothing_left(known, (4, 8, 3)), "perk 8 could not be read on the card")
        self.assertEqual(next_goal(known, (3, 8)).perk, 3)   # its turn has not come
        self.assertIsNone(unknown_perk(known, (3, 8)))
        self.assertIn("no perk is chosen", nothing_left(known, ()))

    def test_settings(self):
        plain = ShopSettings.from_preset({})
        self.assertEqual((plain.enabled, plain.perks, plain.save_up, plain.keep), (False, (), True, 0))
        chosen = ShopSettings.from_preset({"auto_shop": True, "shop_perks": ["7", 5, 5, 11, "x", 0], "shop_keep_spheres": "2,000"})
        self.assertEqual((chosen.perks, chosen.keep), ((7, 5), 2000))
        self.assertEqual(normalize_perks("3, 1 2"), (3, 1, 2))
        self.assertEqual(validate_shop_settings({}), [])
        self.assertEqual(validate_shop_settings({"shop_perks": [5, 3], "shop_keep_spheres": 500}), [])
        self.assertEqual(len(validate_shop_settings({"shop_perks": [5, 5], "shop_keep_spheres": -1})), 2)
        self.assertEqual(len(validate_shop_settings({"shop_perks": [12]})), 1)


class CardTests(unittest.TestCase):
    def test_the_card_of_the_picture(self):
        found = parse_shop_card(card(START))
        self.assertEqual(found.levels, START)
        self.assertEqual(found.unread, ())
        self.assertIsNone(found.rows[5].price)   # it is only in the picture
        self.assertFalse(found.rows[4].pressable)
        self.assertTrue(found.rows[5].pressable)
        self.assertEqual(found.rows[5].custom_id, "shop-5-6")

    def test_the_level_in_every_kind_of_type(self):
        for tag in ("[LVL {}] ", "[**LVL {}**]  ", "**[LVL {}]** ", "**[**LVL {}**]** ", "\\[LVL {}\\] ", "[`LVL {}`] ", "<:spR:1> [__LVL {}__] "):
            shape = {"tag": tag, "max_tag": tag.replace("LVL {}", "MAX"), "zero_tag": tag.format(0)}
            self.assertEqual(parse_shop_card(card(START, **shape)).levels, START, tag)

    def test_prices_in_words(self):
        found = parse_shop_card(card(START, label=PRICED))
        self.assertEqual((found.rows[3].price, found.rows[5].price, found.rows[7].price), (16_000, 28_000, 12_000))

    def test_level_0_with_and_without_a_tag(self):
        # Perks 1 and 8 are at level 0; without a tag and with the price only in the picture they still are.
        for tag in ("[**LVL 0**]  ", ""):
            for label in (PRICED, ""):
                found = parse_shop_card(card(START, zero_tag=tag, label=label))
                self.assertEqual(found.levels, START, (tag, label))
                self.assertTrue(found.rows[1].pressable)
        beginner = {perk: 0 for perk in START}
        self.assertEqual(parse_shop_card(card(beginner, zero_tag="")).levels, beginner)

    def test_a_missing_tag_is_level_0_only_when_nothing_speaks_against_it(self):
        self.assertEqual(parse_shop_card(card(START, tag="", label=PRICED)).levels, START)   # by the price
        for change in ({"tag": ""}, {"tag": "[**NEW**] "}, {"tag": "[**LVL VI**] "}):   # «42% > 49%» is level 6
            found = parse_shop_card(card(START, sections={5: change}))
            self.assertEqual((found.levels, found.unread), ({perk: level for perk, level in START.items() if perk != 5}, (5,)), change)
        some = {perk: level for perk, level in START.items() if perk != 9}   # not the whole shop: no guess
        found = parse_shop_card(card(some, zero_tag="", texts={**TEXTS, 1: "Something of **perk 1**. **7%**"}))
        self.assertNotIn(1, found.rows)
        self.assertEqual(found.unread, (1,))

    def test_the_price_as_an_emoji(self):
        found = parse_shop_card(card(START, sections={5: {"emoji": {"id": "1", "name": "sp28K"}}}))
        self.assertEqual(found.rows[5].price, 28_000)

    def test_another_language(self):
        found = parse_shop_card(card(START, texts=FOREIGN_TEXTS, tag="[**NIV. {}**] ", max_tag="[**MÁX**] ", zero_tag=""))
        self.assertEqual(found.levels, START)

    def test_a_price_no_level_has_is_never_bought(self):
        for label in ("30K", "24K"):
            found = parse_shop_card(card(START, sections={5: {"label": label}}))
            self.assertNotIn(5, found.rows, label)
            self.assertEqual(found.unread, (5,), label)
            self.assertEqual(found.rows[3].level, 3)

    def test_perks_in_another_order_are_known_by_their_text(self):
        order = [5, 3, 7, 1, 4, 10, 8, 6]   # the two without a number in the text are missing
        found = parse_shop_card(card({perk: START[perk] for perk in order}, order=order))
        self.assertEqual(found.levels, {perk: START[perk] for perk in order})
        shuffled = parse_shop_card(card(START, order=[5, 3, 7, 1, 4, 10, 8, 6, 2, 9]))
        self.assertEqual({perk: shuffled.levels.get(perk) for perk in order}, {perk: START[perk] for perk in order})
        self.assertNotIn(2, shuffled.rows)
        self.assertNotIn(9, shuffled.rows)

    def test_an_ordinary_embed_with_rows_of_buttons(self):
        found = parse_shop_card(embed_card(START))
        self.assertEqual(found.levels, START)
        self.assertEqual(found.rows[5].custom_id, "shop-5-6")

    def test_other_messages_are_no_shop(self):
        self.assertIsNone(parse_shop_card(text_message("[LVL 3] perk 3", 1)))
        self.assertIsNone(parse_shop_card({}))
        roll = {"id": "1", "embeds": [{"description": "Some Series\n**905**"}],
                "components": [{"type": 1, "components": [{"type": 2, "custom_id": "x", "emoji": {"name": "kakeraP"}}]}]}
        self.assertIsNone(parse_shop_card(roll))

    def test_a_stock_on_the_card(self):
        self.assertIsNone(parse_shop_card(card(START)).stock)
        self.assertEqual(parse_shop_card(card(START, header="Shop\nStock: **84,000** <:spR:1>")).stock, 84_000)


    def test_the_recorded_card(self):
        levels = {1: 5, 2: 1, 3: 1, 4: 10, 5: 1, 6: 10, 7: 3, 8: 2, 9: 4, 10: 10}
        data = recorded_card(levels, 13_050)
        read = parse_shop_card(data)
        self.assertEqual((read.levels, read.unread, read.stock), (levels, (), 13_050))
        self.assertEqual({perk: row.price for perk, row in read.rows.items() if row.price},
                         {1: 24_000, 2: 8_000, 3: 8_000, 5: 8_000, 7: 16_000, 8: 12_000, 9: 20_000})
        self.assertEqual([perk for perk, row in read.rows.items() if row.pressable], [2, 3, 5, 8])
        self.assertEqual(command_id(data), COMMAND_ID)
        self.assertEqual(parse_shop_card(recorded_card(levels, 0)).stock, 0)
        self.assertEqual(sum(cost_between(0, level) for level in levels.values()), 808_000)   # what $shoprefund gives back


class WordsTests(unittest.TestCase):
    def test_questions(self):
        ask = "Do you really want to spend {} <:spR:900000000000000001>{}? (y/n/yes/no)"
        for text in (ask.format("28,000", ""), ask.format("**28K**", " on perk 5"), ask.format("28.000", " (level 7)"),
                     ask.format("28,000", " on perk 5, level 6 → 7 (Stock: 140,000)")):
            self.assertIsNone(question_problem(text, 5, 6, 28_000), text)
        for text in (ask.format("32,000", ""), ask.format("28,000", " on perk 3"), ask.format("28,000", " (level 8)"),
                     ask.format("28,000 of 136,000", ""), "Are you sure? (y/n)"):
            self.assertIsNotNone(question_problem(text, 5, 6, 28_000), text)

    def test_new_levels(self):
        self.assertTrue(names_new_level("Perk 5 is now **level 7**!", 5, 6))
        self.assertTrue(names_new_level("[LVL 7] done", 5, 6))
        self.assertFalse(names_new_level("Upgrade perk 5 to level 7 for 28,000 spheres?", 5, 6))
        for text in ("Perk 3 is now level 7", "level 8", "level 6", "Do you want level 7? (y/n)",
                     "Not enough spheres for level 7", "0.084% > **0.098%**"):
            self.assertFalse(names_new_level(text, 5, 6), text)


class Harness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = os.path.join(self.folder.name, "state.json")
        self.lines = []
        self.now = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
        self.skipped = 0.0
        self.busy = None
        self.games = None
        self.turns = _Turns()

    def pass_time(self, seconds):
        self.now += datetime.timedelta(seconds=seconds)
        self.skipped += seconds

    def make(self, shop, known=None, *, key="p#1", own_id=OWN_ID):
        """An upgrader for this shop; ``known`` is the stock the program knows of."""
        async def wait(_seconds):
            await asyncio.sleep(0)
            return True

        async def read(message):
            return message.raw

        totals = AccountTotals("test")
        totals.set_total(SPHERES, known, "$tu")
        upgrader = ShopUpgrader(
            key=key, store=AccountStateStore(self.path), own_id=lambda: str(own_id), send=shop.send, press=shop.press, read=read,
            wait=wait, log=lambda text, level: self.lines.append((level, text)), clock=lambda: self.now,
            monotonic=lambda: time.monotonic() + self.skipped, card_timeout=0.15, result_timeout=0.15, grace=0.05,
            between_presses=(0, 0), answer_delay=(0, 0), turns=self.turns)
        shop.upgrader, shop.totals = upgrader, totals
        return upgrader, totals

    async def go(self, upgrader, totals, settings=ON):
        return await upgrader.maybe_upgrade(CHANNEL, settings if callable(settings) else lambda: settings, own_names=["TestUser"], totals=totals,
                                            games=lambda: self.games, busy=lambda: self.busy)

    async def now_button(self, upgrader, totals, settings=ON, **more):
        return await upgrader.upgrade_now(CHANNEL, settings if callable(settings) else lambda: settings, own_names=["TestUser"], totals=totals, poll_seconds=0,
                                          games=lambda: self.games, busy=lambda: self.busy, **more)

    def text(self):
        return "\n".join(line for _level, line in self.lines)


AUTO = ShopSettings(enabled=True, auto_pick=True)
# As on a real card: which perk is at its maximum, and how far the others are.
MIXED = {1: 5, 2: 1, 3: 1, 4: 10, 5: 1, 6: 10, 7: 3, 8: 2, 9: 4, 10: 10}
TOPPED = {perk: 10 for perk in MIXED}


class PartlyReadShop(RecordedShop):
    """The recorded shop with rows whose tag says nothing."""
    hidden = ()

    def card(self, reference=None):
        data = super().card(reference)
        rows = [part for part in data["components"][0]["components"] if (part.get("accessory") or {}).get("custom_id")]
        for perk in self.hidden:
            words = rows[perk - 1]["components"][0]
            words["content"] = "[**???**]  " + words["content"].split("]  ", 1)[1]
            rows[perk - 1]["accessory"]["emoji"]["name"] = "spR"
        return data


class BotChoosesTests(Harness):
    def test_the_automatic_order_is_by_the_fewest_spheres_left(self):
        self.assertEqual(automatic_order(MIXED), (1, 9, 7, 8, 2, 3, 5, 4, 6, 10))
        self.assertEqual(automatic_order(MIXED, (4, 5)), (4, 5, 1, 9, 7, 8, 2, 3, 6, 10))
        self.assertEqual(automatic_order({}), tuple(range(1, 11)))
        self.assertEqual(next_goal(MIXED, perks_to_raise(MIXED, AUTO)), Goal(1, 5, 10, 160_000))
        self.assertEqual(next_goal(MIXED, perks_to_raise(MIXED, replace(AUTO, perks=(4, 5)))).perk, 5)
        self.assertNotIn(1, perks_to_raise(MIXED, AUTO, unread=(1,)))
        self.assertEqual(perks_to_raise(MIXED, replace(AUTO, auto_pick=False, perks=(4, 5))), (4, 5))

    def test_the_maximum_by_the_emoji_alone(self):
        for name in ("spMax", "spmax", "sp_max", "max", "sphereMax"):
            found = parse_shop_card(card(START, max_tag="", sections={4: {"emoji": {"id": "1", "name": name}}, 6: {"emoji": {"id": "1", "name": name}}}))
            self.assertEqual((found.levels[4], found.rows[4].pressable), (10, False), name)
        for name in ("spR", "sp24k", "climax", "spam"):
            self.assertFalse(shows_max(Button(custom_id="x", label="", emoji=name)), name)
        # «[LVL 5]» beside the button of the maximum: nobody knows, so it is never pressed
        found = parse_shop_card(card(START, sections={5: {"emoji": {"id": "1", "name": "spMax"}}}))
        self.assertEqual((found.unread, 5 in found.rows), ((5,), False))

    async def test_an_untouched_list_saves_for_the_nearest_perk_then_takes_the_next(self):
        shop = RecordedShop(MIXED, 13_050)
        upgrader, totals = self.make(shop, 13_050)
        await self.go(upgrader, totals, AUTO)
        self.assertEqual((shop.sent, shop.presses, upgrader.status),
                         (["$shop"], [], "Shop perk 1: level 5 → 10, 13,050 of 160,000 spheres."))
        self.assertEqual(upgrader.reserved(AUTO), 160_000)
        await self.go(upgrader, totals, AUTO)   # saving: the shop is not opened again
        self.assertEqual(shop.sent, ["$shop"])
        shop.stock = 370_000
        totals.set_total(SPHERES, 370_000, "$tu")
        await self.go(upgrader, totals, AUTO)
        self.assertEqual(shop.bought, [(1, level) for level in range(6, 11)] + [(9, level) for level in range(5, 11)])
        self.assertEqual(shop.stock, 370_000 - 160_000 - 180_000)
        self.assertEqual(upgrader.goal(AUTO), Goal(7, 3, 10, 196_000))

    async def test_level_by_level_does_not_swing(self):
        shop = RecordedShop({**MIXED, 1: 4}, 72_000)   # perks 1 and 9 are level
        upgrader, totals = self.make(shop, 72_000)
        await self.go(upgrader, totals, replace(AUTO, save_up=False))
        self.assertEqual((shop.bought, shop.stock), ([(1, 5), (1, 6), (1, 7)], 0))

    async def test_the_players_order_comes_first_and_maxed_ones_are_skipped(self):
        shop = RecordedShop(MIXED, 230_000)
        upgrader, totals = self.make(shop, 230_000)
        await self.go(upgrader, totals, replace(AUTO, perks=(4, 5)))
        self.assertEqual({perk for perk, _level in shop.bought}, {5})
        self.assertEqual(upgrader.goal(replace(AUTO, perks=(4, 5))).perk, 1)

    async def test_an_unreadable_perk_is_skipped_and_said_once(self):
        shop = PartlyReadShop(MIXED, 200_000)
        shop.hidden = (1,)
        upgrader, totals = self.make(shop, 200_000)
        await self.go(upgrader, totals, AUTO)
        self.assertEqual({perk for perk, _level in shop.bought}, {9})
        await self.go(upgrader, totals, AUTO)
        self.assertEqual(self.text().count("perk 1 cannot be read on the card, so it is skipped"), 1)
        # the player's own order waits for it, as before
        waiting = PartlyReadShop(MIXED, 200_000)
        waiting.hidden = (1,)
        upgrader, totals = self.make(waiting, 200_000)
        await self.go(upgrader, totals, ShopSettings(True, (1, 9)))
        self.assertEqual(waiting.presses, [])

    async def test_a_perk_known_before_but_unreadable_now_is_skipped_too(self):
        shop = PartlyReadShop(MIXED, 13_050)
        upgrader, totals = self.make(shop, 13_050)
        await self.go(upgrader, totals, AUTO)
        shop.hidden, shop.stock = (1,), 160_000
        totals.set_total(SPHERES, 160_000, "$tu")
        for _ in range(3):
            await self.go(upgrader, totals, AUTO)
        self.assertEqual((shop.presses, shop.sent), ([], ["$shop"] * 2))   # not opened again and again
        self.assertEqual(upgrader.goal(AUTO).perk, 9)

    async def test_one_bad_read_does_not_shut_a_perk_out(self):
        # the last unfinished perk, and the player's first one: readable again on the next card
        for levels, stock, hidden, settings, bought in (
                ({**TOPPED, 8: 2}, 900_000, 8, AUTO, [(8, level) for level in range(3, 11)]),
                ({**MIXED, 5: 9}, 150_000, 5, replace(AUTO, perks=(5,)), [(5, 10)])):
            shop = PartlyReadShop(levels, stock)
            shop.hidden = (hidden,)
            upgrader, totals = self.make(shop, stock, key="p#{}".format(hidden))
            await self.go(upgrader, totals, settings)
            shop.hidden = ()
            self.pass_time(599)
            await self.go(upgrader, totals, settings)
            self.assertEqual((shop.sent, shop.bought), (["$shop"], []))
            self.pass_time(2)
            await self.go(upgrader, totals, settings)
            self.assertEqual((shop.sent, shop.bought), (["$shop"] * 2, bought))
            self.pass_time(86_400 * 3)
            await self.go(upgrader, totals, settings)
            self.assertEqual(len(shop.sent), 2, "everything was read: no more looks")

    async def test_a_perk_that_stays_unreadable_is_looked_at_ever_more_rarely(self):
        shop = PartlyReadShop({**TOPPED, 8: 2}, 900_000)
        shop.hidden = (8,)
        upgrader, totals = self.make(shop, 900_000)
        looks = []
        for hour in range(24 * 7):
            before = len(shop.sent)
            await self.go(upgrader, totals, AUTO)
            looks += [hour] * (len(shop.sent) - before)
            self.pass_time(3600)
        self.assertEqual(looks, [0, 1, 2, 8, 32, 56, 80, 104, 128, 152])
        self.assertEqual((shop.presses, upgrader.reserved(AUTO)), ([], 0))
        # a perk known to be at its maximum needs no second look
        done = PartlyReadShop(TOPPED, 900_000)
        upgrader, totals = self.make(done, 900_000, key="p#2")
        await self.go(upgrader, totals, AUTO)
        done.hidden = (8,)
        upgrader._remember(parse_shop_card(done.card()))
        self.pass_time(86_400 * 2)
        self.assertEqual((await self.go(upgrader, totals, AUTO)).reason, "every perk is at its maximum")
        self.assertEqual(done.sent, ["$shop"])

    async def test_everything_maxed_saves_nothing_and_stays_quiet(self):
        for hidden, words in (((), "Shop: every perk is at its maximum."),
                              ((8,), "Shop: every perk that can be read is at its maximum (perk 8 could not be read).")):
            shop = PartlyReadShop(TOPPED, 900_000)
            shop.hidden = hidden
            upgrader, totals = self.make(shop, 900_000, key="p#{}".format(len(hidden) + 1))
            for _ in range(3):
                await self.go(upgrader, totals, AUTO)
            self.assertEqual((shop.sent, shop.presses, upgrader.reserved(AUTO)), (["$shop"], [], 0))
            upgrader.show(AUTO, 900_000)
            self.assertEqual(upgrader.status, words)
            self.assertNotIn("no perk is chosen", self.text())


class RecordedShopTests(Harness):
    LEVELS = {1: 5, 2: 1, 3: 1, 4: 10, 5: 1, 6: 10, 7: 3, 8: 2, 9: 4, 10: 10}

    async def test_one_perk_to_the_top_in_one_go(self):
        shop = RecordedShop(self.LEVELS, 220_000)
        upgrader, totals = self.make(shop, 220_000)
        outcome = await self.go(upgrader, totals, replace(ON, perks=(2, 9)))
        self.assertEqual((outcome.status, shop.bought), ("upgraded", [(2, level) for level in range(2, 11)]))
        self.assertEqual((shop.sent, totals.spheres, shop.stock), (["$shop"], 4_000, 4_000))

    async def test_the_card_knows_the_stock_better(self):
        shop = RecordedShop(self.LEVELS, 13_050)
        upgrader, totals = self.make(shop, 250_000)   # spent elsewhere, unseen
        outcome = await self.go(upgrader, totals, replace(ON, perks=(2,)))
        self.assertEqual((outcome.status, shop.presses, totals.spheres), ("read", [], 13_050))
        self.assertEqual(upgrader._failures(), 0)

    async def test_somebody_elses_card_at_the_same_moment(self):
        shop = RecordedShop(self.LEVELS, 220_000)
        upgrader, totals = self.make(shop, 220_000)
        opened = shop.on_shop

        def both(command):
            upgrader.wants(NS(channel=CHANNEL, content="$shop", author=NS(id=OTHER_ID)), False)
            shop.message(recorded_card({perk: 0 for perk in self.LEVELS}, 900_000, command + 1000, command - 50))
            opened(command)
        shop.on_shop = both
        outcome = await self.go(upgrader, totals, replace(ON, perks=(2,)))
        self.assertEqual((outcome.status, shop.levels[2], upgrader.levels()[3]), ("upgraded", 10, 1))

    async def test_a_level_bought_by_hand(self):
        shop = RecordedShop(self.LEVELS, 13_050)
        upgrader, totals = self.make(shop, 13_050)
        upgrader.on_hand_command(CHANNEL.id, COMMAND_ID + 7)
        shop.on_shop(COMMAND_ID + 7)
        await asyncio.sleep(0.01)
        shop.buy(2)
        shop.edit()
        await asyncio.sleep(0.01)
        self.assertEqual((upgrader.levels()[2], totals.spheres), (2, 5_050))


class RunTests(Harness):
    async def test_saves_for_the_whole_perk_then_buys_it_press_by_press(self):
        shop = FakeShop(START, 84_000)
        upgrader, totals = self.make(shop, 84_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((outcome.status, shop.sent, shop.presses), ("read", ["$shop"], []))
        self.assertEqual(upgrader.status, "Shop perk 5: level 6 → 10, 84,000 of 136,000 spheres.")
        for _ in range(3):   # nothing more is sent while it saves
            self.assertEqual((await self.go(upgrader, totals)).status, "skipped")
        self.assertEqual(shop.sent, ["$shop"])
        shop.stock = 140_000
        totals.set_total(SPHERES, 140_000, "$tu")
        outcome = await self.go(upgrader, totals)
        self.assertEqual(outcome.status, "upgraded")
        self.assertEqual(shop.bought, [(5, 7), (5, 8), (5, 9), (5, 10)])
        self.assertEqual((outcome.cost, totals.spheres, shop.stock), (136_000, 4_000, 4_000))
        self.assertEqual(shop.sent, ["$shop", "$shop"])   # the last card already showed level 10
        self.assertEqual(upgrader.status, "Shop: every chosen perk is at level 10.")

    async def test_one_level_at_a_time(self):
        shop = FakeShop(START, 61_000)
        upgrader, totals = self.make(shop, 61_000)
        await self.go(upgrader, totals, ShopSettings(True, (5, 3), False, 0))
        self.assertEqual(shop.bought, [(5, 7), (5, 8)])
        self.assertEqual(totals.spheres, 1_000)
        self.assertEqual(upgrader.status, "Shop perk 5: level 8 → 9, 1,000 of 36,000 spheres.")

    async def test_the_next_perk_follows_only_when_all_of_it_is_covered(self):
        settings = ShopSettings(True, (10, 5), True, 0)
        first = cost_between(4, 10)
        shop = FakeShop(START, first + 100_000)
        upgrader, totals = self.make(shop, first + 100_000)
        await self.go(upgrader, totals, settings)
        self.assertEqual({perk for perk, _level in shop.bought}, {10})
        self.assertEqual(upgrader.status, "Shop perk 5: level 6 → 10, 100,000 of 136,000 spheres.")
        shop = FakeShop(START, first + 136_000)
        upgrader, totals = self.make(shop, first + 136_000, key="p#2", own_id=OTHER_ID)
        await self.go(upgrader, totals, settings)
        self.assertEqual([perk for perk, _level in shop.bought], [10] * 6 + [5] * 4)

    async def test_the_keep_is_never_touched(self):
        shop = FakeShop(START, 137_000)
        upgrader, totals = self.make(shop, 137_000)
        await self.go(upgrader, totals, ShopSettings(True, (5,), True, 2_000))
        self.assertEqual(shop.bought, [])
        self.assertEqual(upgrader.status, "Shop perk 5: level 6 → 10, 135,000 of 136,000 spheres.")

    async def test_every_kind_of_answer_buys_each_level_once(self):
        for answers in (["edit"], ["private"], ["private, edit"], ["question, tick"], ["question"], ["lost, bought"],
                        ["tick", "edit", "private", "edit"], ["tick", "question, tick", "tick", "edit"]):
            for reference in (True, False):
                for twice in (False, True):
                    with self.subTest(answers=answers, reference=reference, twice=twice):
                        shop = FakeShop(START, 140_000, answers, reference=reference, twice=twice)
                        key = "{}{}{}#1".format(answers, reference, twice)
                        upgrader, totals = self.make(shop, 140_000, key=key)
                        outcome = await self.go(upgrader, totals)
                        self.assertEqual((outcome.status, shop.bought), ("upgraded", [(5, 7), (5, 8), (5, 9), (5, 10)]))
                        self.assertEqual((totals.spheres, shop.stock), (4_000, 4_000))
                        self.assertEqual((len(shop.presses), shop.stale), (4, []))

    async def test_the_shop_is_opened_again_only_when_its_card_does_not_follow(self):
        # A text or a ✅ alone proves nothing: each of the four levels is looked up before the next press.
        for answers, times in ((["edit"], 1), (["private, edit"], 1), (["private"], 5), (["question, tick"], 5)):
            shop = FakeShop(START, 140_000, answers)
            upgrader, totals = self.make(shop, 140_000, key="{}#1".format(answers))
            await self.go(upgrader, totals)
            self.assertEqual(shop.sent.count("$shop"), times, answers)

    async def test_too_few_spheres(self):
        # The program believes in more than there is (the player spent some by hand).
        shop = FakeShop(START, 30_000)
        upgrader, totals = self.make(shop, 140_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual(shop.bought, [(5, 7)])
        self.assertEqual(len(shop.presses), 2)
        self.assertIsNone(totals.spheres)   # read again from the next $tu
        self.assertEqual(outcome.status, "upgraded")
        self.assertIn("You don't have enough spheres", self.text())
        self.assertEqual((await self.go(upgrader, totals)).status, "skipped")
        self.assertEqual(len(shop.presses), 2)

    async def test_a_press_without_any_result_is_not_repeated(self):
        shop = FakeShop(START, 140_000, ["lost"])
        upgrader, totals = self.make(shop, 140_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((outcome.status, len(shop.presses), shop.bought), ("stopped", 1, []))
        self.assertEqual(shop.sent, ["$shop", "$shop"])   # one look afterwards
        self.assertEqual(totals.spheres, 140_000)
        for minutes, status in ((5, "skipped"), (6, "stopped"), (55, "skipped"), (6, "stopped"), (300, "skipped")):
            self.pass_time(minutes * 60)
            self.assertEqual((await self.go(upgrader, totals)).status, status, minutes)
        self.assertEqual(len(shop.presses), 3)

    async def test_words_that_are_not_understood_end_the_run(self):
        shop = FakeShop(START, 140_000, ["strange words"])
        upgrader, totals = self.make(shop, 140_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((len(shop.presses), shop.bought), (1, [(5, 7)]))
        self.assertEqual(outcome.bought, ((5, 7, 28_000),))   # the shop itself showed it
        self.assertEqual(totals.spheres, 112_000)
        self.assertIn("was not understood", self.text())
        self.assertIn("Bot said: «Hocus pocus, the shop smiles.»", self.text())

    async def test_words_that_only_name_the_next_level_are_no_proof(self):
        for how in ("says: Upgrade perk 5 to level 7 for 28,000 spheres?", "says: You need 28,000 spheres to reach level 7 of perk 5.",
                    "says: Perk 5 is now level 7!", "asks with buttons"):
            self.lines.clear()
            shop = FakeShop(START, 140_000, [how])
            upgrader, totals = self.make(shop, 140_000, key=how + "#1")
            outcome = await self.go(upgrader, totals)
            self.assertEqual((outcome.status, outcome.bought, totals.spheres), ("stopped", (), 140_000), how)
            self.assertEqual((len(shop.presses), shop.sent), (1, ["$shop", "$shop"]), how)
            self.assertEqual(upgrader.levels()[5], 6)
            self.assertIn("Bot said: «", self.text())
        self.assertIn("button «Confirm»", self.text())   # its build is in the log, to learn from

    async def test_a_card_that_is_edited_between_two_presses_is_the_one_that_counts(self):
        for change, bought in (({"label": "30K"}, [(5, 7)]), ({"tag": "[**?**] "}, [(5, 7)]), ({}, [(5, 7), (5, 8), (5, 9), (5, 10)])):
            shop = FakeShop(START, 140_000)
            upgrader, totals = self.make(shop, 140_000, key="{}#1".format(change))

            async def wait(_seconds):
                if len(shop.presses) == 1 and not shop.card_changes:
                    shop.card_changes = {"sections": {5: change}} if change else {}
                    shop.edit()
                    await asyncio.sleep(0.005)
                return True
            upgrader._wait = wait
            await self.go(upgrader, totals)
            self.assertEqual((shop.bought, shop.stale), (bought, []), change)

    async def test_a_question_that_asks_for_more_is_answered_no(self):
        shop = FakeShop(START, 140_000, ["question about more"])
        upgrader, totals = self.make(shop, 140_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((shop.sent.count("Y"), shop.sent.count("n"), shop.bought), (0, 1, []))
        self.assertEqual((outcome.status, len(shop.presses)), ("stopped", 1))
        self.assertIn("99,000", self.text())

    async def test_a_refusal_with_a_reaction(self):
        shop = FakeShop(START, 140_000, ["refused"])
        upgrader, totals = self.make(shop, 140_000)
        self.assertEqual((await self.go(upgrader, totals)).status, "stopped")
        self.assertEqual((len(shop.presses), shop.bought), (1, []))

    async def test_paused_before_the_press(self):
        shop = FakeShop(START, 140_000, ["paused", "edit"])
        upgrader, totals = self.make(shop, 140_000)
        self.assertEqual((await self.go(upgrader, totals)).status, "read")
        self.assertEqual(shop.bought, [])
        await self.go(upgrader, totals)   # no back-off: nothing went wrong
        self.assertEqual(len(shop.bought), 4)

    async def test_a_greyed_or_wrongly_priced_button_is_never_pressed(self):
        for change in ({"disabled": True}, {"label": "30K"}, {"label": "24K"}):
            shop = FakeShop(START, 140_000)
            shop.card_changes = {"sections": {5: change}, "label": PRICED}
            upgrader, totals = self.make(shop, 140_000, key="{}#1".format(change))
            await self.go(upgrader, totals)
            self.assertEqual((shop.presses, totals.spheres), ([], 140_000), change)

    async def test_the_settings_page_knows_the_stock_only_while_the_switch_is_on(self):
        upgrader, totals = self.make(FakeShop(START, 1_000), 1_000)
        await self.go(upgrader, totals)
        facts = lambda: shop_facts(upgrader.store.get(upgrader.key, "shop"))
        upgrader.show(AUTO, 1_234)
        self.assertEqual(facts()["stock"], 1_234)
        self.assertEqual({int(perk): fact["level"] for perk, fact in facts()["perks"].items()}, upgrader.levels())
        upgrader.show(ShopSettings(False, (), True, 0), 5_000)
        self.assertIsNone(facts()["stock"])
        self.assertEqual(shop_facts(None), {"perks": {}, "order": list(range(1, 11)), "stock": None})

    async def test_nothing_chosen_buys_nothing_and_says_so(self):
        shop = FakeShop(START, 500_000)
        upgrader, totals = self.make(shop, 500_000)
        for outcome in (await self.go(upgrader, totals, ShopSettings(True, (), True, 0)),
                        await self.now_button(upgrader, totals, ShopSettings(False, (), True, 0))):
            self.assertIn("no perk is chosen", outcome.reason)
        self.assertEqual(shop.sent, [])
        self.assertIn("no perk is chosen", self.text())
        upgrader.show(ShopSettings(True, (), True, 0), 500_000)
        self.assertEqual(upgrader.status, "Shop: no perk is chosen, so nothing is bought.")

    async def test_off_by_default_and_waits_for_other_work(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        self.assertEqual((await self.go(upgrader, totals, ShopSettings(perks=(5,)))).reason, "off")
        self.busy = "rolling or claiming"
        self.assertIn("busy", (await self.go(upgrader, totals)).reason)
        self.assertEqual(shop.sent, [])

    async def test_the_games_come_before_a_press_but_not_before_the_first_look(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        self.games = "sphere games are still available ($oh 1)"
        await self.go(upgrader, totals)
        self.assertEqual((shop.sent, shop.presses, upgrader.levels()), (["$shop"], [], START))
        self.assertIn("sphere games first", (await self.go(upgrader, totals)).reason)
        self.assertEqual(shop.sent, ["$shop"])
        self.games = None
        await self.go(upgrader, totals)
        self.assertEqual(len(shop.bought), 4)

    async def test_work_that_comes_in_between_stops_before_the_next_press(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = lambda: setattr(self, "busy", "rolling or claiming" if len(shop.presses) == 1 else None)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((outcome.status, shop.bought), ("upgraded", [(5, 7), (5, 8)]))
        self.busy = shop.before_press = None
        await self.go(upgrader, totals)   # the rest at once: no back-off, and still covered
        self.assertEqual(shop.bought[-1], (5, 10))

    async def test_an_unknown_stock_waits_for_the_next_tu(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, None)
        await self.go(upgrader, totals)
        self.assertEqual((shop.sent, shop.presses), (["$shop"], []))
        self.assertIn("unknown", (await self.go(upgrader, totals)).reason)
        self.assertEqual(upgrader.status, "Shop perk 5: level 6 → 10, 136,000 spheres needed.")
        self.assertEqual(shop.sent, ["$shop"])

    async def test_a_fresh_card_is_right_and_not_the_memory(self):
        shop = FakeShop(START, 100_000)
        upgrader, totals = self.make(shop, 100_000)
        await self.go(upgrader, totals)
        shop.levels[5] = 8   # bought elsewhere: what is left of the stock is not known
        totals.set_total(SPHERES, 140_000, "$tu")
        outcome = await self.go(upgrader, totals)
        self.assertEqual((outcome.status, shop.presses, totals.spheres), ("read", [], None))
        totals.set_total(SPHERES, 80_000, "$tu")
        shop.stock = 80_000
        await self.go(upgrader, totals)
        self.assertEqual(shop.bought, [(5, 9), (5, 10)])


class SettingsNowTests(Harness):
    """The settings count as they are at the moment of a press, not as they were when the run began."""

    async def change_before_press_2(self, *later):
        for settings in later:
            shop = FakeShop(START, 140_000)
            upgrader, totals = self.make(shop, 140_000, key="{}#1".format(settings))
            wanted = [ON]
            shop.before_press = lambda: wanted.append(settings)
            outcome = await self.go(upgrader, totals, lambda: wanted[-1])
            self.assertEqual((shop.bought, shop.stock), ([(5, 7)], 112_000), settings)
            self.assertIsNone(upgrader.retry_at())   # nothing went wrong
            yield outcome.reason

    async def test_a_change_during_a_run_counts_from_the_next_press(self):
        reasons = [reason async for reason in self.change_before_press_2(
            ShopSettings(True, (3,), True, 0), ShopSettings(True, (), True, 0), ShopSettings(True, (5,), True, 112_000),
            ShopSettings(True, (5,), False, 100_000), ShopSettings(False, (5,), True, 0))]
        self.assertIn("saving for perk 3", reasons[0])
        self.assertIn("no perk is chosen", reasons[1])
        self.assertIn("saving for perk 5: 0 of 108,000", reasons[2])
        self.assertIn("saving for perk 5: 12,000 of 32,000", reasons[3])
        self.assertIn("turned off", reasons[4])

    async def test_a_question_is_not_answered_for_a_perk_that_was_taken_off(self):
        shop = FakeShop(START, 140_000, ["question"])
        upgrader, totals = self.make(shop, 140_000)
        wanted = [ON]

        async def wait(_seconds):
            wanted.append(ShopSettings(True, (3,), True, 0))
            return True
        upgrader._wait = wait
        outcome = await self.go(upgrader, totals, lambda: wanted[-1])
        self.assertEqual((shop.sent, shop.bought), (["$shop", "n"], []))
        self.assertEqual(outcome.reason, "the chosen perks were changed")

    async def test_the_now_button_asks_again_after_its_wait(self):
        for changed, bought in ((ShopSettings(False, (3,), True, 0), {3}), (ShopSettings(False, (), True, 0), set())):
            shop = FakeShop(START, 200_000)
            upgrader, totals = self.make(shop, None, key=str(changed))
            wanted = [ON]
            run = asyncio.ensure_future(self.now_button(upgrader, totals, lambda: wanted[-1]))
            await asyncio.sleep(0.01)
            wanted.append(changed)
            totals.set_total(SPHERES, 200_000, "$tu")
            await run
            self.assertEqual({perk for perk, _level in shop.bought}, bought)
            self.assertEqual(shop.sent, ["$shop"] if bought else [])

    async def test_a_pause_ends_when_the_player_changes_the_settings(self):
        shop = FakeShop(START, 140_000, ["refused", "edit"])
        upgrader, totals = self.make(shop, 140_000)
        await self.go(upgrader, totals)
        self.assertIn("backing off", (await self.go(upgrader, totals)).reason)
        upgrader.end_pause()
        self.assertEqual((await self.go(upgrader, totals)).status, "upgraded")


class UnreadTests(Harness):
    async def test_a_card_that_cannot_be_read_is_no_refusal(self):
        shop = FakeShop(START, 140_000)
        shop.card_changes = {"tag": "[**Lv·{}·**] ", "zero_tag": "[**-**] "}   # its texts say «can't be blue»
        upgrader, totals = self.make(shop, 140_000)
        outcome = await self.go(upgrader, totals)
        self.assertEqual(outcome.reason, "no shop card that can be read came for $shop")
        self.assertIn("text «[**Lv·6·**] When a kakera button", self.text().replace("; ", " "))

    async def test_a_chosen_perk_that_cannot_be_read_any_more_is_asked_ever_more_rarely(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 0)
        await self.go(upgrader, totals)
        shop.card_changes = {"sections": {5: {"label": "30K"}}}
        totals.set_total(SPHERES, 140_000, "$tu")
        shop.sent.clear()
        for _ in range(144):   # a day of ten-minute looks
            self.pass_time(600)
            await self.go(upgrader, totals)
        self.assertLessEqual(len(shop.sent), 5)
        self.assertEqual(shop.presses, [])
        line = upgrader.line(ON, 140_000)
        self.assertEqual((line["why"], line["again"] > self.now.timestamp() * 1000), ("perk 5 could not be read on the card", True))
        self.assertIn("could not be read on the card); next try", upgrader.status)
        self.assertEqual(upgrader.reserved(ON), 136_000)   # what was saved for it stays

    async def test_the_perks_after_an_unread_one_do_not_get_its_spheres(self):
        # Perk 8 is wanted first, but its text says neither its level nor a price.
        shop = FakeShop(START, 500_000)
        shop.card_changes = {"sections": {8: {"tag": "[**?**] ", "zero_tag": "[**?**] "}}}
        upgrader, totals = self.make(shop, 500_000)
        settings = ShopSettings(True, (4, 8, 3), True, 0)
        outcome = await self.go(upgrader, totals, settings)
        self.assertEqual((outcome.status, shop.presses), ("stopped", []))
        self.assertIn("Not readable: perk 8.", self.text())
        self.assertEqual(upgrader.line(settings, 500_000)["text"], "Shop: perk 8 could not be read on the card.")
        self.assertIn("backing off", (await self.go(upgrader, totals, settings)).reason)
        self.pass_time(601)
        shop.card_changes = {}
        await self.go(upgrader, totals, settings)
        self.assertEqual({perk for perk, _level in shop.bought}, {8, 3})


class SafetyTests(Harness):
    async def test_a_restart_in_the_middle_looks_first(self):
        # The program dies right after a press that went through.
        shop = FakeShop(START, 140_000, ["edit"])
        upgrader, totals = self.make(shop, 140_000)

        def die():
            if len(shop.presses) == 2:
                raise asyncio.CancelledError
        shop.before_press = lambda: None
        original = shop.press

        async def press(*args):
            await original(*args)
            die()
            return True
        upgrader._press_button = press
        with self.assertRaises(asyncio.CancelledError):
            await self.go(upgrader, totals)
        self.assertEqual(shop.bought, [(5, 7), (5, 8)])
        self.assertIsNone(totals.spheres)
        self.turns = _Turns()
        again, totals = self.make(shop, None)
        self.assertEqual(again._state()["pending"]["from"], 7)
        self.assertEqual((await self.go(again, totals)).status, "skipped")   # no stock yet, so nothing is sent
        totals.set_total(SPHERES, shop.stock, "$tu")
        await self.go(again, totals)
        self.assertEqual(shop.bought, [(5, 7), (5, 8), (5, 9), (5, 10)])
        self.assertEqual((totals.spheres, shop.stock), (4_000, 4_000))
        self.assertNotIn("pending", again._state())

    async def test_only_one_run_for_one_account_and_one_shop_in_a_channel(self):
        shop, twin = FakeShop(START, 140_000), FakeShop(START, 140_000)
        first, totals = self.make(shop, 140_000)
        second, twin_totals = self.make(twin, 140_000, key="other profile#1")
        done = await asyncio.gather(self.go(first, totals), self.go(second, twin_totals), self.go(first, totals))
        self.assertEqual([outcome.status for outcome in done], ["upgraded", "skipped", "skipped"])
        self.assertEqual((len(shop.bought), twin.sent), (4, []))

    async def test_the_button_waits_for_another_account_in_the_channel(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        self.turns.take("another account", ("channel", CHANNEL.id))
        self.assertIsNotNone(upgrader.others_first(CHANNEL))
        run = asyncio.ensure_future(self.now_button(upgrader, totals))
        await asyncio.sleep(0.01)
        self.assertEqual(shop.sent, [])
        self.turns.leave("another account")
        self.assertEqual((await run).status, "upgraded")

    async def test_a_press_by_the_player_on_the_same_card(self):
        # They buy one level themselves between two presses: it counts once and the goal stays level 10.
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)

        async def wait(_seconds):
            if len(shop.presses) == 1 and len(shop.bought) == 1:
                shop.buy(5)
                shop.edit()
            await asyncio.sleep(0.01)
            return True
        upgrader._wait = wait
        await self.go(upgrader, totals)
        self.assertEqual((shop.bought[-1], len(shop.presses)), ((5, 10), 3))
        self.assertEqual((totals.spheres, shop.stock), (4_000, 4_000))

    async def test_two_levels_for_one_press_stop_the_run(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = lambda: shop.buy(5)   # the player pressed at the same moment
        outcome = await self.go(upgrader, totals)
        self.assertEqual((len(shop.presses), shop.bought), (1, [(5, 7), (5, 8)]))
        self.assertIn("rose by 2 levels", outcome.reason)
        self.assertEqual(totals.spheres, shop.stock)

    async def test_the_player_opens_the_shop_during_a_run(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = lambda: upgrader.on_hand_command(CHANNEL.id, 5)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((len(shop.presses), outcome.reason), (1, "you are using the shop yourself"))

    TU = ("**TestUser**, you can't claim for another **1h 20** min.\nYou have **0** rolls left. Next rolls reset in "
          "**57** min.\nYou can't react to kakera for **33** min.\nPower: **29%**")

    async def test_the_answer_to_tu_before_the_card_is_not_a_refusal(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        opened = shop.on_shop
        shop.on_shop = lambda *command: (shop.text(self.TU), opened(*command))
        await self.go(upgrader, totals)
        self.assertIsNone(upgrader.retry_at())
        self.assertGreater(len(shop.presses), 2)

    async def test_the_answer_to_tu_before_a_level_is_not_a_refusal(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = lambda: shop.text(self.TU) if len(shop.presses) == 2 else None
        await self.go(upgrader, totals)
        self.assertIsNone(upgrader.retry_at())
        self.assertGreater(len(shop.presses), 2)

    async def test_perks_given_back_are_read_again(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        await self.go(upgrader, totals)
        self.assertTrue(upgrader.levels())
        upgrader.forget_levels()
        self.assertEqual(upgrader.levels(), {})

    async def test_the_player_buys_on_a_card_of_their_own(self):
        shop = FakeShop(START, 100_000)
        upgrader, totals = self.make(shop, 100_000)
        await self.go(upgrader, totals)
        upgrader.on_hand_command(CHANNEL.id, 5001)
        shop.on_shop(5001)
        await asyncio.sleep(0.01)
        shop.buy(3)
        shop.edit()
        await asyncio.sleep(0.01)
        self.assertEqual((upgrader.levels()[3], totals.spheres), (4, 84_000))

    async def test_the_answer_of_the_player_ends_it(self):
        shop = FakeShop(START, 140_000, ["question"])
        upgrader, totals = self.make(shop, 140_000)

        async def wait(_seconds):
            await asyncio.sleep(0)
            upgrader.user_answered()
            return True
        upgrader._wait = wait
        outcome = await self.go(upgrader, totals)
        self.assertEqual([text for text in shop.sent if text != "$shop"], [])
        self.assertEqual(outcome.reason, "you are using the shop yourself")

    async def test_another_players_shop_is_left_alone(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        stranger = card({perk: 0 for perk in START}, 8000, extra={"interaction_metadata": {"user": {"id": str(OTHER_ID)}}})
        shop.on_shop = lambda _id: shop.message({**stranger, "id": "8800"})
        self.assertEqual((await self.go(upgrader, totals)).status, "stopped")
        self.assertEqual(upgrader.levels(), {})

    async def test_right_after_another_accounts_shop_nothing_is_sent(self):
        shop = FakeShop(START, 140_000, reference=False)   # the card names nobody
        upgrader, totals = self.make(shop, 140_000)
        self.assertFalse(upgrader.wants(NS(channel=CHANNEL, content="$shop", author=NS(id=OTHER_ID)), False))
        self.pass_time(5)
        outcome = await self.go(upgrader, totals)
        self.assertEqual((outcome.status, shop.sent), ("skipped", []))
        self.assertIsNone(upgrader.reserved(ON))   # not known yet: perk 10 goes on waiting
        self.pass_time(36)
        self.assertEqual((await self.go(upgrader, totals)).status, "upgraded")

    async def test_two_shops_at_the_same_moment_are_no_guess_and_no_failure(self):
        shop = FakeShop(START, 140_000, reference=False)
        upgrader, totals = self.make(shop, 140_000)
        opened = shop.on_shop

        def both(command_id):
            upgrader.wants(NS(channel=CHANNEL, content="$shop", author=NS(id=OTHER_ID)), False)
            opened(command_id)
        shop.on_shop = both
        outcome = await self.go(upgrader, totals)
        self.assertIn("somebody else opened the shop", outcome.reason)
        self.assertEqual((shop.presses, upgrader._failures(), upgrader.reserved(ON)), ([], 0, None))
        shop.on_shop = opened
        self.pass_time(300)
        self.assertEqual((await self.go(upgrader, totals)).status, "skipped")
        self.pass_time(301)
        self.assertEqual((await self.go(upgrader, totals)).status, "upgraded")

    async def test_a_cancel_during_a_press_ends_the_run(self):
        # The library answers a cancel with an error of its own, as if Discord had not replied.
        for how in ("cancel", "deadline"):
            shop = FakeShop(START, 140_000)
            upgrader, totals = self.make(shop, 140_000, key=how + "#1")
            upgrader.deadline = 0.5 if how == "deadline" else 5
            pressed = shop.press

            async def press(*args):
                await pressed(*args)
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError as exc:
                    raise RuntimeError("no response") from exc
            upgrader._press_button = press
            run = asyncio.ensure_future(self.go(upgrader, totals))
            while not shop.presses and not run.done():
                await asyncio.sleep(0.001)
            if how == "cancel":
                run.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await run
            else:
                self.assertIn("did not finish", (await run).reason)
            self.assertEqual((len(shop.presses), totals.spheres, upgrader.active), (1, None, False), how)
            self.assertIn("pending", upgrader._state())

    async def test_a_cancel_together_with_an_answer_is_not_lost(self):
        for ticks in range(6):
            queue = asyncio.Queue()
            waiting = asyncio.ensure_future(_within(queue.get(), 5))
            for _ in range(5):
                await asyncio.sleep(0)
            queue.put_nowait("card")
            for _ in range(ticks):
                if waiting.done():
                    break
                await asyncio.sleep(0)
            if not waiting.done():
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError, msg=ticks):
                    await waiting
        with self.assertRaises(asyncio.TimeoutError):
            await _within(asyncio.sleep(5), 0.01)

    async def test_an_edit_that_shows_less_or_the_same_proves_nothing(self):
        shop = FakeShop(START, 140_000, ["lost"])
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = shop.edit
        self.assertEqual((await self.go(upgrader, totals)).status, "stopped")
        self.assertEqual(totals.spheres, 140_000)

    async def test_a_late_tick_of_the_press_before_is_no_proof(self):
        shop = FakeShop(START, 140_000, ["edit", "lost"])
        upgrader, totals = self.make(shop, 140_000)
        shop.before_press = lambda: len(shop.presses) == 1 and shop.soon(upgrader.on_ack, shop.card_id)
        await self.go(upgrader, totals)
        self.assertEqual((shop.bought, totals.spheres, len(shop.presses)), ([(5, 7)], 112_000, 2))

    async def test_an_unreadable_shop_is_asked_ever_more_rarely(self):
        shop = FakeShop(START, 140_000)
        shop.on_shop = lambda _id: shop.text("The shop is closed today.")
        upgrader, totals = self.make(shop, 140_000)
        for _ in range(7 * 24 * 6):
            await_ = await self.go(upgrader, totals)
            self.assertNotEqual(await_.status, "upgraded")
            self.pass_time(600)
        self.assertLessEqual(len(shop.sent), 11)
        self.assertEqual(shop.presses, [])


class NowButtonTests(Harness):
    async def test_runs_once_with_the_switch_off(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, 140_000)
        off = ShopSettings(False, (5,), True, 0)
        self.assertEqual((await self.now_button(upgrader, totals, off)).status, "upgraded")
        self.assertEqual(len(shop.bought), 4)
        self.assertEqual((await self.now_button(upgrader, totals, off)).status, "ignored")

    async def test_saves_as_the_settings_say(self):
        shop = FakeShop(START, 100_000)
        upgrader, totals = self.make(shop, 100_000)
        outcome = await self.now_button(upgrader, totals)
        self.assertEqual((outcome.status, shop.sent, shop.presses), ("read", ["$shop"], []))
        self.assertIn("nothing bought — saving for perk 5: 100,000 of 136,000 spheres", self.text())

    async def test_waits_for_a_stock_and_never_asks_for_one(self):
        shop = FakeShop(START, 140_000)
        upgrader, totals = self.make(shop, None)
        run = asyncio.ensure_future(self.now_button(upgrader, totals))
        await asyncio.sleep(0.02)
        self.assertEqual(shop.sent, [])
        totals.set_total(SPHERES, 140_000, "$tu")
        self.assertEqual((await run).status, "upgraded")
        self.assertNotIn("$tu", shop.sent)


class ReserveTests(Harness):
    async def test_what_is_left_for_perk_10(self):
        shop = FakeShop(START, 100_000)
        upgrader, totals = self.make(shop, 100_000)
        settings = ShopSettings(True, (5,), True, 1_000)
        left = SpheresAboveReserve(totals, lambda: upgrader.reserved(settings))
        self.assertEqual(left.spheres, 0)   # nothing is spent before the levels are known
        self.assertIn("until the shop's levels are read", left.held_note)
        await self.go(upgrader, totals, settings)
        self.assertEqual((upgrader.reserved(settings), left.spheres), (137_000, 0))
        self.assertIn("137,000 are kept for the shop", left.held_note)
        totals.set_total(SPHERES, 150_000, "$tu")
        self.assertEqual(left.spheres, 13_000)
        left.add(SPHERES, -13_000, "give")
        self.assertEqual((totals.spheres, left.spheres), (137_000, 0))
        self.assertEqual(upgrader.reserved(ShopSettings(False, (5,), True, 1_000)), 0)
        self.assertEqual(upgrader.reserved(ShopSettings(True, (4, 6), True, 1_000)), 0)   # all at level 10
        self.assertEqual(upgrader.reserved(ShopSettings(True, (5,), False, 0)), 28_000)
        totals.set_total(SPHERES, None, "$tu")
        self.assertIsNone(left.spheres)

    async def test_a_shop_that_cannot_be_read_holds_nothing_back(self):
        shop = FakeShop(START, 100_000)
        shop.on_shop = lambda _id: None
        upgrader, totals = self.make(shop, 100_000)
        self.assertIsNone(upgrader.reserved(ON))
        await self.go(upgrader, totals)
        self.assertEqual(upgrader.reserved(ON), 0)


class WeekTests(Harness):
    async def test_a_week_needs_few_shop_messages_and_no_tu(self):
        """4,000 spheres an hour, a look every 10 minutes, a restart a day: 672,000 spheres in all."""
        settings = ShopSettings(True, (5, 3, 7), True, 0)
        shop = FakeShop(START, 0)
        upgrader, totals = self.make(shop, 0)
        for step in range(7 * 24 * 6):
            if step % 6 == 0:
                shop.stock += 4_000
                totals.set_total(SPHERES, shop.stock, "$tu")
            if step % 144 == 143:
                upgrader, totals = self.make(shop, None)
            await self.go(upgrader, totals, settings)
            self.pass_time(600)
        self.assertEqual([shop.levels[perk] for perk in (5, 3, 7)], [10, 10, 10])
        self.assertEqual(len(shop.bought), 4 + 7 + 8)
        self.assertEqual(shop.sent.count("$shop"), 4)   # the first look and one for each perk
        self.assertEqual(set(shop.sent), {"$shop"})

    async def test_levels_one_by_one_need_one_message_each(self):
        settings = ShopSettings(True, (5, 3, 7), False, 0)
        shop = FakeShop(START, 0)
        upgrader, totals = self.make(shop, 0)
        for _hour in range(7 * 24):
            shop.stock += 4_000
            totals.set_total(SPHERES, shop.stock, "$tu")
            await self.go(upgrader, totals, settings)
            self.pass_time(3600)
        self.assertEqual(len(shop.bought), 4 + 7 + 8)
        self.assertLessEqual(shop.sent.count("$shop"), 1 + len(shop.bought))


if __name__ == "__main__":
    unittest.main()
