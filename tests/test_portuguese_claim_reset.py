import datetime
import re
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.status import clear_status_dirty
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


def _pt_tu(claim="2h 51", rolls="51", count=8):
    return (
        f"**Player**, você __pode__ se casar agora mesmo! A próxima reinicialização é em **{claim}** min. "
        f"Você tem **{count}** rolls restantes. A próxima reinicialização é em **{rolls}** min. "
        "Próximo reset do $daily em **9h 15** min. $rt está pronto! "
        "Power: **100%** Cada botão de kakera consume 40% de seu reaction power. "
        "**1** $dk no estoque. Você pode reagir a um kakera agora."
    )


class PortugueseClaimResetPatternTests(unittest.TestCase):
    def test_claim_reset_pattern_keeps_two_capture_groups(self):
        self.assertEqual(re.compile(mudae_bot.REGEX_PATTERNS["CLAIM_RESET"]).groups, 2)

    def test_reads_portuguese_ready_claim_reset_timer(self):
        cases = (
            (_pt_tu("3h 00", "51"), 180),
            (_pt_tu("2h 51", "51"), 171),
            (_pt_tu("45", "51"), 45),
            (_pt_tu("2h 51", "51").replace("**", "").replace("__", ""), 171),
            (_pt_tu("3h\u00a000", "51").replace("é em ", "é em\u00a0"), 180),
            # $tuarrange with $daily before the claim line must still read the claim timer.
            ("Próximo reset do $daily em **9h 15** min. " + _pt_tu(), 171),
            ("Próximo reset do $daily em **9h 15** min.\n" + _pt_tu(), 171),
        )
        for text, expected in cases:
            with self.subTest(expected=expected, text=text[:70]):
                self.assertEqual(
                    mudae_bot.parse_timer_minutes("CLAIM_RESET", text.lower()),
                    expected,
                )

    def test_never_reads_portuguese_rolls_reset_as_claim_reset(self):
        cases = (
            (
                "**Player**, você __pode__ se casar agora mesmo! "
                "Você tem **8** rolls restantes. A próxima reinicialização é em **51** min."
            ),
            (
                "**Player**, você __pode__ se casar agora mesmo!\n"
                "A próxima reinicialização é em **51** min."
            ),
            "Você tem **8** rolls restantes. A próxima reinicialização é em **51** min.",
            "Você pode se casar agora mesmo! A próxima reinicialização é em\n**51** min.",
            "Próximo reset do $daily em **15** min. Você tem **8** rolls restantes.",
            "Você pode se casar agora mesmo! Próximo reset do $dk em **45** min.",
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(mudae_bot.parse_timer_minutes("CLAIM_RESET", text.lower()))

    def test_existing_wordings_keep_working(self):
        cases = (
            (
                "You __can__ claim right now! The next claim reset is in **2h 05** min. "
                "You have **8** rolls left. Next rolls reset in **5** min.",
                125,
            ),
            ("você pode se casar agora mesmo! O próximo reset é em **2h 00** min.", 120),
            ("Vous pouvez vous marier ! Prochain reset dans **30** min.", 30),
            ("Siguiente reclamo en **1h 10** min.", 70),
            ("Você não pode se casar por mais **1h 50** min.", None),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    mudae_bot.parse_timer_minutes("CLAIM_RESET", text.lower()),
                    expected,
                )


class PortugueseClaimResetStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def sleep(_client, _seconds, *args, **kwargs):
            return True

        for patch in (
            mock.patch.object(mudae_bot, "pause_interruptible_sleep", sleep),
            mock.patch.object(mudae_bot.BotLogger, "log"),
            mock.patch.object(mudae_bot, "_tu_interval_coordinator", GlobalIntervalCoordinator()),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot, self.channel = _create_test_client()
        clear_status_dirty(self.bot)
        self.command_channel = _Channel(5678, lambda: self.bot)
        self.bot._fetched_channels[5678] = self.command_channel

    async def _run_status(self, snapshot):
        bot = self.bot

        async def send(content, **kwargs):
            self.command_channel.sent.append(content)
            if content == "$tu":
                bot._tu_response_future.set_result(snapshot)
            return SimpleNamespace(id=len(self.command_channel.sent))

        self.command_channel.send = send
        bot.last_tu_snapshot_complete = False
        bot.last_tu_query_utc = None
        bot._tu_next_allowed_monotonic = 0
        await bot._runtime_check_status(bot, self.channel, "$", proceed_to_rolls=False)

    async def test_check_status_populates_claim_and_roll_resets_separately(self):
        await self._run_status(_pt_tu("2h 51", "51", count=8))
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertTrue(self.bot.claim_right_available)
        self.assertIsNotNone(self.bot.next_claim_reset_at_utc)
        self.assertIsNotNone(self.bot.roll_reset_at_utc)
        claim_minutes = (self.bot.next_claim_reset_at_utc - now).total_seconds() / 60.0
        roll_minutes = (self.bot.roll_reset_at_utc - now).total_seconds() / 60.0
        self.assertAlmostEqual(claim_minutes, 171.0, delta=0.5)
        self.assertAlmostEqual(roll_minutes, 51.0, delta=0.5)

    async def test_check_status_keeps_claim_reset_none_when_only_rolls_reset_is_present(self):
        snapshot = (
            "**Player**, você __pode__ se casar agora mesmo! "
            "Você tem **8** rolls restantes. A próxima reinicialização é em **51** min. "
            "Próximo reset do $daily em **9h 15** min. $rt está pronto! "
            "Power: **100%** Cada botão de kakera consume 40% de seu reaction power. "
            "**1** $dk no estoque. Você pode reagir a um kakera agora."
        )
        await self._run_status(snapshot)
        now = datetime.datetime.now(datetime.timezone.utc)
        self.assertTrue(self.bot.claim_right_available)
        self.assertIsNone(self.bot.next_claim_reset_at_utc)
        self.assertIsNotNone(self.bot.roll_reset_at_utc)
        roll_minutes = (self.bot.roll_reset_at_utc - now).total_seconds() / 60.0
        self.assertAlmostEqual(roll_minutes, 51.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
