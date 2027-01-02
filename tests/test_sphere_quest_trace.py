"""Auto $oq (Sphere Quest) and $ot (Sphere Trace) solvers and board flow."""
from types import SimpleNamespace
import unittest
from unittest import mock

from mudae_core.sphere_runtime import SphereRuntime, sphere_game_kind, sphere_reveal_costs_click
from mudae_core.spheres import (
    choose_quest_position,
    choose_trace_position,
    parse_sphere_game_status,
    parse_trace_rules,
    quest_purple_layouts,
)

# Finished boards reported by a user (row by row).
QUEST_TEXT = (
    "You can click **7** times on the buttons below (2 minutes).\n"
    "**Find 3 purple spheres** (out of 4) to turn the 4th purple into a **red sphere** or more.\n"
    "Colors define the number of neighboring purples (8 tiles around).\n"
    "Blue = 0, teal = 1, green = 2, yellow = 3, orange = 4\n\nMultiplier: **7x**"
)
QUEST_BOARD = [
    "spB", "spG", "spP", "spY", "sp",
    "spT", "spY", "spP", "spY", "spT",
    "spP", "spG", "spT", "spT", "spB",
    "spT", "spT", "spB", "spB", "spB",
    "spB", "spB", "spB", "spB", "spB",
]
TRACE_TEXT = (
    "You can click **4** times on the buttons below (2 minutes).\n"
    "**All colors are free (they don't consume clicks) except for the blue spheres**\n"
    "Identical colors follow one another on the same row or column. For example, there is a line or a "
    "column having ALL the green spheres following one another.\n"
    "Spheres to find: teal = 4, green = 3, yellow = 3, rarer spheres = 2.\n\n"
    "Number of different colors: **6**\nMultiplier: **7x**"
)
TRACE_BOARD = [
    "spG", "spG", "spG", "spT", "spB",
    "spB", "spB", "spB", "spT", "spB",
    "spO", "spB", "spB", "spT", "spL",
    "spO", "spB", "spB", "spT", "spL",
    "spB", "spY", "spY", "spY", "spB",
]


class QuestSolverTests(unittest.TestCase):
    def test_finished_board_has_exactly_one_purple_layout(self):
        layouts = quest_purple_layouts(QUEST_BOARD)
        self.assertEqual(len(layouts), 1)
        self.assertEqual([i for i in range(25) if layouts[0] >> i & 1], [2, 4, 7, 10])

    def test_first_click_follows_the_offline_policy(self):
        # Row 2, column 2 beat the center for the whole-board average.
        self.assertEqual(choose_quest_position(["spU"] * 25, [False] * 25), 6)

    def test_red_sphere_is_clicked_as_soon_as_it_shows(self):
        board = ["spU"] * 25
        disabled = [False] * 25
        for index, name in ((2, "spP"), (7, "spP"), (10, "spP"), (0, "spB")):
            board[index], disabled[index] = name, True
        board[4] = "sp"  # the 4th purple, shown red and still clickable
        self.assertEqual(choose_quest_position(board, disabled), 4)

    def test_quest_policy_averages_near_the_optimum(self):
        values = {"spB": 10, "spT": 20, "spG": 35, "spY": 55, "spO": 90}
        layouts = quest_purple_layouts(["spU"] * 25)[::50]
        total = reds = 0
        for layout in layouts:
            purples = {i for i in range(25) if layout >> i & 1}
            board, disabled = ["spU"] * 25, [False] * 25
            clicks = found = 0
            while clicks < 7:
                position = choose_quest_position(board, disabled)
                disabled[position] = True
                if position in purples:
                    if found == 3:
                        board[position] = "sp"
                        total += 150
                        reds += 1
                        clicks += 1
                    else:
                        board[position] = "spP"
                        total += 5
                    found += 1
                    if found == 3:
                        for other in purples:
                            if not disabled[other]:
                                board[other] = "sp"
                else:
                    count = min(4, sum(1 for other in purples if abs(other // 5 - position // 5) <= 1
                                       and abs(other % 5 - position % 5) <= 1))
                    board[position] = ("spB", "spT", "spG", "spY", "spO")[count]
                    total += values[board[position]]
                    clicks += 1
        self.assertGreaterEqual(total / len(layouts), 345)
        self.assertGreaterEqual(reds / len(layouts), 0.9)

    def test_better_than_red_reward_is_clicked_as_soon_as_it_shows(self):
        # "turn the 4th purple into a red sphere or more": it can also show
        # as a rainbow or white sphere, which must be taken before any clue.
        for reward in ("spL", "spW", "spR"):
            board = ["spU"] * 25
            disabled = [False] * 25
            for index, name in ((2, "spP"), (7, "spP"), (10, "spP"), (0, "spB")):
                board[index], disabled[index] = name, True
            board[4] = reward
            self.assertEqual(choose_quest_position(board, disabled), 4, reward)

    def test_collected_reward_still_counts_as_the_fourth_purple(self):
        layouts = quest_purple_layouts([name if name != "sp" else "spL" for name in QUEST_BOARD])
        self.assertEqual(len(layouts), 1)
        self.assertEqual([i for i in range(25) if layouts[0] >> i & 1], [2, 4, 7, 10])

    def test_certain_purple_is_clicked_next(self):
        board = ["spU"] * 25
        disabled = [False] * 25
        # A corner teal has one purple neighbor and two of its three neighbors are revealed.
        for index, name in ((0, "spT"), (1, "spT"), (5, "spT")):
            board[index], disabled[index] = name, True
        self.assertEqual(choose_quest_position(board, disabled), 6)


class TraceSolverTests(unittest.TestCase):
    def test_rules_are_read_from_the_board_text(self):
        rules = parse_trace_rules(TRACE_TEXT)
        self.assertEqual(rules.lengths, {"spT": 4, "spG": 3, "spY": 3})
        self.assertEqual((rules.rare_length, rules.rare_colors), (2, 2))

    def test_ships_wait_while_extra_chance_keeps_blues_free(self):
        board = ["spU"] * 25
        disabled = [False] * 25
        for index in (3, 8):
            board[index], disabled[index] = "spT", True
        # Two teal cells: extending the line would spend Extra Chance on a
        # ship that stays free to collect later.
        self.assertNotIn(choose_trace_position(board, disabled, parse_trace_rules(TRACE_TEXT)), {13, 18})

    def test_certain_ship_is_collected_once_extra_chance_is_over(self):
        board = list(TRACE_BOARD)
        disabled = [True] * 25
        for index in (18, 9, 14, 19):  # hidden: the teal end, two blues and a light
            board[index], disabled[index] = "spU", False
        board[24], disabled[24] = "spU", False
        # 5+ ships are hit, so blues now cost clicks; 18 must be the teal end.
        self.assertEqual(choose_trace_position(board, disabled, parse_trace_rules(TRACE_TEXT)), 18)

    def test_trace_falls_back_when_layouts_cannot_be_counted(self):
        board = ["spU"] * 25
        board[0] = "spX"  # an emoji the solver does not know
        disabled = [False] * 25
        disabled[0] = True
        position = choose_trace_position(board, disabled, parse_trace_rules(TRACE_TEXT))
        self.assertIsNotNone(position)
        self.assertFalse(disabled[position])


class SphereKindTests(unittest.TestCase):
    def test_board_texts_are_recognised(self):
        self.assertEqual(sphere_game_kind(SimpleNamespace(content=QUEST_TEXT)), "oq")
        self.assertEqual(sphere_game_kind(SimpleNamespace(content=TRACE_TEXT)), "ot")

    def test_click_costs(self):
        self.assertFalse(sphere_reveal_costs_click("oq", "spP"))
        self.assertTrue(sphere_reveal_costs_click("oq", "spY"))
        self.assertFalse(sphere_reveal_costs_click("ot", "spL"))
        self.assertTrue(sphere_reveal_costs_click("ot", "spB"))


class _FakeBoard:
    """A Mudae board that reveals the hidden answer and ends like Mudae does."""

    def __init__(self, client, kind, truth, paid_limit, reward="sp"):
        self.client, self.kind, self.truth, self.paid_limit = client, kind, truth, paid_limit
        self.reward = reward
        self.paid = 0
        self.buttons = [
            SimpleNamespace(index=i, emoji=SimpleNamespace(name="spU"), disabled=False, style=1)
            for i in range(25)
        ]
        self.message = SimpleNamespace(
            id=77, content=QUEST_TEXT if kind == "oq" else TRACE_TEXT,
            components=[SimpleNamespace(children=self.buttons[row * 5:row * 5 + 5]) for row in range(5)],
        )

    def names(self):
        return [button.emoji.name for button in self.buttons]

    hits = 0

    async def click(self, button):
        revealed = self.truth[button.index]
        over = False
        if self.kind == "oq":
            # Purples are free; after the 3rd the last one shows red and costs a click.
            if revealed in {"spP", "sp"}:
                revealed = self.reward if self.names().count("spP") >= 3 else "spP"
            self.paid += revealed != "spP"
            over = self.paid >= self.paid_limit
        elif revealed == "spB":
            # Extra Chance: blues cannot end the board before 5 ship cells are hit.
            if not (self.paid == self.paid_limit - 1 and self.hits < 5):
                self.paid += 1
            over = self.paid >= self.paid_limit and self.hits >= 5
        else:
            self.hits += 1
        button.emoji = SimpleNamespace(name=revealed)
        button.disabled = True
        if self.kind == "oq" and revealed == "spP" and self.names().count("spP") == 3:
            for other in self.buttons:
                if self.truth[other.index] in {"spP", "sp"} and other.emoji.name == "spU":
                    other.emoji = SimpleNamespace(name=self.reward)
        if over or all(other.disabled for other in self.buttons):
            for other in self.buttons:
                other.disabled = True
        self.client._sphere_board_update_events[self.message.id].set()
        return True

    async def fetch_message(self, _message_id):
        return self.message


class _HarvestChestBoard(_FakeBoard):
    """$oh/$oc boards: blue/teal unveil the lowest covered buttons; "H" is the Hidden Ourosphere."""

    def __init__(self, client, kind, truth, visible=()):
        super().__init__(client, kind, truth, 5)
        for index in visible:
            self.buttons[index].emoji = SimpleNamespace(name=truth[index])

    async def click(self, button):
        revealed = self.truth[button.index]
        button.emoji = SimpleNamespace(name="spU" if revealed == "H" else revealed)
        button.disabled = True
        self.paid += revealed != "spP"
        unveils = {"spB": 3, "spT": 1}.get(revealed, 0) if self.kind == "oh" else 0
        for other in self.buttons:
            if unveils and other.emoji.name == "spU" and not other.disabled:
                unveils -= 1
                if self.truth[other.index] != "H":  # it stays covered
                    other.emoji = SimpleNamespace(name=self.truth[other.index])
        if self.paid >= self.paid_limit:
            for other in self.buttons:
                other.disabled = True
        self.client._sphere_board_update_events[self.message.id].set()
        return True


def _runtime(board_factory):
    client = SimpleNamespace(
        is_paused=False, _sphere_board_update_events={}, _sphere_game_bonus_clicks=0,
        oc_reward_priority_order=[], oh_priority_order=[], oh_unknown_explore_clicks=3,
        oc_collect_after_red=True,
    )
    board = board_factory(client)

    async def wait(_seconds):
        return True

    runtime = SphereRuntime(
        client, target_bot_id=1, log=mock.Mock(), send=mock.AsyncMock(return_value=True),
        click=board.click, wait=wait, maintenance_active=lambda: False,
        claim_pending=lambda: False, resolve_channel=mock.AsyncMock(),
        wake_status=lambda: None, ambiguous_error=lambda error: False,
    )
    return runtime, board


class SphereBoardFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_quest_finds_three_purples_within_seven_paid_clicks(self):
        runtime, board = _runtime(lambda client: _FakeBoard(client, "oq", QUEST_BOARD, 7))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oq"))
        self.assertEqual(board.names().count("spP"), 3)
        red = [button for button in board.buttons if button.emoji.name == "sp"]
        self.assertEqual(len(red), 1)
        self.assertLessEqual(board.paid, 7)

    async def test_quest_collects_a_rainbow_fourth_purple(self):
        runtime, board = _runtime(lambda client: _FakeBoard(client, "oq", QUEST_BOARD, 7, reward="spL"))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oq"))
        rainbow = [button for button in board.buttons if button.emoji.name == "spL"]
        self.assertEqual(len(rainbow), 1)
        self.assertTrue(rainbow[0].disabled)
        logged = [call.args[0] for call in runtime._log.call_args_list]
        self.assertIn("$oq: Clicking row 1, column 5 (spL).", logged)

    async def test_click_on_a_board_that_already_ended_is_not_a_failure(self):
        runtime, board = _runtime(lambda client: _FakeBoard(client, "oq", QUEST_BOARD, 7))

        async def finished_elsewhere(_button):
            # The player clicked the last button by hand; Mudae disabled the board.
            for other in board.buttons:
                other.disabled = True
            raise RuntimeError("400 Bad Request (error code: 50035): Invalid Form Body "
                               "In data: [{'code': 'COMPONENT_VALIDATION_FAILED'}]")

        runtime._click = finished_elsewhere
        board.client._sphere_board_update_events = {}
        await runtime.play_sphere_game(board, board.message, "oq")
        levels = [call.args[1] for call in runtime._log.call_args_list]
        self.assertNotIn("WARN", levels)

    async def test_trace_finds_every_colored_sphere_with_four_blue_clicks(self):
        runtime, board = _runtime(lambda client: _FakeBoard(client, "ot", TRACE_BOARD, 4))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "ot"))
        found = [name for name in board.names() if name not in {"spU", "spB"}]
        self.assertEqual(len(found), 14)
        self.assertLessEqual(board.paid, 4)

    async def test_harvest_notices_an_unveil_that_landed_on_the_hidden_ourosphere(self):
        truth = ["spB"] * 20 + ["spT"] * 5
        truth[1] = "H"
        runtime, board = _runtime(
            lambda client: _HarvestChestBoard(client, "oh", truth, visible=range(20, 25)),
        )
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oh"))
        self.assertEqual(board.paid, 5)
        logged = [call.args[0] for call in runtime._log.call_args_list]
        # The opening blue unveils buttons 0-2; button 1 stays covered.
        self.assertIn("$oh: An unveil landed on the Hidden Ourosphere; it is still covered.", logged)

    async def test_chest_finds_red_and_keeps_collecting(self):
        truth = [
            "spG", "spT", "spT", "spO", "sp",
            "spB", "spB", "spB", "spY", "spO",
            "spB", "spB", "spY", "spB", "spG",
            "spB", "spT", "spB", "spB", "spG",
            "spY", "spB", "spB", "spB", "spG",
        ]
        runtime, board = _runtime(lambda client: _HarvestChestBoard(client, "oc", truth))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oc"))
        self.assertEqual(board.paid, 5)
        self.assertIn("sp", board.names())
        self.assertEqual(board.names().count("spO"), 2)

    async def test_enabled_quest_and_trace_stock_is_played(self):
        client = SimpleNamespace(
            _sphere_games_running=False, sphere_game_counts={"oh": 0, "oc": 0, "oq": 7, "ot": 3},
            _sphere_game_retry_after={}, oh_use_individually=False, is_processing_cycle=False,
            auto_oh_enabled=True, auto_oc_enabled=True, auto_oq_enabled=True, auto_ot_enabled=False,
            _deferred_independent_known_work=False,
        )
        runtime = SphereRuntime(
            client, target_bot_id=1, log=mock.Mock(), send=mock.AsyncMock(), click=mock.AsyncMock(),
            wait=mock.AsyncMock(return_value=True), maintenance_active=lambda: False,
            claim_pending=lambda: False, resolve_channel=mock.AsyncMock(),
            wake_status=lambda: None, ambiguous_error=lambda error: False,
        )
        with mock.patch.object(runtime, "run_sphere_game", mock.AsyncMock(return_value=True)) as run:
            await runtime.run_available_sphere_games("channel")
        run.assert_awaited_once_with("channel", "oq", 7)

    async def test_stock_gained_later_is_not_locked_until_the_refill(self):
        # Reported: boards were played at startup, then ignored in later rounds
        # until a restart even though $tu showed new stock.
        client = SimpleNamespace(
            _sphere_games_running=False, sphere_game_counts={},
            _sphere_game_retry_after={}, oh_use_individually=False, is_processing_cycle=False,
            auto_oh_enabled=False, auto_oc_enabled=False, auto_oq_enabled=True, auto_ot_enabled=False,
            _deferred_independent_known_work=False, sphere_game_refill_at_utc=None,
            loop=mock.Mock(),
        )
        runtime = SphereRuntime(
            client, target_bot_id=1, log=mock.Mock(), send=mock.AsyncMock(), click=mock.AsyncMock(),
            wait=mock.AsyncMock(return_value=True), maintenance_active=lambda: False,
            claim_pending=lambda: False, resolve_channel=mock.AsyncMock(),
            wake_status=lambda: None, ambiguous_error=lambda error: False,
        )
        status = SimpleNamespace(available_for=lambda kind: 2 if kind == "oq" else 0,
                                 count_for=lambda kind: 0, refill_minutes=960)
        with mock.patch.object(runtime, "run_sphere_game", mock.AsyncMock(return_value=True)), \
                mock.patch("mudae_core.sphere_runtime.time.monotonic", return_value=1000.0):
            await runtime.run_available_sphere_games("channel", status)
        self.assertLessEqual(client._sphere_game_retry_after["oq"], 1300.0)

    async def stock_round(self, daily_only):
        client = SimpleNamespace(
            _sphere_games_running=False, sphere_game_counts={},
            _sphere_game_retry_after={}, oh_use_individually=False, is_processing_cycle=False,
            auto_oh_enabled=False, auto_oc_enabled=True, auto_oq_enabled=False, auto_ot_enabled=False,
            sphere_games_daily_only=daily_only,
            _deferred_independent_known_work=False, sphere_game_refill_at_utc=None,
            loop=mock.Mock(),
        )
        runtime = SphereRuntime(
            client, target_bot_id=1, log=mock.Mock(), send=mock.AsyncMock(), click=mock.AsyncMock(),
            wait=mock.AsyncMock(return_value=True), maintenance_active=lambda: False,
            claim_pending=lambda: False, resolve_channel=mock.AsyncMock(),
            wake_status=lambda: None, ambiguous_error=lambda error: False,
        )
        status = parse_sphere_game_status(
            "**0** $oh left for today, **2** $oc (+**3** stored), **0** $oq and **0** $ot.\n"
            "8h 11 min before the refill."
        )
        with mock.patch.object(runtime, "run_sphere_game", mock.AsyncMock(return_value=True)) as run:
            await runtime.run_available_sphere_games("channel", status)
        return run

    async def waiting_round(self, line, **settings):
        client = SimpleNamespace(
            _sphere_games_running=False, sphere_game_counts={}, _sphere_game_retry_after={}, oh_use_individually=False,
            is_processing_cycle=False, auto_oh_enabled=False, auto_oc_enabled=True, auto_oq_enabled=True, auto_ot_enabled=False,
            _deferred_independent_known_work=False, sphere_game_refill_at_utc=None, loop=mock.Mock(), **settings)
        log = mock.Mock()
        runtime = SphereRuntime(
            client, target_bot_id=1, log=log, send=mock.AsyncMock(), click=mock.AsyncMock(),
            wait=mock.AsyncMock(return_value=True), maintenance_active=lambda: False,
            claim_pending=lambda: False, resolve_channel=mock.AsyncMock(),
            wake_status=lambda: None, ambiguous_error=lambda error: False,
        )
        with mock.patch.object(runtime, "run_sphere_game", mock.AsyncMock(return_value=True)) as run:
            for _ in range(2):
                await runtime.run_available_sphere_games("channel", parse_sphere_game_status(line))
        return [call.args[1:] for call in run.await_args_list], [call.args[0] for call in log.call_args_list]

    async def test_a_game_waits_until_its_stack_reaches_the_number(self):
        wait = dict(oc_wait_enabled=True, oc_wait_count=20)
        line = "**0** $oh left for today, **2** $oc (+**{}** stored), **3** $oq and **0** $ot.\n8h 11 min before the refill."
        played, said = await self.waiting_round(line.format(17), **wait)
        # Today's 2 do not stack, so they are played. The other game does not wait.
        self.assertEqual(played, [("oc", 2), ("oq", 3)])
        self.assertEqual([text for text in said if "plays at" in text], ["OC: 17 stacked; plays at 20."])
        played, _ = await self.waiting_round(line.format(18), **wait)
        self.assertEqual(played, [("oc", 20), ("oq", 3)])
        # The stored uses are what is saved up, also with «Daily Uses Only».
        played, _ = await self.waiting_round(line.format(28), sphere_games_daily_only=True, **wait)
        self.assertEqual(played, [("oc", 25), ("oc", 5), ("oq", 3)])

    async def test_a_waiting_game_plays_nothing_once_the_uses_of_the_day_are_gone(self):
        line = "**0** $oh left for today, **0** $oc (+**17** stored), **0** $oq and **0** $ot.\n8h 11 min before the refill."
        played, _ = await self.waiting_round(line, oc_wait_enabled=True, oc_wait_count=20)
        self.assertEqual(played, [])

    async def test_no_board_for_many_uses_falls_back_to_ten(self):
        runtime, board = _runtime(lambda client: _HarvestChestBoard(client, "oc", ["spB"] * 25))
        sent = []

        async def send(_channel, content):
            sent.append(content)
            runtime._client._sphere_game_response_future.set_result(None)
            return True

        runtime._send = send
        runtime._resolve_channel = mock.AsyncMock(return_value=board)
        for name, value in dict(_sphere_game_lock=None, mudae_prefix="$", sphere_game_counts={"oc": 25}, oh_use_individually=False).items():
            setattr(runtime._client, name, value)
        for _ in range(2):
            self.assertFalse(await runtime.run_sphere_game(board, "oc", 25))
        self.assertEqual(sent, ["$oc 25", "$oc 10"])

    async def test_stored_uses_are_played_by_default(self):
        run = await self.stock_round(daily_only=False)
        run.assert_awaited_once_with("channel", "oc", 5)

    async def test_daily_uses_only_leaves_the_stored_uses(self):
        # Reported: Auto $oc spent the stored $oc too once the daily uses ran out.
        run = await self.stock_round(daily_only=True)
        run.assert_awaited_once_with("channel", "oc", 2)


if __name__ == "__main__":
    unittest.main()
