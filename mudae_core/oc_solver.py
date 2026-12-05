"""$oc (Sphere Chest) solver: which cells can hold the red sphere, and where to click next.

Pure: no Discord, no I/O. Cells are indexed 0..24 row by row (0 = top-left).

The colour rule is data (``RELATION_COLOURS`` and ``QUOTAS``), taken from what
the repo already knows (mudae_core/spheres.py and the supplied board in
tests/test_spheres.py): the colour of a cell tells its LINE relation to the
red, not a distance ring.

* orange - orthogonally next to the red (exactly 2 of those neighbours);
* yellow - on one of the red's diagonals (exactly 3 cells);
* green  - in the red's row or column (exactly 4, leftover orthogonal
  neighbours included);
* teal   - the remaining row/column/diagonal cells;
* blue   - every other cell;
* the red is never in the centre cell (24 possible places).

Each red position is equally likely and every colouring it allows is equally
likely; ``analyse`` weighs each red position by the share of its colourings
that agree with what is revealed (exact: at most 24 red positions, at most 6
orange pairs each, closed-form counts for the rest).

If the revealed colours fit no layout (an unexpected board), the solver relaxes
step by step and never raises: first the quotas are dropped (relations only),
then only the ordering is kept (a higher colour is never farther from the red
than a lower one, Chebyshev distance), and at last every unrevealed non-centre
cell stays possible.
"""

from functools import lru_cache
from itertools import combinations
from math import comb

SIZE = 5
CELLS = SIZE * SIZE
CENTRE = CELLS // 2
RED = "sp"
UNKNOWN = "spU"
COLOURS = ("spB", "spT", "spG", "spY", "spO")          # low -> high
RANK = {name: index for index, name in enumerate(COLOURS + (RED,))}
VALUES = {RED: 150.0, "spO": 90.0, "spY": 55.0, "spG": 35.0, "spT": 20.0, "spB": 10.0}
DEFAULT_AFTER_RED = ("spO", "spY", "spG", "spT", "spB")

# Relation of a cell to the red -> colours it may show.
RELATION_COLOURS = {
    "orth": frozenset({"spO", "spG", "spT"}),
    "diag": frozenset({"spY", "spT"}),
    "line": frozenset({"spG", "spT"}),
    "none": frozenset({"spB"}),
}
QUOTAS = {"spO": 2, "spY": 3, "spG": 4}

MODE_EXACT = "exact"
MODE_RELATIONS = "relations"
MODE_ORDERING = "ordering"
MODE_ANY = "any"


def normalize(name):
    name = str(getattr(name, "name", name) or "")
    if name.startswith("sp") and name.endswith("2"):
        name = name[:-1]
    if name == "spR":
        return RED
    return name


def coordinates(index):
    return divmod(index, SIZE)


@lru_cache(maxsize=None)
def relation(cell, red):
    (row, column), (red_row, red_column) = coordinates(cell), coordinates(red)
    row_delta, column_delta = abs(row - red_row), abs(column - red_column)
    if row_delta + column_delta == 1:
        return "orth"
    if row_delta == column_delta:
        return "diag"
    if row_delta == 0 or column_delta == 0:
        return "line"
    return "none"


def chebyshev(cell, red):
    (row, column), (red_row, red_column) = coordinates(cell), coordinates(red)
    return max(abs(row - red_row), abs(column - red_column))


@lru_cache(maxsize=None)
def _groups(red):
    groups = {"orth": [], "diag": [], "line": [], "none": []}
    for cell in range(CELLS):
        if cell != red:
            groups[relation(cell, red)].append(cell)
    return {key: tuple(value) for key, value in groups.items()}


class Analysis:
    """What the revealed cells say: ``weights`` {red: probability}, per-cell colour odds, the mode used."""

    def __init__(self, weights, colour_odds, mode):
        self.weights = weights
        self.colour_odds = colour_odds  # {red: {cell: {colour: p}}} for unrevealed cells
        self.mode = mode

    @property
    def candidates(self):
        return tuple(sorted(red for red, weight in self.weights.items() if weight > 0))

    def red_probability(self, cell):
        return self.weights.get(cell, 0.0)

    def outcome(self, cell):
        """``{colour or RED: p}`` of clicking ``cell``."""
        out = {}
        for red, weight in self.weights.items():
            if weight <= 0:
                continue
            if red == cell:
                out[RED] = out.get(RED, 0.0) + weight
                continue
            for colour, p in self.colour_odds[red].get(cell, {}).items():
                out[colour] = out.get(colour, 0.0) + weight * p
        return out


def _revealed(board):
    return {index: name for index, name in enumerate(board) if name in RANK}


def _exact_red(red, revealed):
    """(share of red's colourings that fit, {cell: {colour: p}}) under the full rule with quotas."""
    groups = _groups(red)
    for cell, colour in revealed.items():
        if colour == RED or colour not in RELATION_COLOURS[relation(cell, red)]:
            return 0.0, {}
    orth, diag, line = groups["orth"], groups["diag"], groups["line"]
    shown = {cell: revealed.get(cell) for cell in range(CELLS)}
    must_orange = [c for c in orth if shown[c] == "spO"]
    no_orange = {c for c in orth if shown[c] in ("spG", "spT")}
    greens_shown = sum(1 for c in orth + line if shown[c] == "spG")
    yellows_shown = sum(1 for c in diag if shown[c] == "spY")
    free_diag = [c for c in diag if shown[c] is None]
    yellow_left = QUOTAS["spY"] - yellows_shown
    if yellow_left < 0 or yellow_left > len(free_diag):
        return 0.0, {}
    yellow_ways = comb(len(free_diag), yellow_left)
    green_left = QUOTAS["spG"] - greens_shown
    total_all = 0
    fits = 0.0
    orange_weight = {c: 0.0 for c in orth}
    green_weight = {c: 0.0 for c in orth + line}
    for oranges in combinations(orth, QUOTAS["spO"]):
        pool_all = [c for c in orth if c not in oranges] + list(line)
        total_all += comb(len(pool_all), QUOTAS["spG"])
        if any(c not in oranges for c in must_orange) or any(c in no_orange for c in oranges):
            continue
        free_pool = [c for c in pool_all if shown[c] is None]
        if green_left < 0 or green_left > len(free_pool):
            continue
        ways = comb(len(free_pool), green_left)
        if not ways:
            continue
        fits += ways
        for c in oranges:
            orange_weight[c] += ways
        for c in free_pool:
            green_weight[c] += ways * green_left / len(free_pool)
    total_all *= comb(len(diag), QUOTAS["spY"])
    if fits <= 0 or total_all <= 0:
        return 0.0, {}
    odds = {}
    for cell in range(CELLS):
        if cell == red or shown[cell] is not None:
            continue
        kind = relation(cell, red)
        if kind == "none":
            odds[cell] = {"spB": 1.0}
        elif kind == "diag":
            p = yellow_left / len(free_diag) if free_diag else 0.0
            odds[cell] = {"spY": p, "spT": 1.0 - p}
        else:
            p_orange = orange_weight.get(cell, 0.0) / fits
            p_green = green_weight.get(cell, 0.0) / fits
            odds[cell] = {"spO": p_orange, "spG": p_green, "spT": max(0.0, 1.0 - p_orange - p_green)}
    return (fits * yellow_ways) / total_all, odds


def _relations_red(red, revealed):
    for cell, colour in revealed.items():
        if colour == RED or colour not in RELATION_COLOURS[relation(cell, red)]:
            return 0.0, {}
    odds = {}
    for cell in range(CELLS):
        if cell != red and cell not in revealed:
            allowed = sorted(RELATION_COLOURS[relation(cell, red)])
            odds[cell] = {colour: 1.0 / len(allowed) for colour in allowed}
    return 1.0, odds


def _ordering_red(red, revealed):
    """Weakest rule: a higher colour is never farther from the red than a lower one."""
    items = [(cell, colour) for cell, colour in revealed.items() if colour in COLOURS]
    if any(colour == RED for colour in revealed.values()):
        return 0.0, {}
    for (a, colour_a), (b, colour_b) in combinations(items, 2):
        if RANK[colour_a] > RANK[colour_b] and chebyshev(a, red) > chebyshev(b, red):
            return 0.0, {}
        if RANK[colour_b] > RANK[colour_a] and chebyshev(b, red) > chebyshev(a, red):
            return 0.0, {}
    odds = {cell: {colour: 1.0 / len(COLOURS) for colour in COLOURS}
            for cell in range(CELLS) if cell != red and cell not in revealed}
    return 1.0, odds


def analyse(board):
    """Red candidates and odds for a 25-cell board of emoji names (``spU`` = hidden)."""
    board = [normalize(name) for name in board]
    if len(board) != CELLS:
        board = (board + [UNKNOWN] * CELLS)[:CELLS]
    revealed = _revealed(board)
    reds = [cell for cell, colour in revealed.items() if colour == RED]
    if reds:
        red = reds[0]
        share, odds = _exact_red(red, {c: v for c, v in revealed.items() if c != red})
        mode = MODE_EXACT
        if share <= 0:
            share, odds = _relations_red(red, {c: v for c, v in revealed.items() if c != red})
            mode = MODE_RELATIONS
        if share <= 0:
            odds = {cell: {colour: 1.0 / len(COLOURS) for colour in COLOURS}
                    for cell in range(CELLS) if cell != red and cell not in revealed}
            mode = MODE_ANY
        return Analysis({red: 1.0}, {red: odds}, mode)
    places = [cell for cell in range(CELLS) if cell != CENTRE and board[cell] == UNKNOWN]
    for mode, rule in ((MODE_EXACT, _exact_red), (MODE_RELATIONS, _relations_red), (MODE_ORDERING, _ordering_red)):
        weights, odds = {}, {}
        for red in places:
            share, red_odds = rule(red, revealed)
            if share > 0:
                weights[red], odds[red] = share, red_odds
        total = sum(weights.values())
        if total > 0:
            return Analysis({red: w / total for red, w in weights.items()}, odds, mode)
    # Nothing fits at all: every hidden non-centre cell stays possible.
    uniform = {cell: {colour: 1.0 / len(COLOURS) for colour in COLOURS}
               for cell in range(CELLS) if board[cell] == UNKNOWN}
    places = places or [cell for cell in range(CELLS) if board[cell] == UNKNOWN]
    return Analysis({red: 1.0 / len(places) for red in places} if places else {},
                    {red: uniform for red in places}, MODE_ANY)


def _expected_value(odds):
    return sum(VALUES.get(colour, 0.0) * p for colour, p in odds.items())


def _after_red_value(analysis, clickable, clicks):
    """Expected spheres of ``clicks`` further clicks once the red is known (best cells first)."""
    if clicks <= 0 or not analysis.weights:
        return 0.0
    red = next(iter(analysis.weights))
    values = sorted((_expected_value(analysis.colour_odds[red].get(cell, {})) for cell in clickable if cell != red),
                    reverse=True)
    return sum(values[:clicks])


def _leaf(analysis, clickable, clicks):
    """Estimate of ``clicks`` more clicks without further search: try the likeliest red cells in turn."""
    if clicks <= 0:
        return 0.0
    if len(analysis.weights) == 1 and next(iter(analysis.weights)) not in clickable:
        return _after_red_value(analysis, clickable, clicks)
    ranked = sorted(clickable, key=lambda cell: -analysis.red_probability(cell))
    value, found = 0.0, 0.0
    for step, cell in enumerate(ranked[:clicks]):
        outcome = analysis.outcome(cell)
        p_red = outcome.get(RED, 0.0)
        others = sum(VALUES.get(colour, 0.0) * p for colour, p in outcome.items() if colour != RED)
        # A red found at this step leaves (clicks - step - 1) clicks for orange and yellow (~70 each).
        value += p_red * (VALUES[RED] + 70.0 * (clicks - step - 1)) + others * (1.0 - found)
        found = min(1.0, found + p_red)
    return value


def _apply(board, cell, colour):
    out = list(board)
    out[cell] = colour
    return out


def click_values(board, clickable, clicks_left):
    """``{cell: expected spheres of clicking it now and playing on}`` (one exact step + leaf estimate)."""
    board = [normalize(name) for name in board]
    analysis = analyse(board)
    values = {}
    for cell in clickable:
        total = 0.0
        for colour, p in analysis.outcome(cell).items():
            if p <= 0:
                continue
            after = _apply(board, cell, colour)
            rest = [c for c in clickable if c != cell]
            if colour == RED:
                future = _after_red_value(analyse(after), rest, clicks_left - 1)
            else:
                future = _leaf(analyse(after), rest, clicks_left - 1)
            total += p * (VALUES.get(colour, 0.0) + future)
        if not analysis.outcome(cell):
            total = 0.0
        values[cell] = total
    return values, analysis


def best_click(emojis, disabled, clicks_left=5, priority_order=None):
    """The next cell to click (an enabled cell), or None when none is enabled. Never raises on odd boards."""
    board = [normalize(name) for name in emojis]
    blocked = [bool(value) for value in disabled]
    if len(board) != CELLS or len(blocked) != CELLS:
        return None
    clickable = [cell for cell in range(CELLS) if not blocked[cell]]
    if not clickable:
        return None
    reds = [cell for cell, name in enumerate(board) if name == RED]
    for red in reds:
        if not blocked[red]:
            return red
    if reds:
        return after_red_click(board, blocked, reds[0], priority_order)
    hidden = [cell for cell in clickable if board[cell] == UNKNOWN]
    if not hidden:
        return clickable[0]
    values, analysis = click_values(board, hidden, max(1, int(clicks_left or 1)))
    return max(hidden, key=lambda cell: (round(values[cell], 6), analysis.red_probability(cell),
                                          cell != CENTRE, -cell))


def after_red_click(emojis, disabled, red, priority_order=None):
    """Once red is found: the player's order (default orange, yellow, green, teal, blue), nearest ring first."""
    board = [normalize(name) for name in emojis]
    blocked = [bool(value) for value in disabled]
    clickable = [cell for cell in range(CELLS) if not blocked[cell] and cell != red]
    if not clickable:
        return None
    order = tuple(normalize(name) for name in (priority_order or ()) if str(name or "").strip()) or DEFAULT_AFTER_RED
    analysis = analyse(_apply(board, red, RED)) if board[red] != RED else analyse(board)
    odds = analysis.colour_odds.get(red, {})

    def chances(cell):
        if board[cell] != UNKNOWN:
            known = {board[cell]: 1.0}
        else:
            known = odds.get(cell, {})
        return known

    def key(cell):
        found = chances(cell)
        return tuple(found.get(target, 0.0) for target in order) + (
            _expected_value(found), -chebyshev(cell, red), -cell)

    return max(clickable, key=key)


def candidates_left(emojis):
    """Red positions still possible (for the DEBUG line after each click) and the rule mode used."""
    analysis = analyse(emojis)
    return analysis.candidates, analysis.mode


__all__ = [
    "analyse", "best_click", "after_red_click", "candidates_left", "click_values", "relation", "chebyshev",
    "RELATION_COLOURS", "QUOTAS", "VALUES", "DEFAULT_AFTER_RED", "CENTRE", "RED", "UNKNOWN",
    "MODE_EXACT", "MODE_RELATIONS", "MODE_ORDERING", "MODE_ANY",
]
