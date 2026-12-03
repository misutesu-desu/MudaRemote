"""Main and alts of one profile claim each other's good rolls.

``main_claims_alt_rolls``: when an alt (an extra token of a profile) rolls a
character, the main of the same profile may claim it instead, judged with the
MAIN's own claim rules and live claim state, as if the main had rolled it.
Off by default.

One decision point: the alt opens an offer on the process-wide
``AltRollBoard`` and waits; only the main may move it from ``pending`` to
``taking`` (it then clicks), and only the alt may move it to ``gave_up`` (on
timeout). Both moves happen under one lock, so at most one of the two ever
clicks the card. Once the main committed, the alt never claims that card.

Sub-option ``main_claims_alt_rolls_mode``:
- "when the alt would not claim": the main only takes what the alt was going
  to pass on or cannot claim;
- "prefer the main": the main takes anything good for it;
- "smart" (the default): whoever can claim takes it, whoever rolled
  it. Any roll of any account of the profile that is good for ANY account's
  own rules goes to exactly one account with a claim (``smart_ranking``): the
  accounts it is good for first (the main, then the roller, then the alts in
  order), then the others with a claim, so the roll is not lost. In this mode
  ``main_claims_alt_rolls`` and ``alts_claim_main_rolls`` both count as on
  when either is on.

Mirror, ``alts_claim_main_rolls`` (off by default): a good roll of the MAIN
that the main will not or cannot claim goes to ONE alt, the first in list
order whose claim and state allow it (``AltRollBoard.offer_in_turn``, the same
board and judge with the roles swapped). A roll is offered once, so the two
options together never ping-pong. A roll nobody could take for a passing
reason (busy, no answer in time) is offered again while its claim window is
open, and a better roll of the same batch is always offered before a worse
one (``OpenRolls``).

Every mode, either switch on: a good roll that neither the roller nor the
main takes goes to another alt with a claim (alt to alt), so it is not lost;
the two older modes keep their meaning for the roller and the main. Every
free claim of the profile comes before any $rt; an account without a claim
may spend its OWN $rt on a roll of the profile only by its own $rt settings
("Use $rt Automatically", the $rt minimum, and "$rt only on own rolls" off
for another account's roll). One account acts per roll (the board), and a
good roll nobody can take logs one line.

A card wished by any account of the profile, whoever rolled it, is decided
the same way (``wish_ranking``): the wisher with a free claim, the wisher
with its own $rt, any other account with a free claim, then any other
account whose $rt rules allow; a click that does not land lets the next
account try inside the claim window. Another player's roll that two or more
accounts may snipe is shared the same way (``snipe_ranking``).

``ClaimCoordinator`` still owns every click; this board only
decides which account of the profile may try. Pure logic (no Discord);
``mudae_bot.py`` wires it.
"""

from collections import OrderedDict
import threading
import time

# One claim window and one closed-window line for the whole bot (panic window, best roll, alt claims).
from .claiming import CLAIM_WINDOW_SECONDS, window_closed_line

SETTING = "main_claims_alt_rolls"
MODE_SETTING = "main_claims_alt_rolls_mode"
# The mirror: an alt claims a good roll of the main that the main will not or
# cannot claim (the main always has priority on its own rolls). No mode.
MIRROR_SETTING = "alts_claim_main_rolls"
# The main does not hand off a roll it keeps for its coming claim reset.
KEEP_FOR_RESET_SECONDS = 20.0
MODE_WHEN_ALT_PASSES = "when the alt would not claim"
MODE_PREFER_MAIN = "prefer the main"
MODE_SMART = "smart"
MODES = (MODE_WHEN_ALT_PASSES, MODE_PREFER_MAIN, MODE_SMART)
DEFAULT_MODE = MODE_SMART
MODE_CHOICES = {
    MODE_WHEN_ALT_PASSES: "When the alt would not claim (the alt keeps its own good rolls; another alt takes what nobody else can)",
    MODE_PREFER_MAIN: "Prefer the main (the main takes anything good for it; alts keep their claims; another alt takes what nobody else can)",
    MODE_SMART: "Smart (whoever can claim takes it, whoever rolled it)",
}

# How long the alt waits for the main's decision, then for the click result.
DECISION_WAIT_SECONDS = 4.0
RESULT_WAIT_EXTRA_SECONDS = 30.0
# How long the main looks for its own copy of the roll message.
MESSAGE_LOOKUP_SECONDS = 1.5
# Mudae accepts a claim for CLAIM_WINDOW_SECONDS (claiming) after a roll; no
# click is started in the last few seconds of it.
CLAIM_SAFETY_MARGIN_SECONDS = 6

PENDING = "pending"
TAKING = "taking"
CLAIMED = "claimed"     # the main sent its claim click / reaction
FAILED = "failed"       # the main committed but could not send a claim
PASSED = "passed"       # the main does not want it or cannot claim it
GAVE_UP = "gave_up"     # the alt stopped waiting before the main committed

ALT_MAY_CLAIM = frozenset((PASSED, FAILED, GAVE_UP))
TERMINAL = frozenset((CLAIMED, FAILED, PASSED, GAVE_UP))


def normalize_mode(value):
    text = str(value or "").strip().lower().replace("_", " ")
    if text in ("prefer the main", "prefer main"):
        return MODE_PREFER_MAIN
    if text == MODE_WHEN_ALT_PASSES:
        return MODE_WHEN_ALT_PASSES
    return DEFAULT_MODE


def validate_alt_roll_claim_settings(data):
    value = (data or {}).get(MODE_SETTING, DEFAULT_MODE)
    text = str(value or "").strip().lower().replace("_", " ")
    if text and text not in MODES and text != "prefer main":
        return ["Main claims good rolls made by its alts: the mode must be {}, {} or {}.".format(*MODES)]
    return []


def is_smart(mode):
    return normalize_mode(mode) == MODE_SMART


def smart_on(mode, main_claims_alt_rolls, alts_claim_main_rolls):
    """Smart mode decides when either direction switch is on (both then count as on)."""
    return is_smart(mode) and bool(main_claims_alt_rolls or alts_claim_main_rolls)


def main_should_be_asked(mode, alt_would_claim):
    """Does the alt offer this roll to its main at all? (Old modes; smart uses ``smart_ranking``.)"""
    if normalize_mode(mode) in (MODE_PREFER_MAIN, MODE_SMART):
        return True
    return not alt_would_claim


def smart_ranking(*, roller, order, good, can_claim, main_key=None, restore_only=()):
    """Smart mode: the accounts that may claim one roll, best first ([] = nobody).

    ``roller`` rolled it; ``order`` = every account of the profile, the main
    first then the alts in Account Tokens order; ``good[key]`` = the roll is
    good under that account's OWN rules; ``can_claim[key]`` = that account has
    a claim now (or its own $rt rules would use $rt); ``restore_only`` = the
    accounts of ``can_claim`` that could take it only with $rt. Only one
    account ever claims: the first that commits on the board, asked in this
    order.

    1. an account without a claim (or usable $rt) is never chosen; nothing
       when the roll is good for nobody;
    2. every account with a free claim comes before every account that would
       need $rt (no $rt is spent while a claim of the profile is free);
    3. inside each of those: the accounts it is good for first, then the
       others (so a good roll is not lost);
    4. inside each group: the main, then the roller, then the alts in order.
    """
    keys = list(dict.fromkeys(list(order or ()) + ([roller] if roller is not None else [])))
    good = good or {}
    can_claim = can_claim or {}
    restore_only = set(restore_only or ())
    if not any(good.get(key) for key in keys):
        return []
    main = main_key if main_key is not None else (keys[0] if keys else None)

    def rank(key):
        return (0 if key == main else 1 if key == roller else 2, keys.index(key))

    ranked = []
    for needs_rt in (False, True):
        candidates = [key for key in keys if can_claim.get(key) and (key in restore_only) == needs_rt]
        ranked += sorted((key for key in candidates if good.get(key)), key=rank)
        ranked += sorted((key for key in candidates if not good.get(key)), key=rank)
    return ranked


# ---------------------------------------------------------------------------
# Any account of the profile claims any good roll; one $rt at most
# ---------------------------------------------------------------------------
CLAIM = "claim"
RESTORE = "rt"


def handoff_restore_blocker(*, rt_available, auto_rt_enabled, rt_only_self_rolls, own_roll=False,
                            kakera=None, restore_min_kakera=0, own_wish=False, restore_for_wishlist=False,
                            rt_in_flight=False):
    """Why an account without a claim may NOT spend its own $rt on a roll of
    the profile handed to it, or None when it may.

    Only that account's own $rt settings decide: "Use $rt Automatically"
    (``auto_rt_enabled``), "$rt only on own rolls" (``rt_only_self_rolls``:
    never for another account's roll), the $rt minimum
    (``restore_min_kakera``) and "$rt ignores the minimum for wishes".
    ``kakera=None``: value not known yet (a quick look before the roll is
    judged): the value is not checked.
    """
    if not rt_available:
        return "has no claim and no $rt now"
    if not auto_rt_enabled:
        return "has no claim; Use $rt Automatically is off"
    if rt_only_self_rolls and not own_roll:
        return "has no claim; $rt only on own rolls keeps its $rt for its own rolls"
    if rt_in_flight:
        return "has no claim; its $rt is already being sent"
    if kakera is not None and not (own_wish and restore_for_wishlist):
        minimum = max(0, _int(restore_min_kakera))
        if _int(kakera) < minimum:
            return "has no claim; {} ka is below its $rt minimum ({} ka)".format(_int(kakera), minimum)
    return None


def claim_kind(*, claim_available, restore_blocker=None):
    """``(kind, reason)`` of one account for one roll: ``CLAIM`` (a free
    claim), ``RESTORE`` (only its $rt, allowed by its own rules) or None."""
    if claim_available:
        return CLAIM, None
    if restore_blocker is None:
        return RESTORE, None
    return None, restore_blocker


def claims_first(keys, kinds):
    """``keys`` (already in asking order) with every free claim before every $rt (stable)."""
    keys = list(keys or ())
    kinds = kinds or {}
    return [key for key in keys if kinds.get(key) == CLAIM] + [key for key in keys if kinds.get(key) != CLAIM]


def roller_keeps(*, good, kind, other_has_claim):
    """Does the roller claim its own roll by its own rules (nobody else asked first)?

    A free claim: yes. Only $rt: only when no other account of the profile
    has a free claim (a claim is used before any $rt)."""
    if not good:
        return False
    if kind == CLAIM:
        return True
    return kind == RESTORE and not other_has_claim


def main_kind_for_alt_roll(main_kind, main_reason, *, others_have_claim):
    """Older modes, an alt's roll: ``None`` when the main may be asked, else why not.

    The main is asked with a free claim; with only its $rt, only when no other
    account (the roller included) has a free claim."""
    if main_kind == CLAIM:
        return None
    if main_kind == RESTORE:
        return "only has its $rt and another account has a claim" if others_have_claim else None
    return main_reason or "has no claim now"


def fallback_to_alts(state, *, roller_keeps_it):
    """Older modes, an alt's roll the main did not take: may the other alts be asked?

    Not when the roller claims it itself, nor when the main committed (a
    click or $rt went out, or is still going: exactly one account acts)."""
    if roller_keeps_it:
        return False
    return state in (None, PASSED, GAVE_UP)


def collected_rolls_block(key_mode, collected_values, offered_value):
    """Do a taker's own kept rolls (claimed at the end of its batch) stop it taking a handed roll?

    Outside key mode: any kept roll does (as before). In key mode every
    account rolls on its own, and the rolls it keeps for the end of its batch
    block only when one is worth at least the handed roll, so a 272 ka roll
    of another account is not lost to a 90 ka fallback."""
    values = [_int(value) for value in (collected_values or ())]
    if not values:
        return False
    if not key_mode:
        return True
    return max(values) >= _int(offered_value)


def rt_taken_line(card, roller_label):
    """Log line: 'took X rolled by alt 1 with $rt' (the logger adds the account)."""
    return "took {} rolled by {} with $rt".format(card, roller_label or "another account")


def nobody_line(card, roller_label, reasons, kakera=None, wished_by=None):
    """Log line: 'Not claiming X (rolled by alt 1, 272 ka): nobody of this profile can
    claim it now - the main has no claim now; ...'.

    ``reasons`` = ``(label, reason)``; a reason of "" means ``label`` is
    already the whole text ("alt 1 is paused"). ``wished_by`` adds
    "wished by the main" inside the brackets."""
    value = ", {} ka".format(_int(kakera)) if kakera is not None else ""
    if wished_by:
        value = ", wished by {}{}".format(wished_by, value)
    parts = []
    for label, reason in (reasons or ()):
        if reason:
            parts.append("{} {}".format(label, reason))
        elif reason == "" and label:
            parts.append(str(label))
    text = "; ".join(parts)
    return "Not claiming {} (rolled by {}{}): nobody of this profile can claim it now{}".format(
        card, roller_label or "an account", value, " - " + text if text else "")


def smart_reason(chosen, *, roller, good, can_claim, labels=None):
    """Why ``chosen`` takes the roll, for the log: "alt 1 has no claim", ..."""
    labels = labels or {}
    good = good or {}
    can_claim = can_claim or {}

    def name(key):
        return labels.get(key) or str(key)

    parts = []
    if chosen != roller:
        if not can_claim.get(roller):
            parts.append("{} has no claim".format(name(roller)))
        elif good.get(roller) and good.get(chosen):
            parts.append("good for both, {} comes first".format(name(chosen)))
        elif not good.get(roller):
            parts.append("not good for {}".format(name(roller)))
    if not good.get(chosen):
        owners = [key for key in labels if good.get(key) and key != chosen] or [
            key for key in good if good.get(key) and key != chosen]
        if owners:
            parts.append("good for {}, which cannot claim it".format(" and ".join(name(key) for key in owners)))
    return "; ".join(parts) or "good for {}".format(name(chosen))


def smart_line(card, roller_label, taker_label, reason):
    """Log line: 'X (rolled by alt 1) - claimed by the main (smart: alt 1 has no claim)'."""
    return "{} (rolled by {}) \u2014 claimed by {} (smart: {})".format(
        card, roller_label or "an alt", taker_label or "an account", reason)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def card_interest(*, name, wishlist=(), avoid_list=(), series_hit=False, wished=False,
                  claim_rank=0, like_rank=0, max_claim_rank=0, max_like_rank=0,
                  kakera=0, min_kakera=0):
    """``(wanted, why)`` for one character with one account's claim rules.

    The same tests the account uses for its own rolls: wishlist, series
    wishlist, "wished by" line, rank limits, then the minimum kakera value.
    """
    key = str(name or "").strip().lower()
    if key in {str(item).strip().lower() for item in (avoid_list or ())}:
        return False, "on the avoid list"
    if key and key in {str(item).strip().lower() for item in (wishlist or ())}:
        return True, "wishlist"
    if series_hit:
        return True, "series wishlist"
    if wished:
        return True, "wished"
    claim_rank, like_rank = _int(claim_rank), _int(like_rank)
    if _int(max_claim_rank) > 0 and 0 < claim_rank <= _int(max_claim_rank):
        return True, "claim rank #{}".format(claim_rank)
    if _int(max_like_rank) > 0 and 0 < like_rank <= _int(max_like_rank):
        return True, "like rank #{}".format(like_rank)
    kakera, min_kakera = _int(kakera), _int(min_kakera)
    if kakera >= min_kakera:
        return True, "min kakera, {} ka".format(kakera)
    return False, "below min kakera ({} < {} ka)".format(kakera, min_kakera)


def is_value_reason(why):
    return str(why or "").startswith("min kakera,")


def claim_blocker(*, ready=True, paused=False, key_limited=False, maintenance=False,
                  inactive_hour=False, claim_available=True, key_mode_kakera_only=False,
                  claiming=False, rolling=False, judging_sides=False, lurking=False, why=""):
    """Why the main cannot take a wanted card now, or None.

    Never spends $rt (it would send a command): only the normal claim counts.
    While Lurker holds the main's rolls for its claim hour, only wishes are
    taken (the main's snipes act the same way); value-only cards wait.
    """
    if not ready:
        return "is not connected"
    if paused:
        return "is paused"
    if key_limited:
        return "is paused at the key limit"
    if maintenance:
        return "Mudae maintenance"
    if inactive_hour:
        return "is in its inactive hours"
    if key_mode_kakera_only:
        return "is in key mode (kakera only)"
    if not claim_available:
        return "has no claim now"
    if claiming:
        return "is busy claiming"
    if rolling:
        return "is rolling its own batch"
    if judging_sides:
        return "is judging a side's rolls"
    if lurking and is_value_reason(why):
        return "waits for its claim hour (Lurker)"
    return None


# ---------------------------------------------------------------------------
# A card wished by an account of the profile, whoever rolled it
# ---------------------------------------------------------------------------
ROLL_OFFER = "roll"
WISH_OFFER = "wish"
SNIPE_OFFER = "snipe"
OFFER_KINDS = (ROLL_OFFER, WISH_OFFER, SNIPE_OFFER)


def wish_ranking(order, wishers, kinds):
    """The accounts asked, in turn, to claim a card wished by an account of the profile.

    ``order`` = the running accounts of the profile in this channel (the main
    first, then the alts in order); ``wishers`` = the accounts whose wish it
    is; ``kinds[key]`` = ``CLAIM`` (a free claim), ``RESTORE`` (only its own
    $rt, allowed by its own $rt settings) or None (cannot claim now).

    1. the wisher(s) with a free claim; 2. the wisher(s) with only their $rt;
    3. every other account with a free claim; 4. every other account whose own
    $rt rules allow it. No minimum kakera value: a wish is wanted at any value.
    """
    order = list(dict.fromkeys(order or ()))
    wishers = set(wishers or ())
    kinds = kinds or {}
    if not wishers.intersection(order):
        return []
    ranked = []
    for wished in (True, False):
        for wanted_kind in (CLAIM, RESTORE):
            ranked += [key for key in order if (key in wishers) == wished and kinds.get(key) == wanted_kind]
    return ranked


def snipe_ranking(order, eligible, kinds):
    """Another player's roll that meets the snipe settings of ``eligible`` accounts:
    one of them claims it, free claims first, then $rt (each by its own $rt rules)."""
    eligible = set(eligible or ())
    keys = [key for key in dict.fromkeys(order or ()) if key in eligible and kinds.get(key) in (CLAIM, RESTORE)]
    return claims_first(keys, kinds)


def wish_taken_line(card, roller_label, wished_by, taker_label):
    """Log line: 'X (wished by the main, rolled by another player) - claimed by alt 2'."""
    return "{} (wished by {}, rolled by {}) - claimed by {}".format(
        card, wished_by or "an account", roller_label or "another player", taker_label or "an account")


class Offer:
    """One roll offered by the account that rolled it (offerer) to one other
    account of the same profile (taker). ``candidates`` are every account that
    may be asked for this roll; none of them claims it outside the hand-off."""

    __slots__ = ("message_id", "taker_key", "offerer_key", "offerer_label", "card", "state", "reason",
                 "opened", "candidates", "asked", "passes", "kind", "queue")

    def __init__(self, message_id, taker_key, offerer_key, offerer_label, card, candidates, kind=ROLL_OFFER):
        self.message_id = message_id
        self.taker_key = taker_key
        self.offerer_key = offerer_key
        self.offerer_label = offerer_label
        self.card = card
        self.state = PENDING
        self.reason = ""
        self.opened = time.monotonic()
        self.candidates = frozenset(candidates or ()) | {taker_key}
        self.asked = [taker_key]
        self.passes = []  # (taker_key, reason) of every taker that passed, in order (for the one line)
        # "roll" (a roll of the profile), "wish" (a card wished by an account of the
        # profile, whoever rolled it) or "snipe" (another player's roll worth a snipe).
        self.kind = kind if kind in OFFER_KINDS else ROLL_OFFER
        self.queue = []  # the takers still to be asked after this one (wish/snipe fail-over)

    # Old names (alt → main direction), kept for readability of the alt path.
    @property
    def main_key(self):
        return self.taker_key

    @property
    def alt_key(self):
        return self.offerer_key


class AltRollBoard:
    """Process-wide, thread-safe record of rolls offered between the accounts
    of one profile (alt → main and main → alts). A roll is offered once: a
    taker that passes may hand it to the next candidate, never back."""

    def __init__(self, limit=300):
        self._lock = threading.Lock()
        self._offers = OrderedDict()
        self._limit = max(10, int(limit))

    def open(self, message_id, *, main_key=None, alt_key=None, alt_label="", card="",
             taker_key=None, offerer_key=None, offerer_label=None, candidates=(), kind=None):
        """A new offer, or None when this roll was already offered (by anyone)."""
        taker = taker_key if taker_key is not None else main_key
        offerer = offerer_key if offerer_key is not None else alt_key
        label = offerer_label if offerer_label is not None else alt_label
        with self._lock:
            if message_id in self._offers:
                return None
            offer = Offer(message_id, taker, offerer, label, card, candidates, kind or ROLL_OFFER)
            self._offers[message_id] = offer
            while len(self._offers) > self._limit:
                self._offers.popitem(last=False)
            return offer

    def pass_on(self, message_id, offerer_key, next_taker_key):
        """After a pass, offer the same roll to the next candidate (once each)."""
        with self._lock:
            offer = self._offers.get(message_id)
            if (offer is None or offer.offerer_key != offerer_key or offer.state != PASSED
                    or next_taker_key in offer.asked or next_taker_key not in offer.candidates):
                return False
            offer.taker_key = next_taker_key
            offer.asked.append(next_taker_key)
            if next_taker_key in offer.queue:
                offer.queue.remove(next_taker_key)
            offer.state = PENDING
            offer.reason = ""
            return True

    def get(self, message_id):
        with self._lock:
            return self._offers.get(message_id)

    def kind(self, message_id):
        """"roll", "wish", "snipe", or None when this card has no offer."""
        with self._lock:
            offer = self._offers.get(message_id)
            return offer.kind if offer is not None else None

    def another_taker_waits(self, message_id, account_key):
        """After ``account_key``'s attempt on a wish/snipe offer, is another account
        still to try? (Then that account does not retry the card on its own.)"""
        with self._lock:
            offer = self._offers.get(message_id)
            return bool(offer is not None and offer.kind != ROLL_OFFER and offer.taker_key == account_key
                        and offer.queue)

    def fail_over(self, message_id, offerer_key, next_taker_key, reason=""):
        """The taker's click did not land (FAILED); offer the same card to the next taker.

        Only for wish/snipe offers, only from FAILED, once per account."""
        with self._lock:
            offer = self._offers.get(message_id)
            if (offer is None or offer.kind == ROLL_OFFER or offer.offerer_key != offerer_key
                    or offer.state != FAILED or next_taker_key in offer.asked
                    or next_taker_key not in offer.candidates):
                return False
            offer.passes.append((offer.taker_key, str(reason or offer.reason or "its claim did not land")))
            offer.taker_key = next_taker_key
            offer.asked.append(next_taker_key)
            if next_taker_key in offer.queue:
                offer.queue.remove(next_taker_key)
            offer.state = PENDING
            offer.reason = ""
            return True

    def set_queue(self, message_id, keys):
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is not None:
                offer.queue = [key for key in keys if key not in offer.asked]

    def passes(self, message_id):
        """``[(taker_key, reason)]`` of the takers that passed on this roll, in order."""
        with self._lock:
            offer = self._offers.get(message_id)
            return list(offer.passes) if offer is not None else []

    def state(self, message_id):
        with self._lock:
            offer = self._offers.get(message_id)
            return offer.state if offer is not None else None

    def blocks_claim(self, message_id, account_key):
        """True when ``account_key`` must not claim this roll outside the hand-off.

        The taker may claim only once it committed; the offerer may claim again
        only after the taker passed, failed or was given up on; every other
        candidate never (one decision point)."""
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None or account_key is None:
                return False
            if account_key == offer.taker_key and offer.state == TAKING:
                return False
            if account_key == offer.offerer_key:
                return offer.state in (PENDING, TAKING, CLAIMED)
            return account_key in offer.candidates

    def main_commit(self, message_id, main_key):
        """The taker commits (it will click); alias kept for the alt → main path."""
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None or offer.taker_key != main_key or offer.state != PENDING:
                return False
            offer.state = TAKING
            return True

    def main_pass(self, message_id, main_key, reason=""):
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None or offer.taker_key != main_key or offer.state != PENDING:
                return False
            offer.state = PASSED
            offer.reason = str(reason or "")
            offer.passes.append((main_key, offer.reason))
            return True

    def reopen(self, message_id, offerer_key):
        """Let the offerer offer a roll again after nobody took it.

        Only a roll that was passed on or given up on (no click was sent) may
        be offered again, and only by the account that offered it. True when
        the old offer is gone and ``offer_in_turn`` may open a new one."""
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None:
                return True
            if offer.offerer_key != offerer_key or offer.state not in (PASSED, GAVE_UP):
                return False
            del self._offers[message_id]
            return True

    def main_finish(self, message_id, main_key, claimed, reason=""):
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None or offer.taker_key != main_key or offer.state != TAKING:
                return False
            offer.state = CLAIMED if claimed else FAILED
            offer.reason = str(reason or "")
            return True

    def alt_give_up(self, message_id, alt_key):
        """The offerer stops waiting. True when the taker can no longer take it."""
        with self._lock:
            offer = self._offers.get(message_id)
            if offer is None:
                return True
            if offer.offerer_key != alt_key:
                return False
            if offer.state == PENDING:
                offer.state = GAVE_UP
                offer.reason = "no answer in time"
                return True
            return offer.state in ALT_MAY_CLAIM

    # Role-neutral names for the same moves.
    taker_commit = main_commit
    taker_pass = main_pass
    taker_finish = main_finish
    offerer_give_up = alt_give_up

    async def wait_for_main(self, message_id, alt_key, *, sleep, decision_timeout=DECISION_WAIT_SECONDS,
                            result_timeout=RESULT_WAIT_EXTRA_SECONDS, step=0.1, clock=time.monotonic):
        """The offerer waits for the taker; returns the final state.

        ``sleep(seconds)`` is the offerer's interruptible delay (False = stop).
        ``taking`` is returned when the taker committed but did not finish in
        time: the offerer (and everyone else) must then leave the card alone.
        The timeouts are measured on ``clock``, not by adding up steps: a short
        sleep can end early or late (Windows timers), which must not change
        how long the offerer really waits.
        """
        began = clock()
        while True:
            waited = clock() - began
            state = self.state(message_id)
            if state is None:
                return GAVE_UP
            if state in TERMINAL:
                return state
            if state == PENDING and waited >= decision_timeout:
                if self.alt_give_up(message_id, alt_key):
                    return self.state(message_id) or GAVE_UP
                continue
            if state == TAKING and waited >= decision_timeout + result_timeout:
                return TAKING
            keep_going = await sleep(step)
            if keep_going is False:
                if self.alt_give_up(message_id, alt_key):
                    return self.state(message_id) or GAVE_UP
                state = self.state(message_id)
                return state if state in TERMINAL else TAKING

    wait_for_taker = wait_for_main

    async def offer_in_turn(self, message_id, *, offerer_key, offerer_label, card, takers, start, sleep,
                            decision_timeout=DECISION_WAIT_SECONDS, result_timeout=RESULT_WAIT_EXTRA_SECONDS,
                            step=0.1, candidates=None, deadline=None, clock=time.monotonic, kind=None):
        """Offer one roll to ``takers`` in order until one claims it.

        ``start(taker_key)`` schedules that taker's judge (False = it could not
        be asked). Only a PASS moves on to the next taker; a timeout, a failed
        claim or a commit still running ends the round (nobody else tries).
        ``candidates`` (smart mode): every account that must leave the roll to
        the hand-off while it is open (the takers always are). ``deadline``
        (``clock()`` time): no further taker is asked after it (claim window).
        The offerer may be one of the takers (it then claims its own roll
        through the same judge). Returns ``(state, taker_key)``.
        ``kind``: "wish" / "snipe" offers also move on after a FAILED attempt
        (the click did not land), still one account at a time.
        """
        takers = list(takers)
        if not takers:
            return None, None
        if self.open(message_id, taker_key=takers[0], offerer_key=offerer_key, offerer_label=offerer_label,
                     card=card, candidates=list(takers) + list(candidates or ()), kind=kind) is None:
            return None, None
        self.set_queue(message_id, takers[1:])
        for index, taker in enumerate(takers):
            if index and deadline is not None and clock() >= deadline:
                break
            if index and not (self.pass_on(message_id, offerer_key, taker)
                              or self.fail_over(message_id, offerer_key, taker)):
                break
            try:
                started = bool(start(taker))
            except Exception:
                started = False
            if not started:
                self.main_pass(message_id, taker, "could not be asked")
                continue
            state = await self.wait_for_main(message_id, offerer_key, sleep=sleep, decision_timeout=decision_timeout,
                                             result_timeout=result_timeout, step=step, clock=clock)
            if state == FAILED and (kind or ROLL_OFFER) != ROLL_OFFER:
                continue  # a wish or a snipe: the next account tries (fail_over above)
            if state != PASSED:
                return state, taker
        return self.state(message_id), None


def taken_line(card, roller_label, why):
    """The taker's log line: "claiming X rolled by alt 1 (wishlist)" or "... by the main (...)"."""
    return "claiming {} rolled by {} ({})".format(card, roller_label or "its alt", why)


def left_line(card, taker_label="the main"):
    """The roller's log line: "left X for the main" / "left X for alt 1"."""
    return "left {} for {}".format(card, taker_label or "the main")


def main_will_not_claim(*, key_limited=False, key_mode_kakera_only=False, claim_available=True,
                        restore_usable=False, keeping_for_reset=False, busy_claiming=False):
    """Why the main gives up a good roll of its own, or None when it keeps it.

    ``busy_claiming``: the main is already sending a claim for a better
    roll of this batch, so its claim is spoken for; an alt with a claim may
    take this one (both accounts claim, the best roll to the first)."""
    if keeping_for_reset:
        return None
    if key_limited:
        return "the main is paused at the key limit"
    if key_mode_kakera_only:
        return "the main is in key mode (kakera only)"
    if not claim_available and not restore_usable:
        return "the main has no claim now"
    if busy_claiming:
        return "the main is claiming another roll of this batch"
    return None


def roller_label_for(label):
    """How a taker names the roller: "alt 1", or "the main" for the main."""
    return "the main" if str(label or "") in ("", "main") else str(label)


def not_taken_line(card, alt_label, reason):
    return "not taking {} rolled by {}: {}".format(card, alt_label or "its alt", reason)


# ---------------------------------------------------------------------------
# The best roll of a batch first, across the accounts of a profile
# ---------------------------------------------------------------------------
# A taker that passes for one of these reasons may be able to take the roll a
# moment later: the offer is made again while the roll's claim window is open.
TRANSIENT_PASS_REASONS = (
    "is busy claiming",
    "is rolling its own batch",
    "this account did not see the roll",
    "could not be asked",
    "no answer in time",
    "not judged",
)
# How often an open good roll is offered again while its window is open.
REOFFER_SECONDS = 1.5


def is_transient_pass(reason):
    """Was the roll passed on for a reason that may be gone a moment later?"""
    text = str(reason or "")
    return any(text.startswith(item) or item in text for item in TRANSIENT_PASS_REASONS)


def roll_rank(value, wish=False):
    """Sort key of one roll: wishes first, then the kakera value."""
    return (1 if wish else 0, _int(value))


class OpenRolls:
    """Good rolls of one roller that nobody of the profile has taken yet.

    Kept only while their claim window is open. Before a later roll of the
    same roller is offered, every strictly better roll still here is offered
    first, so a claim is never spent on a worse roll of the same batch while
    a better one can still be claimed. Pure bookkeeping (no Discord); the
    caller says whether a roll is still claimable.
    """

    def __init__(self, limit=50):
        self._items = OrderedDict()
        self._lock = threading.Lock()
        self._limit = max(5, int(limit))

    def note(self, message_id, *, card="", value=0, wish=False, deadline=None, payload=None):
        with self._lock:
            self._items[message_id] = {
                "message_id": message_id, "card": card, "value": _int(value), "wish": bool(wish),
                "deadline": deadline, "payload": payload,
            }
            while len(self._items) > self._limit:
                self._items.popitem(last=False)

    def drop(self, message_id):
        with self._lock:
            return self._items.pop(message_id, None) is not None

    def get(self, message_id):
        with self._lock:
            item = self._items.get(message_id)
            return dict(item) if item is not None else None

    def __contains__(self, message_id):
        with self._lock:
            return message_id in self._items

    def prune(self, now):
        """Forget rolls whose claim window closed; returns them."""
        with self._lock:
            gone = [key for key, item in self._items.items()
                    if item["deadline"] is not None and now >= item["deadline"]]
            return [self._items.pop(key) for key in gone]

    def better_than(self, value, wish=False, *, now, exclude=None, claimable=None):
        """Open rolls strictly better than ``(value, wish)``, best first.

        ``claimable(item)`` (optional) drops a roll that can no longer be
        claimed (someone took it, its button is gone)."""
        self.prune(now)
        target = roll_rank(value, wish)
        with self._lock:
            items = [dict(item) for key, item in self._items.items() if key != exclude]
        found = []
        for item in items:
            if roll_rank(item["value"], item["wish"]) <= target:
                continue
            if claimable is not None and not claimable(item):
                self.drop(item["message_id"])
                continue
            found.append(item)
        found.sort(key=lambda item: roll_rank(item["value"], item["wish"]), reverse=True)
        return found


def reoffer_line(card, value, later_card, later_value):
    """Log line: 'offering Rui (251 ka) again before GLaDOS (162 ka): it is the better roll ...'."""
    return ("offering {} ({} ka) again before {} ({} ka): "
            "it is the better roll of this batch and can still be claimed").format(
                card, _int(value), later_card, _int(later_value))


def kept_open_line(card, reason):
    return "nobody took {} yet ({}); offering it again while it can still be claimed".format(
        card, reason or "no reason given")


def claim_deadline(appeared_at, window=CLAIM_WINDOW_SECONDS, margin=CLAIM_SAFETY_MARGIN_SECONDS):
    """The last moment a click may still be started for a roll (monotonic seconds)."""
    return float(appeared_at) + float(window) - float(margin)


class ProfileAccounts:
    """The running accounts of every profile in this process, by profile name.

    Each running account registers one link object with ``group`` (the
    profile name), ``key`` (unique per running account) and ``account_index``
    (1 = the main). Thread-safe: accounts run on their own event loops."""

    def __init__(self):
        self._lock = threading.Lock()
        self._links = []

    def register(self, link):
        with self._lock:
            if link not in self._links:
                self._links.append(link)

    def unregister(self, link):
        with self._lock:
            if link in self._links:
                self._links.remove(link)

    def accounts(self, profile):
        """Every running account of ``profile``: the main first, then the alts in order."""
        with self._lock:
            found = [link for link in self._links if link.group == profile]
        return sorted(found, key=lambda link: _int(getattr(link, "account_index", 1)) or 1)

    def siblings(self, link):
        """The other running accounts of ``link``'s profile, the main first."""
        return [other for other in self.accounts(link.group) if other is not link and other.key != link.key]

    def main_of(self, link):
        """The running main of ``link``'s profile (never ``link`` itself), or None."""
        return next((other for other in self.siblings(link) if _int(other.account_index) == 1), None)
