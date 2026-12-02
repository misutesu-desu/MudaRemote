import unittest

import mudae_bot

# Two Portuguese $tu replies a user posted in support, unchanged.
PORTUGUESE_TU = (
    (
        "**koyomimagatsukami**, você __pode__ se casar agora mesmo! A próxima reinicialização é em **2h 51** min. "
        "Você tem **0** rolls (+**1** $mk) restantes. A próxima reinicialização é em **51** min. "
        "Próximo reset do $daily em **1h 15** min. Você não pode reagir a um kakera antes **1h 19** min. "
        "Power: **7%** Cada botão de kakera consume 34% de seu reaction power. "
        "Seus Personagens com 10+ chaves consome metade do power (17%) Stock: **38.454**:kakera: "
        "$rt está pronto! **2** $dk no estoque. (Max) Você pode votar novamente em **59** min. **=>** $tuarrange",
        79,
    ),
    (
        "**koyomimagatsukami**, você __pode__ se casar agora mesmo! A próxima reinicialização é em **2h 59** min. "
        "Você tem **0** rolls (+**1** $mk) restantes. A próxima reinicialização é em **59** min. "
        "Próximo reset do $daily em **3h 05** min. Você não pode reagir a um kakera antes **11** min. "
        "Power: **30%** Cada botão de kakera consume 34% de seu reaction power. "
        "Seus Personagens com 10+ chaves consome metade do power (17%) Stock: **129.785**:kakera: "
        "$rt está pronto! O próximo $dk em **3h 04** min. Você pode votar novamente em **7** min. **=>** $tuarrange",
        11,
    ),
)


class KakeraCooldownLocaleTests(unittest.TestCase):
    def reaction_wait(self, text):
        # Same cleanup check_status applies before reading the wait.
        reaction_text = text.lower().replace("*", "").replace("_", "")
        return mudae_bot.parse_timer_minutes("KAKERA_COOLDOWN", reaction_text)

    def test_portuguese_kakera_wait_is_read_from_its_own_line(self):
        # The wait used to come from a later line, e.g. 184 min instead of 11.
        for text, minutes in PORTUGUESE_TU:
            with self.subTest(minutes=minutes):
                self.assertEqual(self.reaction_wait(text), minutes)

    def test_french_and_existing_wordings_are_read(self):
        cases = {
            "Vous ne pouvez pas réagir à un kakera avant **42** min.": 42,
            "You can't react to kakera for **1h 05** min.": 65,
            "No puedes reaccionar a kakera antes de **1h 19** min.": 79,
        }
        for text, minutes in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.reaction_wait(text), minutes)


if __name__ == "__main__":
    unittest.main()
