"""The $oc solver (mudae_core.oc_solver) and the smarter $oc play.

Fakes only: no Discord connection is made.
"""

import random
import unittest
from itertools import combinations

from mudae_core import oc_solver as solver
from mudae_core import spheres
from tests.test_sphere_quest_trace import _HarvestChestBoard, _runtime

VALUES = {"sp": 150, "spO": 90, "spY": 55, "spG": 35, "spT": 20, "spB": 10}
# The full board supplied in tests/test_spheres.py (red at row 1, column 5).
SUPPLIED = [
    "spG", "spT", "spT", "spO", "sp",
    "spB", "spB", "spB", "spY", "spO",
    "spB", "spB", "spY", "spB", "spG",
    "spB", "spT", "spB", "spB", "spG",
    "spY", "spB", "spB", "spB", "spG",
]


def layouts(red):
    """Every board Mudae can deal with red at ``red`` (same generator as tests/test_spheres.py)."""
    orth = [c for c in range(25) if c != red and solver.relation(c, red) == "orth"]
    diag = [c for c in range(25) if c != red and solver.relation(c, red) == "diag"]
    line = [c for c in range(25) if c != red and solver.relation(c, red) == "line"]
    other = [c for c in range(25) if c != red and solver.relation(c, red) == "none"]
    for oranges in combinations(orth, 2):
        pool = [c for c in orth if c not in oranges] + line
        for greens in combinations(pool, 4):
            for yellows in combinations(diag, 3):
                board = ["spT"] * 25
                board[red] = "sp"
                for cells, name in ((other, "spB"), (oranges, "spO"), (greens, "spG"), (yellows, "spY")):
                    for cell in cells:
                        board[cell] = name
                yield board


def sample_layouts(red, count, seed=619):
    boards = list(layouts(red))
    return random.Random(seed * 100 + red).sample(boards, min(count, len(boards)))


def play(policy, hidden, clicks=5):
    visible, disabled, total = ["spU"] * 25, [False] * 25, 0
    for step in range(clicks):
        position = policy(visible, disabled, clicks - step)
        assert position is not None and not disabled[position], position
        visible[position], disabled[position] = hidden[position], True
        total += VALUES[hidden[position]]
    return total, any(disabled[i] and hidden[i] == "sp" for i in range(25))


def old_policy(visible, disabled, _clicks):
    """The earlier choice: table, then (after red) the table or reward heuristic, else the clue heuristic."""
    board = [spheres.normalize_sphere_emoji(v) for v in visible]
    reds = [i for i, name in enumerate(board) if name == "sp"]
    for red in reds:
        if not disabled[red]:
            return red
    position = spheres._chest_policy_position(board, disabled)
    if position is not None:
        return position
    if reds:
        return spheres.choose_chest_reward_position(board, disabled, reds[0])
    return spheres._chest_clue_fallback(board, disabled)


def old_heuristic_only(visible, disabled, _clicks):
    board = [spheres.normalize_sphere_emoji(v) for v in visible]
    reds = [i for i, name in enumerate(board) if name == "sp"]
    for red in reds:
        if not disabled[red]:
            return red
    if reds:
        return spheres.choose_chest_reward_position(board, disabled, reds[0])
    return spheres._chest_clue_fallback(board, disabled)


def new_policy(visible, disabled, clicks):
    return spheres.choose_chest_position(visible, disabled, clicks_left=clicks)


def new_solver_only(visible, disabled, clicks):
    return solver.best_click(visible, disabled, clicks)


class RuleTests(unittest.TestCase):
    def test_the_supplied_board_fits_the_rule_and_not_a_distance_ring(self):
        red = SUPPLIED.index("sp")
        for cell, name in enumerate(SUPPLIED):
            if cell != red:
                self.assertIn(name, solver.RELATION_COLOURS[solver.relation(cell, red)], cell)
        # Its diagonal neighbour is yellow and a green sits 2 rows away: not Chebyshev rings.
        self.assertEqual((solver.chebyshev(8, red), SUPPLIED[8]), (1, "spY"))
        self.assertEqual((solver.chebyshev(14, red), SUPPLIED[14]), (2, "spG"))
        self.assertEqual({n: SUPPLIED.count(n) for n in ("spO", "spY", "spG")}, solver.QUOTAS)

    def test_every_generated_board_is_counted_by_the_solver(self):
        empty = solver.analyse(["spU"] * 25)
        self.assertEqual(empty.mode, solver.MODE_EXACT)
        self.assertEqual(len(empty.candidates), 24)
        self.assertNotIn(solver.CENTRE, empty.candidates)
        self.assertAlmostEqual(sum(empty.weights.values()), 1.0)
        for red in (0, 7, 11):
            boards = list(layouts(red))
            share, _ = solver._exact_red(red, {})
            self.assertAlmostEqual(share, 1.0)
            # One cell revealed: the share equals the fraction of boards that agree.
            for cell in (1, 6, 13):
                if cell == red:
                    continue
                for colour in ("spO", "spY", "spG", "spT", "spB"):
                    agree = sum(1 for b in boards if b[cell] == colour) / len(boards)
                    share, _ = solver._exact_red(red, {cell: colour})
                    self.assertAlmostEqual(share, agree, places=9, msg=(red, cell, colour))


class CandidateTests(unittest.TestCase):
    def test_red_always_stays_a_candidate_and_candidates_shrink(self):
        for red in range(25):
            if red == solver.CENTRE:
                continue
            for hidden in sample_layouts(red, 6):
                order = random.Random(red).sample([c for c in range(25) if c != red], 8)
                visible = ["spU"] * 25
                previous = 24
                for cell in order:
                    visible[cell] = hidden[cell]
                    left, mode = solver.candidates_left(visible)
                    self.assertEqual(mode, solver.MODE_EXACT)
                    self.assertIn(red, left)
                    self.assertNotIn(solver.CENTRE, left)
                    self.assertLessEqual(len(left), previous)
                    previous = len(left)

    def test_probabilities_add_up(self):
        visible = ["spU"] * 25
        visible[0], visible[6] = "spB", "spT"
        analysis = solver.analyse(visible)
        self.assertAlmostEqual(sum(analysis.weights.values()), 1.0)
        for cell in (1, 12, 24):
            self.assertAlmostEqual(sum(analysis.outcome(cell).values()), 1.0)

    def test_centre_is_never_the_first_click(self):
        self.assertNotEqual(solver.best_click(["spU"] * 25, [False] * 25), solver.CENTRE)
        self.assertNotEqual(spheres.choose_chest_position(["spU"] * 25, [False] * 25), solver.CENTRE)

    def test_inconsistent_boards_fall_back_and_still_click(self):
        board = ["spU"] * 25
        board[0], board[24] = "spO", "spO"       # two oranges far apart: no exact layout
        disabled = [name != "spU" for name in board]
        analysis = solver.analyse(board)
        self.assertNotEqual(analysis.mode, solver.MODE_EXACT)
        position = solver.best_click(board, disabled)
        self.assertFalse(disabled[position])
        # Contradicting even the ordering rule: every hidden non-centre cell stays possible.
        board = ["spB"] * 25
        board[12] = "spU"
        board[3] = "spU"
        board[0] = "spO"
        disabled = [name != "spU" for name in board]
        analysis = solver.analyse(board)
        self.assertIn(analysis.mode, (solver.MODE_ORDERING, solver.MODE_ANY))
        self.assertIn(solver.best_click(board, disabled), (3, 12))
        # Unknown emoji names and short boards never raise.
        self.assertIsNone(solver.best_click(["x"] * 3, [False] * 3))
        odd = ["spU"] * 25
        odd[5] = "kakera"
        self.assertIsNotNone(solver.best_click(odd, [i == 5 for i in range(25)]))


class AfterRedTests(unittest.TestCase):
    def test_orange_cells_first_then_yellow(self):
        for red in range(25):
            if red == solver.CENTRE:
                continue
            for hidden in sample_layouts(red, 3):
                visible, disabled = ["spU"] * 25, [False] * 25
                visible[red], disabled[red] = "sp", True
                kinds = []
                for _ in range(4):
                    cell = spheres.choose_chest_position(visible, disabled)
                    kinds.append(solver.relation(cell, red))
                    visible[cell], disabled[cell] = hidden[cell], True
                oranges_left = [c for c in range(25) if hidden[c] == "spO" and not disabled[c]]
                # Orthogonal neighbours (the only orange places) come first, then the diagonals (yellow).
                first_diag = kinds.index("diag") if "diag" in kinds else len(kinds)
                self.assertTrue(all(kind == "orth" for kind in kinds[:first_diag]), (red, kinds))
                if first_diag < len(kinds):
                    self.assertEqual(oranges_left, [], (red, kinds))
                self.assertNotIn("none", kinds)
                self.assertEqual(kinds[0], "orth")

    def test_nearest_yellow_ring_first(self):
        visible, disabled = ["spU"] * 25, [False] * 25
        visible[6], disabled[6] = "sp", True
        for cell in (1, 5, 7, 11):
            visible[cell], disabled[cell] = ("spO" if cell in (1, 5) else "spG"), True
        chosen = spheres.choose_chest_position(visible, disabled)
        self.assertEqual(solver.relation(chosen, 6), "diag")
        self.assertEqual(solver.chebyshev(chosen, 6), 1)

    def test_user_order_still_wins(self):
        visible, disabled = ["spU"] * 25, [False] * 25
        visible[6], disabled[6] = "sp", True
        chosen = spheres.choose_chest_position(visible, disabled, reward_priority_order=["spG"])
        self.assertIn(solver.relation(chosen, 6), ("orth", "line"))


class SimulationTests(unittest.TestCase):
    """5-click games over all 24 red positions: the new policy finds red at least as often as the old one."""

    def rates(self, policy, per_red):
        total = found = boards = 0
        for red in range(25):
            if red == solver.CENTRE:
                continue
            for hidden in sample_layouts(red, per_red):
                value, hit = play(policy, hidden)
                total, found, boards = total + value, found + hit, boards + 1
        return found / boards, total / boards, boards

    def test_full_policy_old_vs_new(self):
        old = self.rates(old_policy, 25)
        new = self.rates(new_policy, 25)
        print("\n$oc full policy over {} boards: old red {:.4f} EV {:.1f} | new red {:.4f} EV {:.1f}".format(
            old[2], old[0], old[1], new[0], new[1]))
        self.assertGreaterEqual(new[0], old[0])
        self.assertGreaterEqual(new[1], old[1] - 0.5)

    def test_off_table_fallback_old_vs_new(self):
        # Without the optimal table: the old clue heuristic against the new solver alone.
        old = self.rates(old_heuristic_only, 6)
        new = self.rates(new_solver_only, 6)
        print("\n$oc without the table over {} boards: old red {:.4f} EV {:.1f} | new red {:.4f} EV {:.1f}".format(
            old[2], old[0], old[1], new[0], new[1]))
        self.assertGreaterEqual(new[0], old[0])
        self.assertGreater(new[1], old[1])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_chest_game_logs_one_summary_line_and_candidates(self):
        runtime, board = _runtime(lambda client: _HarvestChestBoard(client, "oc", SUPPLIED))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oc"))
        self.assertEqual(board.paid, 5)
        self.assertIn("sp", board.names())
        calls = runtime._log.call_args_list
        summaries = [c.args[0] for c in calls if c.args[0].startswith("$oc: Chest finished")]
        self.assertEqual(len(summaries), 1)
        self.assertIn("red found", summaries[0])
        self.assertEqual([c.args[1] for c in calls if c.args[0].startswith("$oc: Chest finished")], ["INFO"])
        debug = [c.args[0] for c in calls if c.args[1] == "DEBUG" and "Red still possible" in c.args[0]]
        self.assertEqual(len(debug), 5)

    async def test_off_table_board_is_played_by_the_solver(self):
        # A board already opened by hand on the centre (off the table) still finds red.
        runtime, board = _runtime(lambda client: _HarvestChestBoard(client, "oc", SUPPLIED))
        from types import SimpleNamespace
        board.buttons[12].emoji = SimpleNamespace(name=SUPPLIED[12])
        board.buttons[12].disabled = True
        self.assertIsNone(spheres._chest_policy_position(board.names(), [b.disabled for b in board.buttons]))
        self.assertTrue(await runtime.play_sphere_game(board, board.message, "oc"))
        self.assertIn("sp", board.names())


if __name__ == "__main__":
    unittest.main()
