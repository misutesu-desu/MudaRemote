import asyncio
import unittest
from types import SimpleNamespace as NS

from mudae_core.harem_list import (
    LIST_MM, LIST_MMI, LIST_MMRK, LIST_MMZ, LIST_MMZ_PAID, HaremListReader, page_belongs_to, pager_buttons, parse_harem_page,
    parse_mmi_footer, parse_page_footer, split_own_line, split_paid,
)

class FakeClock:
    def __init__(self):
        self.seconds = 0.0

    def __call__(self):
        return self.seconds

    def run(self, coroutine):
        async def run():
            loop = asyncio.get_running_loop()
            original_time = loop.time
            loop.time = self

            def tick():
                nonlocal handle
                self.seconds += 0.01
                handle = loop.call_soon(tick)

            # Keep the loop runnable while its timers advance in virtual time.
            handle = loop.call_soon(tick)
            try:
                return await coroutine
            finally:
                handle.cancel()
                loop.time = original_time

        return asyncio.run(run())


KAKERA = "<:kakera:469835869059153940>"
CHANNEL = NS(id=555)
OTHER_CHANNEL = NS(id=556)

MM_NAMES = ["Satanichia McDowell Kurumizawa", "Senpai (TS)", "Hatsune Miku", "Rin Tōsaka", "D'Arby",
            "Mr. Satan", "ミク", "Jeanne d'Arc (Alter)", "A.I. Chan"]
MMRK_DESCRIPTION = "\n".join([
    "AVG: 4,541", "Top 15 value: 183", "", "Total value: 2,610,402 " + KAKERA, "",
    "#1 - Hatsune Miku 81,012 ka", "#2 - Senpai (TS) 60,500 ka", "#3 - Rin Tōsaka 55,000 ka",
    "#6 - Jeanne d'Arc (Alter) 40,001 ka", "#7 - Mr. Satan 9 ka", "#9 - **Satanichia McDowell Kurumizawa** 1,234 ka",
])
MMI_DESCRIPTION = "\n".join(["Gabriel DropOut", "Animanga roulette · 54,058 " + KAKERA + " · <:key:1> (822)",
                             "Claim Rank: #221", "Like Rank: #117", "Alias: Satania"])


def button(name):
    return NS(emoji=NS(name=name), label=None, custom_id=None, disabled=False)


def list_message(mid, owner="SideUser", page=1, pages=177, names=MM_NAMES, channel=CHANNEL, reference=None,
                 description=None, buttons=("⬅️", "➡️")):
    embed = NS(author=NS(name="{}'s harem".format(owner)), title=None,
               description=description if description is not None else "\n".join(names),
               footer=NS(text="Page {} / {}".format(page, pages)))
    return NS(id=mid, channel=channel, embeds=[embed], reference=NS(message_id=reference) if reference else None,
              components=[NS(children=[button(name) for name in buttons])])


def mmi_message(mid, owner="SideUser", index=1, total=2655, channel=CHANNEL):
    embed = NS(author=NS(name="Satanichia McDowell Kurumizawa"), title="Satanichia McDowell Kurumizawa",
               description=MMI_DESCRIPTION, footer=NS(text="Belongs to {} ~~ {} / {}".format(owner, index, total)))
    return NS(id=mid, channel=channel, embeds=[embed], reference=None, components=[])


class ParsingTests(unittest.TestCase):
    def test_footers(self):
        self.assertEqual(parse_page_footer("Page 1 / 158"), (1, 158))
        self.assertEqual(parse_mmi_footer("Belongs to Side User ~~ 1 / 2655"), ("Side User", 1, 2655))
        self.assertIsNone(parse_page_footer("no footer"))
        self.assertEqual(parse_page_footer("Page 1 / 1,002"), (1, 1002))
        self.assertEqual(parse_mmi_footer("Belongs to Side User ~~ 1 / 3,190"), ("Side User", 1, 3190))

    def test_a_list_without_characters_has_no_names(self):
        def read(kind, description):
            embed = NS(author=NS(name="TestUser's harem"), title=None, description=description, footer=None)
            return parse_harem_page(NS(id=9, channel=CHANNEL, embeds=[embed], components=[]), kind)

        for kind in (LIST_MM, LIST_MMZ):
            self.assertEqual(read(kind, "\u200b\n(No results)").names, ())
        self.assertEqual(read(LIST_MMRK, "\u200b\n(No results)").total_value, 0)
        self.assertEqual(read(LIST_MMZ, "Lucy (EL)").names, ("Lucy (EL)",))

    def test_page_numbers_with_a_comma(self):
        self.assertEqual(parse_page_footer("Page 1 / 1,002"), (1, 1002))
        self.assertEqual(parse_page_footer("105 total ~~ 1,001 / 1,002"), (1001, 1002))
        self.assertEqual(parse_mmi_footer("Belongs to Side User ~~ 1 / 3,190"), ("Side User", 1, 3190))

    def test_one_page_list_without_footer_is_page_one_of_one(self):
        embed = NS(author=NS(name="made_up_login's harem"), title=None, description="Alpha Made Up\nBeta Made Up",
                   footer=None)
        page = parse_harem_page(NS(id=9, channel=CHANNEL, embeds=[embed], components=[]), LIST_MMZ)
        self.assertEqual((page.owner, page.page, page.pages), ("made_up_login", 1, 1))
        self.assertEqual(page.names, ("Alpha Made Up", "Beta Made Up"))
        not_a_list = NS(author=NS(name="Some Character"), title=None, description="x", footer=None)
        self.assertIsNone(parse_harem_page(NS(id=9, channel=CHANNEL, embeds=[not_a_list], components=[]), LIST_MMZ))

    def test_title_without_an_apostrophe_is_a_list(self):
        message = list_message(9)
        message.embeds[0].author.name = "viniisss harem"
        page = parse_harem_page(message, LIST_MMZ)
        self.assertEqual(list(page.names), MM_NAMES)
        self.assertTrue(page_belongs_to(page, ["viniiss"]))
        self.assertTrue(page_belongs_to(page, ["viniisss"]))
        self.assertFalse(page_belongs_to(page, ["vini"]))

    def test_an_extra_s_before_an_apostrophe_is_another_user(self):
        page = parse_harem_page(list_message(9, owner="viniisss"), LIST_MMZ)
        self.assertFalse(page_belongs_to(page, ["viniiss"]))

    def test_unreadable_footer_is_not_a_single_page(self):
        message = list_message(9, buttons=())
        for text in ("Page 2 / ?", "Page 2 of 106"):
            with self.subTest(text=text):
                message.embeds[0].footer.text = text
                self.assertIsNone(parse_harem_page(message, LIST_MMZ))

    def test_mm_names_whole(self):
        page = parse_harem_page(list_message(10), LIST_MM)
        self.assertEqual(page.owner, "SideUser")
        self.assertEqual((page.page, page.pages), (1, 177))
        self.assertEqual(list(page.names), MM_NAMES)

    def test_mmz_with_emoji_and_markdown(self):
        description = "**Satanichia McDowell Kurumizawa** <:wish:12>\nSenpai (TS)\n\nMr\\. Satan"
        page = parse_harem_page(list_message(10, page=1, pages=158, description=description), LIST_MMZ)
        self.assertEqual(page.names, ("Satanichia McDowell Kurumizawa", "Senpai (TS)", "Mr. Satan"))
        self.assertEqual(page.pages, 158)

    def test_mmz_paid_page(self):
        description = "\n".join(["Alpha Made Up **30,000** sp", "", "Unit 07 **23,200** sp", "Mr\\. Two.Dots **600** sp",
                                 "Nothing Paid", "\u200b **400** sp"])
        page = parse_harem_page(list_message(10, page=2, pages=27, description=description), LIST_MMZ_PAID)
        self.assertEqual((page.kind, page.page, page.pages), ("mmz=", 2, 27))
        self.assertEqual(list(zip(page.names, page.paid)),
                         [("Alpha Made Up", 30000), ("Unit 07", 23200), ("Mr. Two.Dots", 600), ("Nothing Paid", None)])

    def test_paid_lines_that_end_with_a_percentage(self):
        description = "\n".join(["Alpha **23,200** sp (77%)", "Unit 07 **29,000** sp · **96.7%**", "Mr. Two **50%**", "100% Made Up **600** sp",
                                 "Done - 100%"])
        page = parse_harem_page(list_message(10, description=description), LIST_MMZ_PAID)
        self.assertEqual(list(zip(page.names, page.paid)),
                         [("Alpha", 23200), ("Unit 07", 29000), ("Mr. Two", 14800), ("100% Made Up", 600), ("Done", 30000)])

    def test_the_real_lists_of_the_log(self):
        def read(kind, description, page=1, pages=1, footer=True):
            embed = NS(author=NS(name="TestUser's harem"), title=None, description=description,
                       footer=NS(text="Page {} / {}".format(page, pages)) if footer else None)
            return parse_harem_page(NS(id=1, channel=CHANNEL, embeds=[embed], components=[], reference=None), kind)

        head = "\u200b\nTotal invested: **551,000** <:sp:1437140700604137554>\n\n"
        page = read(LIST_MMZ_PAID, head + "T.M. Opera O **23,200** sp\nK.S.Miracle **20,000** sp", pages=214)
        self.assertEqual((page.names, page.paid), (("T.M. Opera O", "K.S.Miracle"), (23_200, 20_000)))
        other = read(LIST_MMZ_PAID, head.replace("Total invested", "Something else") + "Übel **1,000** sp")
        self.assertEqual(other.names, ("Übel",))
        for kind in (LIST_MM, LIST_MMZ, LIST_MMZ_PAID):
            empty = read(kind, "\u200b\n(No results)", footer=False)
            self.assertEqual((empty.names, empty.paid, empty.pages), ((), (), 1), kind)
        self.assertEqual(read(LIST_MMRK, "\u200b\n(No results)", footer=False).total_value, 0)
        self.assertEqual(read(LIST_MMZ, "Lucy (EL)", footer=False).names, ("Lucy (EL)",))

    def test_a_line_with_rank_and_kakera(self):
        for line, found in (("**#1,129** - Yuno Gasai **1,092** ka **1,000** sp", ("Yuno Gasai", 1_000)),
                            ("**#228** - Harley Quinn (Harleen Quinzel) **579** ka", ("Harley Quinn (Harleen Quinzel)", None)),
                            ("K.S.Miracle **20,000** sp", ("K.S.Miracle", 20_000)), ("2B", ("2B", None))):
            self.assertEqual(split_own_line(line), found)

    def test_the_real_page_buttons_of_the_log(self):
        def pager(name, emoji_id):
            return NS(emoji=NS(name=name, id=emoji_id), label=None, disabled=False,
                      custom_id="1586379521920077996p973901914557268008p{}".format(emoji_id))
        left, right = pager("wleft", 847502744176820256), pager("wright", 847502746025459792)
        self.assertEqual(pager_buttons(NS(components=[NS(children=[left, right])])), (left, right))

    def test_paid_lines(self):
        for line, expected in (
                ("K.O.Made-Up **20.000** sp", ("K.O.Made-Up", 20000)),         # thousands as other languages write them
                ("Zero 2 **15 600** sp", ("Zero 2", 15600)),
                ("Zero 2 **15\u202f600** <:spR:1234567890>", ("Zero 2", 15600)),
                ("Zero 2 15\u00a0600 :spP:", ("Zero 2", 15600)),
                ("Coin$Purse [x] (TV) **7,000** <a:sp:12>", ("Coin$Purse [x] (TV)", 7000)),
                ("**Alpha Made Up** **7,000** sp", ("Alpha Made Up", 7000)),
                ("Android 18 **0** sp", ("Android 18", 0)),
                ("Android 18", ("Android 18", None)),                           # the number is the name's own
                ("Level 12 sp", ("Level 12 sp", None)),
                ("Mr. 5,000 <:kakera:1>", ("Mr. 5,000", None))):
            with self.subTest(line=line):
                self.assertEqual(split_paid(line), expected)

    def test_mmrk(self):
        page = parse_harem_page(list_message(10, description=MMRK_DESCRIPTION), LIST_MMRK)
        self.assertEqual(page.total_value, 2610402)
        self.assertEqual([item.rank for item in page.ranked], [1, 2, 3, 6, 7, 9])
        self.assertEqual(page.ranked[0].name, "Hatsune Miku")
        self.assertEqual(page.ranked[0].value, 81012)
        self.assertEqual(page.ranked[3].name, "Jeanne d'Arc (Alter)")
        self.assertEqual(page.ranked[5].name, "Satanichia McDowell Kurumizawa")
        self.assertEqual(page.ranked[4].value, 9)

    def test_mmi(self):
        page = parse_harem_page(mmi_message(10), LIST_MMI)
        self.assertEqual((page.owner, page.page, page.character_total), ("SideUser", 1, 2655))
        self.assertEqual(page.card_value, 54058)
        self.assertEqual(page.names, ("Satanichia McDowell Kurumizawa",))

    def test_not_a_list(self):
        self.assertIsNone(parse_harem_page(NS(id=1, channel=CHANNEL, embeds=[], components=[]), LIST_MM))
        plain = NS(id=1, channel=CHANNEL, components=[], embeds=[NS(author=NS(name="Hatsune Miku"), title="x",
                                                                    description="y", footer=NS(text="Page 1 / 2"))])
        self.assertIsNone(parse_harem_page(plain, LIST_MM))

    def test_pager_buttons(self):
        prev, nxt = pager_buttons(list_message(1))
        self.assertEqual((prev.emoji.name, nxt.emoji.name), ("⬅️", "➡️"))
        prev, nxt = pager_buttons(list_message(1, buttons=("a", "b")))
        self.assertEqual((prev.emoji.name, nxt.emoji.name), ("a", "b"))


class FakeDiscord:
    """Answers our list commands and edits the list message when a button is clicked."""

    def __init__(self, reader_ref, *, replies=None, edit=True, extra_before=()):
        self.reader_ref = reader_ref
        self.sent = []
        self.clicks = []
        self.next_id = 100
        self.replies = replies
        self.edit = edit
        self.extra_before = extra_before
        self.message = None

    async def send(self, channel, text):
        self.sent.append(text)
        self.next_id += 1
        my_id = self.next_id
        loop = asyncio.get_running_loop()
        for factory in self.extra_before:
            self.next_id += 1
            loop.call_soon(self.reader_ref[0].on_message, factory(self.next_id, my_id))
        self.next_id += 1
        self.message = (self.replies or (lambda mid, ref: list_message(mid, reference=ref)))(self.next_id, my_id)
        loop.call_soon(self.reader_ref[0].on_message, self.message)
        return NS(id=my_id)

    async def click(self, target):
        self.clicks.append(target.emoji.name)
        if not self.edit:
            return True
        page = parse_harem_page(self.message, LIST_MM)
        step = 1 if target.emoji.name == "➡️" else -1
        loop = asyncio.get_running_loop()
        loading = self.message  # an edit that does not turn the page yet
        loop.call_soon(self.reader_ref[0].on_edit, loading)
        self.message = list_message(self.message.id, page=page.page + step, pages=page.pages)
        loop.call_soon(self.reader_ref[0].on_edit, self.message)
        return True


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()

    def make(self, **kwargs):
        ref = [None]
        fake = FakeDiscord(ref, **kwargs)

        async def wait(seconds):
            return True

        reader = HaremListReader(send=fake.send, click=fake.click, wait=wait, monotonic=self.clock,
                                 reply_timeout=0.4,
                                 edit_timeout=0.4, click_delay=(0, 0), retry_delay=(0, 0))
        ref[0] = reader
        return reader, fake

    def test_open_and_page_through(self):
        reader, fake = self.make()

        async def run():
            result = await reader.open(CHANNEL, LIST_MM, ["SideUser"])
            self.assertEqual(result.status, "ok", result.reason)
            pager = result.pager
            self.assertEqual((await pager.next()).page, 2)
            self.assertEqual((await pager.next()).page, 3)
            self.assertEqual((await pager.previous()).page, 2)
            return result

        self.clock.run(run())
        self.assertEqual(fake.sent, ["$mm"])  # one command; pages turned by buttons
        self.assertEqual(fake.clicks, ["➡️", "➡️", "⬅️"])

    def test_read_collects(self):
        reader, fake = self.make()
        result = self.clock.run(reader.read(CHANNEL, LIST_MM, ["SideUser"], max_pages=3))
        self.assertEqual([page.page for page in result.pages], [1, 2, 3])

    def test_a_label_leads_every_line(self):
        reader, fake = self.make(edit=False, replies=lambda mid, ref: list_message(mid, reference=ref))
        lines = []
        reader._label, reader._log = "Max perks", lambda text, *_level: lines.append(text)

        async def run():
            result = await reader.open(CHANNEL, LIST_MMZ_PAID, ["SideUser"])
            return await result.pager.next()

        self.assertIsNone(self.clock.run(run()))
        self.assertEqual(fake.sent, ["$mmz%-z="])
        self.assertTrue(lines)
        self.assertEqual([line for line in lines if not line.startswith("Max perks")], [])

    def test_edit_timeout(self):
        reader, fake = self.make(edit=False)

        async def run():
            result = await reader.open(CHANNEL, LIST_MM, ["SideUser"])
            return await result.pager.next()

        self.assertIsNone(self.clock.run(run()))
        self.assertIn("did not appear", reader.last_error)
        self.assertEqual(fake.clicks, ["➡️", "➡️"])  # one retry, no loop

    def test_foreign_list_ignored(self):
        foreign = [lambda mid, ref: list_message(mid, owner="OtherUser"),
                   lambda mid, ref: list_message(mid, channel=OTHER_CHANNEL),
                   lambda mid, ref: list_message(mid, reference=ref + 999)]
        reader, fake = self.make(extra_before=foreign,
                                 replies=lambda mid, ref: list_message(mid, pages=12, reference=ref))
        result = self.clock.run(reader.open(CHANNEL, LIST_MM, ["sideuser"]))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.page.pages, 12)

    def test_only_foreign_list_times_out(self):
        reader, fake = self.make(replies=lambda mid, ref: list_message(mid, owner="OtherUser"))
        result = self.clock.run(reader.open(CHANNEL, LIST_MM, ["SideUser"]))
        self.assertEqual(result.status, "failed")
        self.assertIn("in time", result.reason)

    def test_mmi_owner_from_footer(self):
        reader, fake = self.make(replies=lambda mid, ref: mmi_message(mid))
        result = self.clock.run(reader.open(CHANNEL, LIST_MMI, ["SideUser"]))
        self.assertEqual(result.page.character_total, 2655)
        self.assertEqual(fake.sent, ["$mmi"])


if __name__ == "__main__":
    unittest.main()
