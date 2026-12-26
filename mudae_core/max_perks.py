"""Maximize characters' perks: spend spheres on ``$oiall name $ name $ …``.

A character has ten perks that cost spheres (perks 1 to 5: six levels each,
perks 6 to 10: one level each); all of them together are 30,000 spheres, and
then the character is finished. ``$mmz%-z=`` lists the characters that
are not finished with what was paid for each, highest first: the upgraded ones,
then all the others, where reading stops;
``$mmz-`` lists those without any upgrade. The third route takes the first
list and then, with the spheres still free, the second.

A run reads the chosen list only as far as the free spheres reach, plans who
gets how much (``plan_spheres``: in the order of the list each character gets
what it is missing, the last one what is left), and sends ONE command:

    account: $mmz%-z=                             (pages turned with its buttons)
    account: $oiall Name One $ Name Two
    bot:     «Do you really want to spend 3,000 <sphere> for Name One? (y/n/yes/no)
              Perks upgraded: [2] (x5) …»
    account: yes     (only when the amount is free and the names are ours; else n)
    bot:     ✅

Mudae decides which levels it buys and silently leaves out a character the
spheres do not reach, so its question, not the plan, says what is spent. A
command whose result is not known is never sent again: the stock counts as
unknown until the next ``$tu`` or game result, and until it has grown.
"""

import random
import re
from dataclasses import dataclass, replace
from typing import List, Optional, Sequence, Tuple

from .harem_list import LIST_MMZ, LIST_MMZ_10, LIST_MMZ_PAID, OWN_LIST, clean_line, list_command
from .perk_upgrade import (
    _EMOJI, _YES_NO, AWAITING_ACK, AWAITING_QUESTION, DAILY_CAP_MAX, MAX_PAGES_PER_UPGRADE, SENDING,
    PerkUpgrader, UpgradeOutcome, _whole, looks_like_refusal, names_problem, normalize_name, parse_not_found,
    split_names, usable_name,
)
from .status import looks_like_tu_status_snapshot
from .totals import NUMBER, SOURCE_UPGRADE, SPHERES, emoji_kind, parse_amount

# The choice «Characters to take» → the lists read for it, in this order. The first two keep the names under
# which older versions stored them.
ROUTE_UPGRADED, ROUTE_NEW, ROUTE_BOTH, ROUTE_10 = "mmz=", "mmz-", "hybrid", "mmz-10"
ROUTES = {
    ROUTE_UPGRADED: (LIST_MMZ_PAID,),
    ROUTE_NEW: (LIST_MMZ,),
    ROUTE_BOTH: (LIST_MMZ_PAID, LIST_MMZ),
    ROUTE_10: (LIST_MMZ_10,),
}
# Instead of a name above, the choice can be a command the player added: «$mmrz- $ Some Series».
OWN_LISTS_MAX = 20
_OWN_COMMAND = re.compile(r"^mm[a-z0-9%=+<>.~-]*$")
_SOMEBODY = re.compile(r"@|\d{15,}")
OWN_LIST_RULE = "must be a $mm list of your own harem that shows spheres, such as $mmz-10 (with z, without i)"


def own_list(text) -> Optional[str]:
    """The command as it is stored («$mmz-10»); None: not a list this can read."""
    if not isinstance(text, str) or "\n" in text or len(text) > 200:
        return None
    word, *more = text.strip().lstrip("$").split() or [""]
    word = word.lower()
    # Spheres are shown with a z; an i shows one character at a time.
    if not _OWN_COMMAND.match(word) or "z" not in word or "i" in word or _SOMEBODY.search(" ".join(more)):
        return None
    return "$" + " ".join([word, *more])


def stored_list(value) -> Optional[str]:
    """A stored choice that is an added command; those keep their «$», the names above have none."""
    return own_list(value) if isinstance(value, str) and value.startswith("$") else None


def lists_of(route) -> Tuple[str, ...]:
    """The lists read for a choice, in their order."""
    return ROUTES.get(route) or (OWN_LIST + route.lstrip("$"),)


MAX_PERKS_DEFAULTS = {
    "auto_max_perks": False,
    "max_perks_min_spheres": 30000,
    "max_perks_list": ROUTE_UPGRADED,
    "max_perks_keep_spheres": 0,
    "max_perks_daily_cap": 3,
}
MAX_PAID = 30_000  # spheres in one finished character
LEVEL_PRICES = (200, 400, 600, 800, 1000, 2000)  # perks 1 to 5, level by level
ONE_LEVEL_PRICE = 1000  # perks 6 to 10 have a single level
LEAST_PRICE = min(LEVEL_PRICES)
SPHERES_MAX = 1_000_000_000
# After a run that left spheres over, the next one waits until the stock has grown by this much.
GROWTH = 1000
STATE_SECTION = "max_perks"
_NOT_ENOUGH_RE = re.compile(r"not enough|n[o']t have (?:enough|that many)|need \S+ more|insuficiente|suficientes?|assez", re.IGNORECASE)


def says_not_enough(text) -> bool:
    return bool(_NOT_ENOUGH_RE.search(str(text or "")))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MaxPerksSettings:
    enabled: bool = False
    min_spheres: int = 30000
    list_kind: str = ROUTE_UPGRADED
    keep: int = 0
    daily_cap: int = 3

    @classmethod
    def from_preset(cls, data):
        data = data or {}

        def number(key, minimum, maximum):
            found = _whole(data.get(key), MAX_PERKS_DEFAULTS[key], minimum, maximum)
            return MAX_PERKS_DEFAULTS[key] if found is None else found

        kind = str(data.get("max_perks_list") or "").strip()
        return cls(
            enabled=bool(data.get("auto_max_perks", False)),
            min_spheres=number("max_perks_min_spheres", LEAST_PRICE, SPHERES_MAX),
            list_kind=kind if kind in ROUTES else stored_list(kind) or ROUTE_UPGRADED,
            keep=number("max_perks_keep_spheres", 0, SPHERES_MAX),
            daily_cap=number("max_perks_daily_cap", 1, DAILY_CAP_MAX),
        )


def validate_max_perks_settings(data):
    data = data or {}
    errors = []
    for key, label, minimum, maximum in (
            ("max_perks_min_spheres", "When spheres reach this amount or more", LEAST_PRICE, SPHERES_MAX),
            ("max_perks_keep_spheres", "Spheres to leave untouched", 0, SPHERES_MAX),
            ("max_perks_daily_cap", "Runs a day", 1, DAILY_CAP_MAX)):
        if _whole(data.get(key, MAX_PERKS_DEFAULTS[key]), MAX_PERKS_DEFAULTS[key], minimum, maximum) is None:
            errors.append("{} must be a whole number from {:,} to {:,}.".format(label, minimum, maximum))
    route = data.get("max_perks_list", ROUTE_UPGRADED)
    if route not in tuple(ROUTES) and not stored_list(route):
        errors.append("Characters to take {}, or one of: {}.".format(OWN_LIST_RULE, ", ".join(ROUTES)))
    return errors


# ---------------------------------------------------------------------------
# Who gets how much
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Share:
    """One character of a command: what was paid before, and what it gets now."""

    name: str
    paid: int
    gets: int = 0

    @property
    def missing(self) -> int:
        return max(0, MAX_PAID - self.paid)

    @property
    def to_go(self) -> int:
        return self.missing - self.gets


def plan_spheres(listed: Sequence[Tuple[str, int]], free, least=LEAST_PRICE) -> Tuple[Share, ...]:
    """Share ``free`` spheres out over (name, paid) in their order: each gets what it is missing, the last what is left."""
    shares: List[Share] = []
    left = max(0, free or 0)
    for name, paid in listed:
        share = Share(name, max(0, paid or 0))
        if not share.missing:
            continue
        if left < least:
            break
        shares.append(replace(share, gets=min(share.missing, left)))
        left -= shares[-1].gets
    return tuple(shares)


def _missing(shares) -> int:
    return sum(share.missing for share in shares)


# ---------------------------------------------------------------------------
# Mudae's question
# ---------------------------------------------------------------------------

_SPEND_RE = re.compile(r"\bspend\s+\**\s*(?P<cost>" + NUMBER + r")\s*\**\s*" + _EMOJI
                       + r"?\s*(?:sp(?:heres?)?\s+)?for\s+(?P<whom>.+)", re.IGNORECASE | re.DOTALL)
_COUNT_RE = re.compile(r"^(?P<count>" + NUMBER + r")\s*characters?\b[\s:(]*", re.IGNORECASE)
_OTHERS_RE = re.compile(r"^(?P<count>\d+)\s*(?:others?|more)(?:\s+characters?)?\W*$")
_BETWEEN_RE = re.compile(r"^(?:[\s,;:&/$+•·()-]+|and\b)")
_PERKS_RE = re.compile(r"perks?\s+upgraded", re.IGNORECASE)
_PERK_LINE_RE = re.compile(r"\[\s*\**\s*(\d{1,2})\s*\**\s*\]\s*(?:\(\s*x\s*(\d{1,4})\s*\))?", re.IGNORECASE)
_DONE_RE = re.compile(r"✅|\b(?:upgraded|maximi[sz]ed|maxed)\b", re.IGNORECASE)
_KAKERA_RE = re.compile(r"\bkakera\b(?!.*\bsphere)", re.IGNORECASE | re.DOTALL)  # not what is spent here
_LED_RE = re.compile(r"^\s*(?:\*\*[^*\n]+\*\*|<@!?\d+>|[^\s,]{1,40})\s*,")  # «Someone, …»


@dataclass(frozen=True)
class SpendQuestion:
    cost: int
    whom: str  # as printed: a name, names, or «2 characters»


def parse_spend_question(text) -> Optional[SpendQuestion]:
    """«Do you really want to spend **3,000** <sphere> for **Some Name**? (y/n/yes/no)»."""
    text = str(text or "")
    end = _YES_NO.search(text)
    found = _SPEND_RE.search(text[:end.start()]) if end else None
    if found is None:
        return None
    emoji = found.group("raw") or found.group("rendered")
    cost = parse_amount(found.group("cost"))
    if cost is None or emoji and emoji_kind(emoji) not in (SPHERES, None):
        return None
    whom = _PERKS_RE.split(found.group("whom"))[0]
    return SpendQuestion(cost, re.sub(r"\s*\?\s*\(?\s*$", "", whom.strip()).strip())


def who_is_meant(whom, names: Sequence[str]) -> Optional[Tuple[Tuple[str, ...], int]]:
    """(the sent names the question prints, how many characters it is about); None: it does not fit what was sent."""
    # (Bold marks go in pairs: a name may end with a star of its own.)
    plain = re.sub(r"\*\*(.+?)\*\*(?!\*)", r" \1 ", str(whom or "").replace("\n", " , "))
    rest = normalize_name(clean_line(plain))
    said = None
    counted = _COUNT_RE.match(rest)
    if counted:
        said, rest = parse_amount(counted.group("count")), rest[counted.end():].rstrip(" ).")
    folded = {name: normalize_name(name) for name in sorted(names, key=len, reverse=True)}
    found: List[str] = []
    while rest:
        name = next((name for name, text in folded.items() if name not in found and rest.startswith(text)
                     and not rest[len(text):len(text) + 1].isalnum()), None)
        between = None if name else _BETWEEN_RE.match(rest)
        others = None if name or between or said is not None or not found else _OTHERS_RE.match(rest)
        if name:
            found.append(name)
            rest = rest[len(folded[name]):]
        elif between:
            rest = rest[between.end():]
        elif others:
            said, rest = len(found) + int(others.group("count")), ""
        else:
            return None
    count = len(found) if said is None else said
    if not 0 < count <= len(names) or len(found) > count or counted and found and len(found) != count:
        return None
    return tuple(name for name in names if name in found), count


def question_problem(question: Optional[SpendQuestion], shares: Sequence[Share]) -> Tuple[Optional[str], Tuple[Share, ...]]:
    """(why the answer must be no or None, the characters it is about); the free spheres are not looked at here."""
    if question is None:
        return "the question was not recognised", ()
    meant = who_is_meant(question.whom, [share.name for share in shares])
    if meant is None:
        return "the question is not about the characters that were sent", ()
    names, count = meant
    asked = tuple(share for share in shares if share.name in names) if len(names) == count else tuple(shares[:count])
    if question.cost <= 0:
        return "the bot asked for no spheres", asked
    # With only a number it could be any of them: the most that so many can take.
    most = _missing(asked) if len(names) == count else sum(sorted((share.missing for share in shares), reverse=True)[:count])
    if question.cost > most:
        return "the bot asked for {:,} spheres, but {} can take only {:,}".format(
            question.cost, "this character" if count == 1 else "these {} characters".format(count), most), asked
    return None, asked


def perk_lines(text) -> Tuple[Tuple[int, int], ...]:
    """«Perks upgraded: [**2**] (x5) …» → ((2, 5),): the perk and how many of its levels."""
    head = _PERKS_RE.search(str(text or ""))
    return tuple((int(perk), int(levels or 1)) for perk, levels in _PERK_LINE_RE.findall(text[head.end():])) if head else ()


def lines_fit(lines, cost, characters) -> bool:
    """Whether these perk lines can cost ``cost`` by the known prices (nothing to check: True).

    The sums that are possible are kept as the bits of one number, one bit for every 200 spheres.
    """
    if not lines or not 0 < characters <= 30:
        return True
    sums = 1
    for perk, levels in lines:
        if not 1 <= perk <= 10 or levels > characters * (len(LEVEL_PRICES) if perk <= 5 else 1):
            return False
        ways = 1 << levels * ONE_LEVEL_PRICE // LEAST_PRICE
        if perk <= 5 and characters == 1:  # levels of one character follow each other
            ways = 0
            for start in range(len(LEVEL_PRICES) - levels + 1):
                ways |= 1 << sum(LEVEL_PRICES[start:start + levels]) // LEAST_PRICE
        elif perk <= 5:
            chosen = [1] + [0] * levels
            for price in LEVEL_PRICES:
                more = [0] * (levels + 1)
                for taken, mask in enumerate(chosen):
                    for copies in range(min(characters, levels - taken) + 1) if mask else ():
                        more[taken + copies] |= mask << copies * price // LEAST_PRICE
                chosen = more
            ways = chosen[levels]
        sums = _all_sums(sums, ways)
    return cost % LEAST_PRICE == 0 and bool(sums >> cost // LEAST_PRICE & 1)


def _all_sums(one, other) -> int:
    found = 0
    while other:
        found |= one * (other & -other)
        other &= other - 1
    return found


# ---------------------------------------------------------------------------
# The upgrader
# ---------------------------------------------------------------------------

@dataclass
class MaxPerksOutcome(UpgradeOutcome):
    """``status`` also knows "waiting": ended before anything was bought, and nothing went wrong."""

    shares: Tuple[Share, ...] = ()
    left: Optional[int] = None  # free spheres after the run


def _stopped(reason, text="") -> MaxPerksOutcome:
    return MaxPerksOutcome("stopped", reason, bot_text=text)


def _waiting(reason) -> MaxPerksOutcome:
    return MaxPerksOutcome("waiting", reason)


class MaxPerksUpgrader(PerkUpgrader):
    """Finishes characters with ``$oiall`` for as long as the free spheres reach."""

    LABEL = "Max perks"
    BUTTON = "Maximize perks now"
    LIST_LABEL = LABEL
    LEAST = LEAST_PRICE
    LEAST_TEXT = "a perk"
    SECTION_RUNS = "max_perks_runs"
    SECTION_EMPTY = "max_perks_empty"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._kind = ROUTE_UPGRADED
        self._open_stock = None  # the stock when «yes» went out, for as long as its result is not known

    # -- what may be spent -----------------------------------------------------
    def _free(self, settings, totals):
        spheres = super()._free(settings, totals)
        return None if spheres is None else max(0, spheres - settings.keep)

    def _held(self, settings, totals):
        return super()._held(settings, totals) + (" ({:,} stay untouched)".format(settings.keep) if settings.keep else "")

    @staticmethod
    def _stock(totals):
        """All spheres of the account, those left untouched too."""
        return totals.spheres

    def _why_not(self, settings, totals, games, busy):
        state = self.store.get(self.key, STATE_SECTION) or {}
        # (What was left when one list was done is no reason to wait with the other.)
        stock, left = self._stock(totals), state.get("left") if state.get("left_list") in (None, settings.list_kind) else None
        if left and stock is not None and stock < left:  # spent elsewhere: it grows from here
            left = stock
            self._keep(left=stock)
        reason = super()._why_not(settings, totals, games, busy)
        if reason is not None:
            return reason
        if left and stock < left + GROWTH:
            return "the last run left the rest over; the next one starts when the stock grows from {:,} to {:,}".format(
                stock, left + GROWTH)
        held, need = self._held(settings, totals), state.get("need")
        if need and held and self._free(settings, totals) < need:
            return "Mudae would take more than is free; the next run starts at {:,} free spheres{}".format(need, held)
        return None

    def _keep(self, **changes):
        state = {**(self.store.get(self.key, STATE_SECTION) or {}), **changes}
        self.store.put(self.key, STATE_SECTION, {key: value for key, value in state.items() if value} or None)

    def settings_changed(self):
        """What is held back or listed may be different now."""
        self._keep(need=None)

    def list_kind(self, settings):
        return settings.list_kind

    def list_shown(self, settings):
        return " and $".join(list_command(kind) for kind in lists_of(settings.list_kind))

    def empty_since(self, settings=None):
        record = self.store.get(self.key, self.SECTION_EMPTY) or {}
        return super().empty_since() if settings is None or record.get("list") == settings.list_kind else None

    def _record_empty(self, reason):
        self.store.put(self.key, self.SECTION_EMPTY,
                       {"at": self._clock().isoformat(), "reason": reason, "list": self._kind})

    # -- the flow --------------------------------------------------------------
    async def _run(self, channel, settings, prefix, totals, games, busy, manual=False):
        self._kind = settings.list_kind
        self._open_stock = None
        try:
            return await self._maximize(channel, settings, prefix, totals, games, busy)
        finally:
            if self._open_stock is not None:
                # «yes» went out and nothing told what came of it: only the next $tu or game result knows.
                totals.set_total(SPHERES, None, SOURCE_UPGRADE)
                self._keep(left=self._open_stock, left_list=None)
                self._open_stock = None

    async def _collect(self, channel, settings, prefix, totals, games, busy) -> Tuple[list, bool, Optional[MaxPerksOutcome]]:
        """[(name, paid)] in the order of the lists as far as the free spheres reach, and whether they were read that far."""
        seen = set(self.not_found_names())
        listed, unsendable, problems = [], [], []
        lines = finished = reach = free = 0
        cut = False  # more pages than one run reads
        for number, kind in enumerate(lists_of(settings.list_kind)):
            if number:
                low, high = self.between_commands
                if not await self._wait(random.uniform(low, high)):
                    return [], False, _waiting("paused or stopping between the lists")
                stop = busy() or games()
                if stop:
                    return [], False, _waiting(stop)
            shown = list_command(kind)
            self.state = "reading $" + shown
            read = await self.reader.open(channel, kind, self._attempt.own_names, prefix=prefix)
            if read.status != "ok":
                problems.append(read.reason or "the ${} list could not be read".format(shown))
                continue
            pages = here = done = chosen = 0
            rest = False  # only characters without any upgrade from here on
            page = read.page
            async for page in self._pages_of(read):
                pages += 1
                for name, paid in zip(page.names, page.paid):
                    if kind == LIST_MMZ_PAID and not paid:
                        rest = True
                        break
                    here += 1
                    if (paid or 0) >= MAX_PAID:
                        done += 1
                        continue
                    folded = normalize_name(name)
                    if folded in seen:
                        continue
                    seen.add(folded)
                    if usable_name(name):
                        listed.append((name, paid or 0))
                        chosen += 1
                        reach += MAX_PAID - (paid or 0)
                    else:
                        unsendable.append(name)
                free = self._free(settings, totals)
                stop = "the sphere stock became unknown" if free is None else busy() or games()
                if stop:
                    return [], False, _waiting(stop)
                if free < LEAST_PRICE:  # taken by something else while the pages were read
                    return [], False, _waiting("the free spheres are used up")
                if rest or reach >= free:
                    break
            early = self.reader.last_error
            if reach < free and not rest:
                if early:
                    problems.append("the ${} list could not be read to a character that is not finished ({})".format(shown, early))
                    self._log("Max perks: stopped turning ${} pages ({}); using the {} name(s) read.".format(
                        shown, early, chosen), "WARN")
                elif page.page < page.pages:
                    cut = True
                    self._log("Max perks: only the first {} of {} pages of ${} are read in one run.".format(
                        MAX_PAGES_PER_UPGRADE, page.pages, shown), "INFO")
            self._log("Max perks: ${} list accepted — {} character(s) on {} page(s), {} finished already, {} to choose from.".format(
                shown, here, pages, done, chosen), "INFO")
            lines, finished = lines + here, finished + done
            if reach >= free:
                break
        if unsendable:
            self._log("Max perks: skipped {}: a name with «$» in it cannot be sent.".format(", ".join(unsendable)[:300]), "WARN")
        far_enough = bool(listed) and reach >= free or not problems and not cut
        if listed:
            return listed, far_enough, None
        if problems:
            return [], False, _stopped(problems[0])
        shown = self.list_shown(settings)
        if not lines:
            reason = "${} lists no {}character".format(shown, "upgraded " if settings.list_kind == ROUTE_UPGRADED else "")
        elif finished == lines:
            reason = "every character on {}${} has its {:,} spheres".format(
                "the first {} pages of ".format(MAX_PAGES_PER_UPGRADE) if cut else "", shown, MAX_PAID)
        else:
            reason = "every other name on ${} was reported not found before or cannot be sent".format(shown)
        return [], far_enough, MaxPerksOutcome("empty", reason)

    async def _maximize(self, channel, settings, prefix, totals, games, busy) -> MaxPerksOutcome:
        listed, far_enough, failed = await self._collect(channel, settings, prefix, totals, games, busy)
        if failed is not None:
            return failed
        plan = plan_spheres(listed, self._free(settings, totals))
        head = "{}oiall ".format(prefix)
        chunks = split_names([share.name for share in plan], head)
        paid = dict(listed)
        self._log("Max perks: {:,} spheres free for {} character(s) in {} command(s).".format(
            self._free(settings, totals) or 0, len(plan), len(chunks)), "INFO")
        got: List[Share] = []
        early = ""
        sent = asked_less = not_found = False
        while chunks:
            if sent:
                low, high = self.between_commands
                if not await self._wait(random.uniform(low, high)):
                    early = "paused or stopping between commands"
                    break
            early = busy() or games() or ""
            free = self._free(settings, totals)
            shares = plan_spheres([(name, paid[name]) for name in chunks.pop(0)], free)
            if early or not shares:
                early = early or "the free spheres are used up"
                break
            sent = True
            result = await self._one_command(channel, head, shares, settings, totals, busy)
            if result.status == "over":
                sure = [share.name for share in shares if not share.to_go]
                held = self._held(settings, totals)
                if held and sure and not asked_less:
                    self._log("Max perks: Mudae would spend {:,}, but only {:,} are free{}; answered n and asking for {} "
                              "character(s) instead of {}.".format(result.cost, free, held, len(sure), len(shares)), "INFO")
                    asked_less, chunks = True, [sure]
                    continue
                if held and not sure:
                    self._keep(need=shares[0].missing)
                    early = "Mudae always uses the whole stock ({:,}) and only {:,} are free{}; the next run starts when " \
                            "{:,} are free, enough to finish {}".format(result.cost, free, held, shares[0].missing, shares[0].name)
                    break
                result = replace(result, status="stopped", reason="the amount {:,} is above the {:,} free spheres; "
                                 "answered n".format(result.cost, free))
            if result.status != "upgraded":
                if got:
                    self._log(self._success(self._done(got, "", settings, totals, used_up=False))[0], "SUCCESS")
                return result
            self._keep(need=None)
            not_found = not_found or bool(result.characters)
            got.extend(result.shares)
            if _missing(result.shares) > result.cost or len(result.shares) < len(shares) - result.characters:
                break  # Mudae went as far as the spheres reach
        if not got:
            return _waiting(early)
        return self._done(got, early, settings, totals, used_up=far_enough and not (early or not_found or chunks))

    def _done(self, got, early, settings, totals, *, used_up) -> MaxPerksOutcome:
        """``used_up``: the run went as far as it could, so what is left waits for more; else the next run goes on with it."""
        left = self._free(settings, totals)
        over = self._stock(totals) if left and used_up else None
        self._keep(left=over, left_list=self._kind if over else None)
        return MaxPerksOutcome("upgraded", early, len(got), sum(share.gets for share in got),
                               tuple(share.name for share in got), shares=tuple(got), left=left)

    async def _one_command(self, channel, head, shares, settings, totals, busy) -> MaxPerksOutcome:
        """Send, check the question, answer, wait for the ✅. "over": it asked for more than is free (answered n).

        ``characters`` of an upgraded outcome counts the names that were not found.
        """
        attempt = self._attempt
        attempt.sent_ids.clear()
        names = [share.name for share in shares]
        problem = names_problem(names)
        if problem is not None:
            return _stopped("not sent: " + problem)
        self.state = SENDING
        stock = self._stock(totals)
        command = await self._send_tracked(channel, head + " $ ".join(names))
        if not command:
            return _stopped("the $oiall command could not be sent")
        command_id = getattr(command, "id", None)
        self._log("Max perks: sent $oiall for {} character(s); waiting for the question.".format(len(names)), "INFO")

        self.state = AWAITING_QUESTION
        missing: List[str] = []
        said, acked, too_few = "", False, ""
        timeout = self.question_timeout
        while True:
            kind, reply = await self._next(timeout)
            if kind == "refused":
                return _stopped("the game bot refused the command (refusal reaction)")
            if kind == "ack":
                acked = True
                continue
            if kind == "timeout":
                if missing:
                    self._remember_not_found(missing)
                    return _stopped("none of the names were found ({}); they are skipped next time".format(
                        ", ".join(missing)[:300]))
                if too_few:
                    self._open_stock = stock
                    return _stopped("the game bot says the spheres are not enough", too_few)
                self._open_stock = stock if acked else None  # done without a question, or something else entirely
                return _stopped("the game bot {} for confirmation in time".format(
                    "reacted to the command but did not ask" if acked else "did not ask"), said)
            text = str(reply.text or "")
            if looks_like_tu_status_snapshot(text):
                continue
            missing.extend(name for name in parse_not_found(text) if name not in missing)
            if _YES_NO.search(text):
                break
            if missing:
                timeout = self.followup_timeout  # the question may still follow
            elif says_not_enough(text):
                # Without a name it may be meant for another player: our question may still follow.
                too_few, timeout = text, self.followup_timeout
            elif looks_like_refusal(text):
                return _stopped("the game bot refused the upgrade", text)
            else:
                said = text
        attempt.question_open = True
        self._remember_not_found(missing)
        skipped = {normalize_name(name) for name in missing}
        found = [share for share in shares if normalize_name(share.name) not in skipped]
        question = parse_spend_question(text)
        problem, meant = question_problem(question, found)
        free = self._free(settings, totals)
        if problem is None and free is None:
            problem = "the sphere stock became unknown"
        if problem is not None:
            await self._answer_no_if_open(channel)
            return _stopped(problem + "; answered n", text)
        if question.cost > free:
            await self._answer_no_if_open(channel)
            return MaxPerksOutcome("over", cost=question.cost, bot_text=text)
        if not lines_fit(perk_lines(text), question.cost, len(meant)):
            self._log("Max perks: «Perks upgraded» does not add up to {:,} by the known prices; the amount counts. "
                      "Bot said: «{}»".format(question.cost, text.strip()[:300]), "WARN")

        def against():
            free = self._free(settings, totals)
            if free is None or question.cost > free:
                return "the amount {:,} is above the free spheres ({})".format(
                    question.cost, "unknown" if free is None else "{:,}".format(free))
            for kind, waiting in self._queued():
                if kind == "reply" and _YES_NO.search(str(waiting.text or "")) and self._addressed_to_self(waiting):
                    return "a second question came up, so it is not sure which one a yes would answer"
            return None

        self._open_stock = stock
        answer, failed = await self._say_yes(channel, "yes", against, busy, text)
        if failed is not None:
            if not attempt.by_hand:
                self._open_stock = None  # nobody said yes
            reason = busy()
            return _waiting("it became busy ({}); answered n".format(reason)) if reason and not attempt.by_hand else failed
        answer_id = getattr(answer, "id", None)

        self.state = AWAITING_ACK
        deadline = self._monotonic() + self.ack_timeout
        said = ""
        while True:
            kind, reply = await self._next(max(0.0, deadline - self._monotonic()))
            done = kind == "ack" and (answer_id is None or reply in (answer_id, command_id))
            if kind == "timeout":
                return _stopped("no ✅ on the command or the yes in time", said)
            if kind == "refused":
                return _stopped("the game bot refused the answer (refusal reaction)")
            if kind == "reply":
                text = str(reply.text or "")
                if looks_like_tu_status_snapshot(text):
                    continue
                if _YES_NO.search(text):
                    attempt.question_open = True
                    await self._answer_no_if_open(channel)
                    return _stopped("another question came after the yes; answered n", text)
                if says_not_enough(text) or looks_like_refusal(text):
                    return _stopped("the game bot refused the upgrade after the yes", text)
                done = bool(_DONE_RE.search(text))
                said = said if done else text
            if done:
                self._open_stock = None
                totals.add(SPHERES, -question.cost, SOURCE_UPGRADE)
                shared = plan_spheres([(share.name, share.paid) for share in meant], question.cost, least=1)
                return MaxPerksOutcome("upgraded", "", len(shares) - len(found), question.cost, shares=shared)

    def _addressed_to_self(self, reply) -> bool:
        if super()._addressed_to_self(reply):
            return True
        text = str(reply.text or "")
        # Mudae also answers without a name: «not enough», or a line that says it is done.
        return reply.reference_id is None and not _LED_RE.match(text) and not looks_like_tu_status_snapshot(text) and (
            says_not_enough(text) and not _KAKERA_RE.search(text) or self.state == AWAITING_ACK and bool(_DONE_RE.search(text)))

    # -- how it ends -------------------------------------------------------------
    def _success(self, outcome) -> Tuple[str, str]:
        finished = [share.name for share in outcome.shares if not share.to_go]
        parts = []
        if finished:
            names = ", ".join(finished)
            parts.append("{} character(s) finished ({})".format(len(finished), names[:600] + "…" * (len(names) > 600)))
        parts.extend("{} got {:,} ({:,} to go)".format(share.name, share.gets, share.to_go)
                     for share in outcome.shares if share.to_go)
        left = "the rest unknown" if outcome.left is None else "{:,} left".format(outcome.left)
        line = "Max perks: spent {:,} spheres: {}; {} ({} today)".format(
            outcome.cost, ", ".join(parts), left, self.upgrades_today())
        if outcome.reason:
            line += " — stopped early: " + outcome.reason
        return line + ".", "Max perks: {} character(s) finished for {:,} spheres; {}.".format(len(finished), outcome.cost, left)

    def _finish(self, outcome):
        if outcome.status == "waiting":
            self.status = "Max perks waits: {}.".format(outcome.reason)
            self._log(self.status, "INFO")
        else:
            super()._finish(outcome)
