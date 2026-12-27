"""Running per-account totals from $tu replies and sphere game results."""

import datetime
import re
import threading
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

KAKERA = "kakera"
SPHERES = "spheres"

SOURCE_TU = "$tu"
SOURCE_GAME = "game result"
SOURCE_GAME_GAINS = "game result (+N lines)"
SOURCE_UPGRADE = "upgrade"
SOURCE_MANUAL = "your own command"

_SEPARATORS = r"[,.\u00a0\u202f ]"
_NUMBER = r"(?:\d{1,3}(?:" + _SEPARATORS + r"\d{3})+(?!\d)|\d+)"
# Public name for other parsers (perk-10 questions, harem lists).
NUMBER = _NUMBER
_STOCK = r"(?:stock|estoque|existencias|reserva)\s*:\s*\**\s*(?P<num>" + _NUMBER + r")\s*\**\s*"
_EMOJI = r"<a?:(?P<raw>[A-Za-z0-9_~]+):\d+>|:(?P<rendered>[A-Za-z0-9_~]+):"
_TU_STOCK_RE = re.compile(
    _STOCK + r"(?:" + _EMOJI + r"|(?P<bare>[A-Za-z][A-Za-z0-9_]*))",
    re.IGNORECASE,
)
_GAME_STOCK_RE = re.compile(r"\(\s*" + _STOCK + r"\)", re.IGNORECASE)
_GAME_GAIN_RE = re.compile(
    # A dark sphere can show its new color and the gain on one line: spD turns into spP (Free) +56
    r"^\s*(?:(?:<a?:\w+:\d+>|:\w+:)\s*turns\s+into\s*)?"
    r"(?:" + _EMOJI + r")\s*(?:\(\s*(?:free|gr[a\u00e1]tis)\s*\)\s*)?"
    r"\+\s*\**\s*(?P<num>" + _NUMBER + r")(?=\s|\*|$)",
    re.IGNORECASE,
)


def parse_amount(raw) -> Optional[int]:
    """Read a whole number with optional bold markup and thousands separators."""
    text = str(raw).strip().strip("*").strip()
    if not re.fullmatch(_NUMBER, text):
        return None
    try:
        return int(re.sub(_SEPARATORS, "", text))
    except ValueError:
        return None


def emoji_kind(name) -> Optional[str]:
    value = str(name or "").strip().strip(":").casefold()
    if value.startswith("kakera"):
        return KAKERA
    if re.fullmatch(r"sp[a-z]?\d?", value) or "sphere" in value:
        return SPHERES
    return None


@dataclass(frozen=True)
class TuTotals:
    kakera: Optional[int] = None
    spheres: Optional[int] = None


def parse_tu_totals(text) -> TuTotals:
    """Classify each stock by its emoji and leave absent or conflicting totals unknown."""
    found = {KAKERA: set(), SPHERES: set()}
    for line in str(text or "").splitlines():
        for match in _TU_STOCK_RE.finditer(line):
            kind = emoji_kind(match.group("raw") or match.group("rendered") or match.group("bare"))
            amount = parse_amount(match.group("num"))
            if kind is not None and amount is not None:
                found[kind].add(amount)

    def single(values):
        return next(iter(values)) if len(values) == 1 else None

    return TuTotals(kakera=single(found[KAKERA]), spheres=single(found[SPHERES]))


@dataclass(frozen=True)
class SphereGameResult:
    gains: Tuple[int, ...] = ()
    stock: Optional[int] = None

    @property
    def is_result(self) -> bool:
        return bool(self.gains) or self.stock is not None


def parse_sphere_game_result(text) -> SphereGameResult:
    """Read sphere gains and the stock reported on the last line."""
    lines = str(text or "").rstrip().splitlines()
    gains = []
    for line in lines:
        match = _GAME_GAIN_RE.match(line)
        if match and emoji_kind(match.group("raw") or match.group("rendered")) == SPHERES:
            amount = parse_amount(match.group("num"))
            if amount is not None:
                gains.append(amount)
    stock = _GAME_STOCK_RE.search(lines[-1]) if lines else None
    return SphereGameResult(gains=tuple(gains), stock=parse_amount(stock.group("num")) if stock else None)


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class AccountTotals:
    """Thread-safe running totals, with timestamps and sources for both stocks."""

    _MAX_TRACKED_GAMES = 50

    def __init__(self, name="", clock=_now):
        self.name = name
        self._clock = clock
        self._lock = threading.Lock()
        self._values = {KAKERA: None, SPHERES: None}
        self._as_of = {KAKERA: None, SPHERES: None}
        self._source = {KAKERA: None, SPHERES: None}
        # Message ID to the number of counted gains and the last final stock.
        self._games: Dict[object, Tuple[int, Optional[int]]] = {}

    @property
    def kakera(self) -> Optional[int]:
        with self._lock:
            return self._values[KAKERA]

    @property
    def spheres(self) -> Optional[int]:
        with self._lock:
            return self._values[SPHERES]

    def at_least(self, kind, amount) -> bool:
        with self._lock:
            value = self._values[kind]
        return value is not None and value >= amount

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            dated = [kind for kind, stamp in self._as_of.items() if stamp is not None]
            latest_kind = max(dated, key=self._as_of.get) if dated else None
            return {
                "kakera": self._values[KAKERA],
                "spheres": self._values[SPHERES],
                "as_of": self._as_of[latest_kind].isoformat() if latest_kind else None,
                "source": self._source[latest_kind] if latest_kind else None,
                "kakera_as_of": self._as_of[KAKERA].isoformat() if self._as_of[KAKERA] else None,
                "kakera_source": self._source[KAKERA],
                "spheres_as_of": self._as_of[SPHERES].isoformat() if self._as_of[SPHERES] else None,
                "spheres_source": self._source[SPHERES],
            }

    def describe(self) -> str:
        def show(value):
            return "unknown" if value is None else "{:,}".format(value)

        with self._lock:
            return "kakera {}, spheres {}".format(show(self._values[KAKERA]), show(self._values[SPHERES]))

    def _set(self, kind, value, source, when=None):
        self._values[kind] = value
        self._as_of[kind] = when or self._clock()
        self._source[kind] = source

    def set_total(self, kind, value, source, when=None):
        with self._lock:
            self._set(kind, value, source, when)

    def add(self, kind, delta, source, when=None) -> Optional[int]:
        """Adjust a known total, clamping it at zero."""
        with self._lock:
            current = self._values[kind]
            if current is None:
                return None
            total = max(0, current + int(delta))
            self._set(kind, total, source, when)
            return total

    def apply_tu(self, text, when=None) -> TuTotals:
        parsed = parse_tu_totals(text)
        with self._lock:
            when = when or self._clock()
            self._set(KAKERA, parsed.kakera, SOURCE_TU, when)
            self._set(SPHERES, parsed.spheres, SOURCE_TU, when)
        return parsed

    def apply_sphere_game_result(self, message_id, text, when=None) -> Optional[int]:
        """Use final stock or count new gain lines, returning the known change."""
        parsed = parse_sphere_game_result(text)
        if not parsed.is_result:
            return None
        with self._lock:
            counted, final_stock = self._games.get(message_id, (0, None))
            before = self._values[SPHERES]
            if parsed.stock is not None:
                if parsed.stock == final_stock:
                    return 0
                self._set(SPHERES, parsed.stock, SOURCE_GAME, when)
                self._remember_game(message_id, len(parsed.gains), parsed.stock)
                return None if before is None else parsed.stock - before
            if final_stock is not None:
                return 0
            fresh = parsed.gains[counted:]
            self._remember_game(message_id, max(counted, len(parsed.gains)), None)
            if not fresh:
                return 0
            if before is None:
                return None
            gain = sum(fresh)
            self._set(SPHERES, before + gain, SOURCE_GAME_GAINS, when)
            return gain

    def _remember_game(self, message_id, counted, final_stock):
        self._games[message_id] = (counted, final_stock)
        while len(self._games) > self._MAX_TRACKED_GAMES:
            self._games.pop(next(iter(self._games)))
