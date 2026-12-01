import datetime
import re
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_bot
from mudae_core.coordinator import GlobalIntervalCoordinator
from mudae_core.status import clear_status_dirty, looks_like_tu_status_snapshot
from tests.test_kakera_snipe_ownership import _Channel, _create_test_client


class LocalizedTuRegexTests(unittest.TestCase):
    def test_looks_like_tu_status_snapshot_supports_localized_minimal_layouts(self):
        spanish = (
            "**Usuario**, puedes reclamar ahora!\n"
            "Tienes **10** rolls restantes. El siguiente reinicio es en **42** min.\n"
            "Puedes reaccionar a kakera ahora."
        )
        portuguese = (
            "**Usuario**, você pode se casar agora!\n"
            "Você tem **10** rolls restantes. A reinicialização é em **42** min.\n"
            "Você não pode reagir por mais **1h 15** min."
        )
        french = (
            "**Utilisateur**, vous pouvez vous marier maintenant!\n"
            "Vous avez **10** rolls restants. Prochain rolls reset dans **42** min.\n"
            "Vous ne pouvez pas réagir avant **35** min."
        )
        for label, sample in (("es", spanish), ("pt", portuguese), ("fr", french)):
            with self.subTest(lang=label):
                self.assertTrue(looks_like_tu_status_snapshot(sample))

        # Multi-line claim denials without rolls/kakera must still be rejected.
        claim_denial = (
            "**Usuario**, no puedes reclamar hasta dentro de **1h 20** min.\n"
            "El siguiente intervalo comienza en **1h 20** min.\n"
            "Inténtalo más tarde."
        )
        self.assertFalse(looks_like_tu_status_snapshot(claim_denial))

    def test_dk_consumption_matches_en_pt_es_fr_variants(self):
        pattern = mudae_bot.REGEX_PATTERNS["DK_CONSUMPTION"]
        samples = [
            ("each kakera reaction consumes 40%", 40),
            ("each kakera button consumes 35%", 35),
            ("cada reação de kakera consome 45%", 45),
            ("cada botão de kakera consome 40%", 40),
            ("cada reacción de kakera consume 50%", 50),
            ("cada botón de kakera consume 40%", 40),
            ("chaque bouton kakera consomme 40%", 40),
            ("chaque réaction de kakera consomme 45%", 45),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                match = re.search(pattern, text, re.IGNORECASE)
                self.assertIsNotNone(match)
                self.assertEqual(int(match.group(1)), expected)

    def test_kakera_cooldown_matches_portuguese_and_french_verbs(self):
        samples = [
            ("você não pode reagir por mais **2h 15** min.", 135),
            ("vous ne pouvez pas réagir avant **1h 5** min.", 65),
            ("no puedes reaccionar hasta dentro de **40** min.", 40),
            ("you can't react to kakera for **55** min.", 55),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                self.assertEqual(mudae_bot.parse_timer_minutes("KAKERA_COOLDOWN", text), expected)

    def test_p_cooldown_dk_power_and_key_limit_localization(self):
        self.assertEqual(
            mudae_bot.parse_timer_minutes("P_COOLDOWN", "siguiente $p en **1h 30** min."),
            90,
        )
        self.assertEqual(
            mudae_bot.parse_timer_minutes("P_COOLDOWN", "proximo $p em **45** min."),
            45,
        )
        power_match = re.search(mudae_bot.REGEX_PATTERNS["DK_POWER"], "pouvoir: **85%**", re.IGNORECASE)
        self.assertIsNotNone(power_match)
        self.assertEqual(int(power_match.group(1)), 85)
        self.assertIsNotNone(
            re.search(mudae_bot.REGEX_PATTERNS["KEY_LIMIT"], "limite de **100** clés", re.IGNORECASE)
        )


class LocalizedTuRuntimeTests(unittest.IsolatedAsyncioTestCase):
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
        clear_status_dirty(self.bot)

    async def test_portuguese_tu_parses_dk_consumption_and_kakera_cooldown(self):
        bot = self.bot
        bot.rolling_enabled = True
        bot.auto_p_enabled = False
        pt_snapshot = (
            "**Tester**, você pode se casar agora!\n"
            "O próximo reset de casamento é em **1h 40** min.\n"
            "Você tem **10** rolls restantes. A reinicialização é em **40** min.\n"
            "$rt está disponível!\n"
            "Poder: **80%**\n"
            "Cada reação de kakera consome 45%\n"
            "1 $dk disponível\n"
            "Você não pode reagir por mais **1h 20** min."
        )

        async def send(content, **kwargs):
            self.command_channel.sent.append(content)
            if content == "$tu":
                bot._tu_response_future.set_result(pt_snapshot)
            return SimpleNamespace(id=9101, created_at=datetime.datetime.now(datetime.timezone.utc))

        self.command_channel.send = send
        before = datetime.datetime.now(datetime.timezone.utc)
        await bot._runtime_check_status(bot, self.roll_channel, "$", proceed_to_rolls=False)

        self.assertEqual(bot.dk_consumption, 45)
        self.assertFalse(bot.kakera_react_available)
        self.assertIsNotNone(bot.kakera_react_cooldown_until_utc)
        cooldown_minutes = (bot.kakera_react_cooldown_until_utc - before).total_seconds() / 60.0
        self.assertGreater(cooldown_minutes, 75.0)
        self.assertLess(cooldown_minutes, 85.0)
        kakerainfo_warnings = [
            call.args[0]
            for call in mudae_bot.BotLogger.log.call_args_list
            if call.args and "kakerainfo" in str(call.args[0])
        ]
        self.assertEqual(kakerainfo_warnings, [])


if __name__ == "__main__":
    unittest.main()
