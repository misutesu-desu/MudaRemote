import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.status import clear_status_dirty
from mudae_core.totals import (
    KAKERA, SPHERES, SOURCE_GAME, SOURCE_GAME_GAINS, SOURCE_MANUAL, SOURCE_TU,
    AccountTotals, TuTotals, emoji_kind, parse_amount, parse_sphere_game_result, parse_tu_totals,
)
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


KAKERA_STOCK = "Stock: **159,247** <:kakera:469835869059153940>"
SPHERE_STOCK = "Stock: **905** <:spR:1080000000000000001>"
TU_RAW = (
    "You can claim now!\nNext claim reset in **60** min.\n"
    "You have **10** rolls left. Next rolls reset in **60** min.\n"
    "$rt is available!\nPower: **100%**\n"
    "Each kakera reaction consumes 40%\n1 $dk available\n"
    "$daily is on cooldown.\n$p is unavailable.\n"
    f"{KAKERA_STOCK}\n"
    "**0** $oh left for today, **0** $oc, **0** $oq and **0** $ot (+**1** stored).\n"
    "**14h 42** min before the refill. **4/12** buttons clicked.\n"
    f"{SPHERE_STOCK}\nYou can react"
)
GAME_FULL = (
    "<:spB:11> +28\n<:spB:11> +28\n<:spR:12> +168\n<:spG:13> +53\n"
    "<:spO:14> +108 (Stock: **8,635**)"
)
GAME_NO_STOCK = "<:spB:11> +292\n<:spY:15> +212\n<:spP:16> (Free) +92\n<:spR:12> +672"
WHEN = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)


class TuTotalsTests(unittest.TestCase):
    def test_raw_and_rendered_stocks(self):
        self.assertEqual(parse_tu_totals(TU_RAW), TuTotals(159247, 905))
        rendered = "Stock: 159,247 :kakera:\nStock: 905 :spR:"
        self.assertEqual(parse_tu_totals(rendered), TuTotals(159247, 905))

    def test_stock_order_uses_the_emoji(self):
        self.assertEqual(parse_tu_totals(f"{SPHERE_STOCK}\n{KAKERA_STOCK}"), TuTotals(159247, 905))

    def test_missing_or_unidentified_stocks_are_unknown(self):
        self.assertEqual(parse_tu_totals(SPHERE_STOCK), TuTotals(spheres=905))
        self.assertEqual(parse_tu_totals(KAKERA_STOCK), TuTotals(kakera=159247))
        self.assertEqual(parse_tu_totals("Stock: **159,247**\nStock: **905** <:key:1>"), TuTotals())
        self.assertEqual(parse_tu_totals("Stock: 0 <:spR:1>"), TuTotals(spheres=0))

    def test_thousands_separators(self):
        for raw, expected in (
            ("159,247", 159247), ("159.247", 159247), ("159 247", 159247),
            ("1\u00a0234\u00a0567", 1234567), ("1\u202f000", 1000), ("905", 905),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(parse_amount(f"**{raw}**"), expected)
                self.assertEqual(parse_tu_totals(f"Stock: **{raw}** <a:kakera:1>").kakera, expected)
        for unreadable in (None, "abc", "12,34"):
            self.assertIsNone(parse_amount(unreadable))

    def test_disagreeing_stocks_of_the_same_kind_are_unknown(self):
        self.assertIsNone(parse_tu_totals("Stock: 10 <:kakera:1>\nStock: 20 <:kakeraP:2>").kakera)

    def test_emoji_kinds(self):
        for name in ("kakera", "kakeraP", ":kakeraY:", "KAKERA"):
            self.assertEqual(emoji_kind(name), KAKERA)
        for name in ("spR", "sp", "spB2", "sphere_red"):
            self.assertEqual(emoji_kind(name), SPHERES)
        for name in ("key", "", None, "spark"):
            self.assertIsNone(emoji_kind(name))


class SphereGameResultTests(unittest.TestCase):
    def test_final_stock_and_repeated_gain_lines(self):
        result = parse_sphere_game_result(GAME_FULL)
        self.assertEqual(result.gains, (28, 28, 168, 53, 108))
        self.assertEqual(result.stock, 8635)

    def test_free_gain_counts(self):
        result = parse_sphere_game_result(GAME_NO_STOCK)
        self.assertEqual(result.gains, (292, 212, 92, 672))
        self.assertIsNone(result.stock)

    def test_rendered_emojis(self):
        result = parse_sphere_game_result(":spB: +28\n:spO: +108 (Stock: 8,635)")
        self.assertEqual(result.gains, (28, 108))
        self.assertEqual(result.stock, 8635)

    def test_non_sphere_gains_are_ignored(self):
        result = parse_sphere_game_result("<:kakera:1> +500\n+3 rolls\nYou can click **5** times")
        self.assertFalse(result.is_result)

    def test_gain_without_stock_leaves_unknown_total_unknown(self):
        totals = AccountTotals()
        totals.apply_sphere_game_result(900, GAME_NO_STOCK)
        self.assertIsNone(totals.spheres)

    def test_a_dark_sphere_that_changes_color_counts_on_its_own_line(self):
        text = ("<:spT:1> +304\n<:spD:2> turns into <:spP:3> (Free) +56\n"
                "<:spD:2> turns into <:spP:3>\n<:spP:3> (Free) +1,224")
        self.assertEqual(parse_sphere_game_result(text).gains, (304, 56, 1224))

    def test_new_gain_lines_count_once_across_edits(self):
        totals = AccountTotals()
        totals.set_total(SPHERES, 1000, SOURCE_TU)
        lines = GAME_NO_STOCK.splitlines() + ["<:spB:11> +10"]
        for count in range(1, 6):
            text = "\n".join(lines[:count])
            totals.apply_sphere_game_result(901, text)
            totals.apply_sphere_game_result(901, text)
            self.assertEqual(totals.spheres, 1000 + sum((292, 212, 92, 672, 10)[:count]))
        self.assertEqual(totals.snapshot()["spheres_source"], SOURCE_GAME_GAINS)

    def test_final_stock_overrides_gains_and_repeated_stock_preserves_newer_total(self):
        totals = AccountTotals()
        totals.set_total(SPHERES, 8000, SOURCE_TU)
        lines = GAME_FULL.splitlines()
        for count in range(1, len(lines) + 1):
            totals.apply_sphere_game_result(902, "\n".join(lines[:count]))
        self.assertEqual(totals.spheres, 8635)
        self.assertEqual(totals.snapshot()["spheres_source"], SOURCE_GAME)
        totals.apply_tu(TU_RAW)
        totals.apply_sphere_game_result(902, GAME_FULL)
        self.assertEqual(totals.spheres, 905)


class RunningTotalsTests(unittest.TestCase):
    def test_tu_updates_both_totals_and_snapshot(self):
        totals = AccountTotals("Test", clock=lambda: WHEN)
        totals.apply_tu(TU_RAW)
        snapshot = totals.snapshot()
        self.assertEqual((snapshot["kakera"], snapshot["spheres"]), (159247, 905))
        self.assertEqual(snapshot["source"], SOURCE_TU)
        self.assertEqual(snapshot["as_of"], WHEN.isoformat())

    def test_missing_stock_in_a_new_tu_replaces_previous_total(self):
        totals = AccountTotals()
        totals.apply_tu(TU_RAW)
        totals.apply_tu(SPHERE_STOCK)
        self.assertIsNone(totals.kakera)
        self.assertEqual(totals.spheres, 905)

    def test_at_least_and_add_require_a_known_total(self):
        totals = AccountTotals()
        self.assertFalse(totals.at_least(KAKERA, 0))
        self.assertIsNone(totals.add(KAKERA, 500, SOURCE_MANUAL))
        totals.set_total(KAKERA, 1000, SOURCE_TU)
        self.assertTrue(totals.at_least(KAKERA, 1000))
        self.assertFalse(totals.at_least(KAKERA, 1001))
        self.assertEqual(totals.add(KAKERA, -400, SOURCE_MANUAL), 600)

    def test_describe_formats_stock_and_unknown_in_ascii(self):
        totals = AccountTotals()
        self.assertEqual(totals.describe(), "kakera unknown, spheres unknown")
        totals.set_total(KAKERA, 12345, SOURCE_TU)
        self.assertEqual(totals.describe(), "kakera 12,345, spheres unknown")
        totals.set_total(SPHERES, 678, SOURCE_TU)
        self.assertEqual(totals.describe(), "kakera 12,345, spheres 678")


class AccountTotalsBotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def sleep(_client, _seconds, *args, **kwargs):
            return True

        for patch in (
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", sleep),
            mock.patch.object(mudae_bot.BotLogger, "log"),
            mock.patch.object(mudae_bot, "_tu_interval_coordinator", GlobalIntervalCoordinator()),
            mock.patch.object(mudae_bot, "_active_clients", []),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot, self.roll_channel = _create_test_client()
        self.command_channel = _Channel(5678, lambda: self.bot)
        self.bot._fetched_channels[self.command_channel.id] = self.command_channel

    async def test_physical_tu_updates_both_totals(self):
        bot = self.bot
        bot.rolling_enabled = True
        clear_status_dirty(bot)

        async def send(content, **kwargs):
            self.command_channel.sent.append(content)
            if content == "$tu":
                bot._tu_response_future.set_result(TU_RAW)
            return SimpleNamespace(id=8001, created_at=datetime.datetime.now(datetime.timezone.utc))

        self.command_channel.send = send
        await bot._runtime_check_status(bot, self.roll_channel, "$", proceed_to_rolls=False)

        self.assertEqual(self.command_channel.sent, ["$tu"])
        self.assertEqual(self.roll_channel.sent, [])
        self.assertEqual((bot.account_totals.kakera, bot.account_totals.spheres), (159247, 905))
        mudae_bot.BotLogger.log.assert_any_call(
            "Totals: kakera 159,247, spheres 905 (from $tu)", bot.preset_name, "INFO",
        )

    async def test_sphere_game_results_count_only_on_this_accounts_board(self):
        bot = self.bot
        bot.account_totals.set_total(SPHERES, 1000, SOURCE_TU)
        first = SimpleNamespace(
            id=900, channel=self.command_channel, author=SimpleNamespace(id=mudae_bot.TARGET_BOT_ID),
            content="<:spB:11> +28", created_at=datetime.datetime.now(datetime.timezone.utc),
            embeds=[], components=[], interaction=None,
        )
        await bot.events["on_message"](first)
        self.assertEqual(bot.account_totals.spheres, 1000)

        # While this account's game runs, another player's result in the same channel is still not ours.
        bot._sphere_game_response_kind = "oh"
        bot._sphere_game_response_channel_id = self.command_channel.id
        other = SimpleNamespace(**{**vars(first), "id": 901})
        await bot.events["on_message"](other)
        self.assertEqual(bot.account_totals.spheres, 1000)

        bot._own_sphere_board_ids[first.id] = True
        await bot.events["on_message"](first)
        self.assertEqual(bot.account_totals.spheres, 1028)
        bot._sphere_game_response_kind = None
        bot._sphere_game_response_channel_id = None
        edited = SimpleNamespace(**{**vars(first), "content": first.content + "\n<:spB:11> +28"})
        with mock.patch("mudae_core.player_stats.Recorder.send") as recorded:
            await bot.events["on_message_edit"](first, edited)
            await bot.events["on_message_edit"](edited, edited)
        # Each line keeps its number, so the counter takes it once however often the board is edited.
        self.assertEqual({call.args for call in recorded.call_args_list},
                         {("spheres", "900:0", 28), ("spheres", "900:1", 28)})
        self.assertEqual(bot.account_totals.spheres, 1056)
        self.assertEqual(list(bot._own_sphere_result_ids), [first.id])
        logs = [call.args[0] for call in mudae_bot.BotLogger.log.call_args_list
                if call.args[0].startswith("Totals: ")]
        self.assertEqual(logs, [
            "Totals: kakera unknown, spheres 1,028 (from the sphere game)",
            "Totals: kakera unknown, spheres 1,056 (from the sphere game)",
        ])
        self.assertEqual(self.command_channel.sent, [])
        self.assertEqual(self.roll_channel.sent, [])


if __name__ == "__main__":
    unittest.main()
