import unittest
from types import SimpleNamespace

from mudae_core.kakera import (
    KakeraInteractionLedger,
    KakeraPowerLedger,
    calculate_kakera_power_cost,
    find_refreshed_component_button,
    get_kakera_emoji_targets,
    get_regular_kakera_filter_reason,
    has_op_perk_five_marker,
    has_perk_eight_discount,
    has_perk_eight_marker,
    has_purple_kakera_button,
    is_character_sphere_emoji,
    kakera_embed_text,
    kakera_interaction_key,
    list_includes_purple,
    normalize_character_sphere_emoji,
    parse_kakera_result,
    parse_kakera_result_amount,
    queued_kakera_sort_key,
    should_refill_kakera_power,
    sphere_target_matches,
    unique_messages_by_id,
    resolve_kakera_power_threshold,
)


class KakeraPowerTests(unittest.TestCase):
    def test_terminal_purple_is_not_reowned_by_a_deferred_queue(self):
        ledger = KakeraInteractionLedger()
        purple = kakera_interaction_key(100, (0, 0), "kakeraP2")

        self.assertTrue(ledger.begin(purple))
        ledger.mark_terminal(purple, state="confirmed", custom_id="old")

        self.assertFalse(ledger.begin(kakera_interaction_key(100, (0, 0), "kakeraP")))
        self.assertEqual(ledger.terminal_state(purple), "confirmed")

    def test_distinct_button_on_same_message_remains_processable(self):
        ledger = KakeraInteractionLedger()
        purple = kakera_interaction_key(100, (0, 0), "kakeraP")
        white = kakera_interaction_key(100, (0, 1), "kakeraW")
        ledger.begin(purple)
        ledger.mark_terminal(purple)

        self.assertFalse(ledger.begin(purple))
        self.assertTrue(ledger.begin(white))

    def test_duplicate_queue_identity_can_only_be_owned_once(self):
        ledger = KakeraInteractionLedger()
        duplicate_keys = [kakera_interaction_key(200, (1, 2), "kakeraY")] * 3

        self.assertEqual(sum(ledger.begin(key) for key in duplicate_keys), 1)

    def test_duplicate_collected_roll_messages_keep_only_the_first_instance(self):
        original = SimpleNamespace(id=200, payload="original")
        duplicate = SimpleNamespace(id=200, payload="duplicate")
        independent = SimpleNamespace(id=201, payload="independent")

        self.assertEqual(
            unique_messages_by_id([original, duplicate, independent]),
            (original, independent),
        )

    def test_ambiguous_sent_interaction_is_terminal_for_outer_retries(self):
        ledger = KakeraInteractionLedger()
        key = kakera_interaction_key(300, (0, 0), "kakeraL")
        ledger.begin(key)
        ledger.mark_terminal(key, state="sent-ambiguous")

        self.assertFalse(ledger.begin(key))
        self.assertEqual(ledger.terminal_state(key), "sent-ambiguous")

    def test_genuine_failure_releases_identity_for_a_later_attempt(self):
        ledger = KakeraInteractionLedger()
        key = kakera_interaction_key(400, (0, 0), "kakeraO")

        self.assertTrue(ledger.begin(key))
        self.assertTrue(ledger.release(key))
        self.assertTrue(ledger.begin(key))

    def test_same_emoji_on_two_messages_has_independent_identity(self):
        ledger = KakeraInteractionLedger()
        first = kakera_interaction_key(500, (0, 0), "kakeraW")
        second = kakera_interaction_key(501, (0, 0), "kakeraW")
        ledger.begin(first)
        ledger.mark_terminal(first)

        self.assertTrue(ledger.begin(second))

    def test_interaction_ledger_prunes_terminal_entries_to_a_bound(self):
        ledger = KakeraInteractionLedger(maximum_entries=2)
        keys = [kakera_interaction_key(value, (0, 0), "kakeraP") for value in range(3)]
        for key in keys:
            ledger.begin(key)
            ledger.mark_terminal(key)

        self.assertEqual(ledger.terminal_count, 2)
        self.assertFalse(ledger.is_terminal(keys[0]))

    def test_paid_click_cost_is_reserved_until_matching_result(self):
        ledger = KakeraPowerLedger()
        token = ledger.reserve("kakeraL2", 40)

        self.assertEqual(ledger.available_power(100), 60)
        self.assertEqual(ledger.pending_count, 1)
        self.assertEqual(ledger.confirm("kakeraL"), 40)
        self.assertEqual(ledger.pending_count, 0)
        self.assertFalse(ledger.cancel(token))

    def test_lost_click_can_be_cancelled_without_spending_power(self):
        ledger = KakeraPowerLedger()
        token = ledger.reserve("kakeraC2", 40)

        self.assertTrue(ledger.cancel(token))
        self.assertEqual(ledger.available_power(100), 100)
        self.assertEqual(ledger.pending_count, 0)

    def test_result_only_confirms_matching_emoji_and_oldest_attempt(self):
        ledger = KakeraPowerLedger()
        first = ledger.reserve("kakeraL", 40)
        second = ledger.reserve("kakeraL2", 20)
        ledger.reserve("kakeraC", 40)

        self.assertIsNone(ledger.confirm("kakeraY"))
        self.assertEqual(ledger.confirm("kakeraL2"), 40)
        self.assertFalse(ledger.cancel(first))
        self.assertTrue(ledger.cancel(second))
        self.assertEqual(ledger.pending_count, 1)

    def test_status_snapshot_clears_unresolved_power_reservations(self):
        ledger = KakeraPowerLedger()
        ledger.reserve("kakeraL", 40)
        ledger.reserve("kakeraC", 20)

        ledger.clear()

        self.assertEqual(ledger.available_power(100), 100)
        self.assertFalse(ledger.has_pending)

    def test_kakera_result_exposes_emoji_for_power_confirmation(self):
        content = "<:kakeraY:605112931168026629>**karapisicik +421** ($k)"

        result = parse_kakera_result(content, ["karapisicik"])

        self.assertIsNotNone(result)
        self.assertEqual(result.amount, 421)
        self.assertEqual(result.emoji_name, "kakeraY")

    def test_dark_transformation_confirms_original_button_and_power(self):
        for source in ("kakeraD", "kakeraD2"):
            for reward in (
                "kakeraP", "kakeraL", "kakeraT", "kakeraG", "kakeraY",
                "kakeraO", "kakeraR", "kakeraW", "kakeraC", "kakeraD",
                "kakeraC2",
            ):
                with self.subTest(source=source, reward=reward):
                    content = (
                        f"<a:{source}:123> turns into <:{reward}:456>\n"
                        f"<:{reward}:456> **ymegatrolls +431** ($k)\n"
                        "Consolation prize: **5%** discount on the react power used for this dark kakera."
                    )
                    result = parse_kakera_result(content, ["ymegatrolls"])
                    self.assertEqual(result.amount, 431)
                    self.assertEqual(result.emoji_name, source)
                    ledger = KakeraPowerLedger()
                    ledger.reserve("kakeraD2", 36)
                    yellow_token = ledger.reserve("kakeraY", 36)
                    self.assertEqual(ledger.confirm(result.emoji_name), 36)
                    self.assertTrue(ledger.cancel(yellow_token))
                    self.assertFalse(ledger.has_pending)

    def test_light_breakdown_confirms_original_button_and_total(self):
        for source in ("kakeraL", "kakeraL2"):
            content = (
                f"<a:{source}:123> breaks down into <:kakera:456> + "
                "<:kakeraT:457> + <:kakeraT:457> + <:kakeraG:458> "
                "=> **karapisicik +1,234** ($k)"
            )
            result = parse_kakera_result(content, ["karapisicik"])
            self.assertEqual(result, (1234, source))
            ledger = KakeraPowerLedger()
            ledger.reserve("kakeraL2", 15)
            self.assertEqual(ledger.confirm(result.emoji_name), 15)
            self.assertFalse(ledger.has_pending)
            self.assertIsNone(parse_kakera_result(content, ["someone_else"]))
            self.assertIsNone(parse_kakera_result(content.replace("($k)", ""), ["karapisicik"]))

        # A breakdown for someone else cannot relabel our ordinary reward.
        result = parse_kakera_result(
            content + "\n<:kakeraY:459> **someone_else +500** ($k)", ["someone_else"],
        )
        self.assertEqual(result, (500, "kakeraY"))

    def test_dark_transformation_still_requires_own_reward(self):
        content = (
            "<:kakeraD:123> turns into <:kakeraY:456>\n"
            "<:kakeraY:456> **someone_else +431** ($k)"
        )
        self.assertIsNone(parse_kakera_result(content, ["ymegatrolls"]))

    def test_unrelated_dark_transformation_does_not_confirm_dark(self):
        for prefix in (
            "<:kakeraD:123> turns into <:kakeraR:456>\n",
            "<:kakeraD:123> turns into <:kakeraY:456>\n"
            "<:kakeraY:456> **someone_else +431** ($k)\n",
        ):
            result = parse_kakera_result(
                prefix + "<:kakeraY:456> **ymegatrolls +470** ($k)",
                ["ymegatrolls"],
            )
            self.assertEqual(result.emoji_name, "kakeraY")
            self.assertEqual(result.amount, 470)

    def test_light_breakdown_does_not_depend_on_the_language(self):
        # Portuguese wording as received, and a made-up word.
        for verb in ("se divide em", "zorbla nak"):
            with self.subTest(verb=verb):
                content = (
                    f"<:kakeraL:123> {verb} <:kakeraP:456> + <:kakera:457> + "
                    "<:kakeraT:458> + <:kakera:457> => **player +2.002** ($k)"
                )
                result = parse_kakera_result(content, ["player"])
                self.assertEqual(result, (2002, "kakeraL"))
                ledger = KakeraPowerLedger()
                ledger.reserve("kakeraL", 40)
                self.assertEqual(ledger.confirm(result.emoji_name), 40)

    def test_dark_transformation_does_not_depend_on_the_language(self):
        content = (
            "<:kakeraD:123> zorbla nak <:kakeraY:456>\n"
            "<:kakeraY:456> **player +431** ($k)"
        )
        self.assertEqual(parse_kakera_result(content, ["player"]), (431, "kakeraD"))

    def test_translated_breakdown_keeps_the_other_requirements(self):
        content = (
            "<:kakeraL:123> se divide em <:kakeraP:456> + <:kakera:457> "
            "=> **player +2.002** ($k)"
        )
        self.assertIsNone(parse_kakera_result(content, ["someone_else"]))
        self.assertIsNone(parse_kakera_result(content.replace("($k)", ""), ["player"]))
        self.assertIsNone(parse_kakera_result(content.replace("=>", "->"), ["player"]))

    def test_free_light_breakdown_with_the_marker_before_the_verb(self):
        # Portuguese wording as received: no spaces, "(Free)" right after the emoji.
        for verb in ("se divide em", "breaks down into"):
            with self.subTest(verb=verb):
                content = (
                    f"<:kakeraL:123>(Free) {verb}<:kakera:457>+<:kakeraP:456>+<:kakeraT:458>"
                    " => **player +1.234** ($k)"
                )
                self.assertEqual(parse_kakera_result(content, ["player"]), (1234, "kakeraL"))
                self.assertIsNone(parse_kakera_result(content, ["someone_else"]))

    def test_free_dark_transformation_with_the_marker_on_the_second_line(self):
        content = "<:kakeraD:123>zorbla<:kakera:457>\n<:kakera:457>(Free) **player +321** ($k)"
        self.assertEqual(parse_kakera_result(content, ["player"]), (321, "kakeraD"))

    def test_translated_breakdown_for_someone_else_does_not_take_our_reward(self):
        content = (
            "<:kakeraL:123> se divide em <:kakeraP:456> + <:kakera:457> "
            "=> **someone_else +2.002** ($k)\n"
            "<:kakeraY:459> **player +500** ($k)"
        )
        self.assertEqual(parse_kakera_result(content, ["player"]), (500, "kakeraY"))

    def test_dynamic_dk_refill_requires_authoritative_power(self):
        self.assertFalse(
            should_refill_kakera_power(
                20,
                40,
                power_is_confirmed=False,
            )
        )
        self.assertTrue(
            should_refill_kakera_power(
                20,
                40,
                power_is_confirmed=True,
            )
        )
        self.assertFalse(
            should_refill_kakera_power(
                100,
                40,
                power_is_confirmed=True,
            )
        )

    def test_dynamic_dk_refill_honors_custom_threshold_only_when_authoritative(self):
        self.assertTrue(
            should_refill_kakera_power(
                59,
                40,
                power_is_confirmed=True,
                configured_trigger=60,
            )
        )
        self.assertFalse(
            should_refill_kakera_power(
                59,
                40,
                power_is_confirmed=False,
                configured_trigger=60,
            )
        )

    def test_kakera_result_matches_own_username(self):
        content = "<:kakeraY:605112931168026629>**karapisicik +552** ($k)"
        self.assertEqual(parse_kakera_result_amount(content, ["karapisicik"]), 552)

    def test_kakera_result_ignores_other_users(self):
        content = "<:kakeraY:605112931168026629>**someone_else +552** ($k)"
        self.assertIsNone(parse_kakera_result_amount(content, ["karapisicik"]))

    def test_kakera_result_accepts_animated_emoji_and_grouped_amount(self):
        content = "<a:kakeraP:605112931168026629>**KARAPISICIK +1,234** ($k)"
        self.assertEqual(parse_kakera_result_amount(content, ["karapisicik"]), 1234)

    def test_free_purple_result_accepts_mudaes_free_marker(self):
        content = "<:kakeraP:609264156347990016>(Free) **karapisicik +114** ($k)"
        result = parse_kakera_result(content, ["karapisicik"])
        self.assertEqual(result.amount, 114)
        self.assertEqual(result.emoji_name, "kakeraP")

    def test_kakera_result_requires_the_kakera_confirmation_suffix(self):
        content = "<:kakeraY:605112931168026629>**karapisicik +552**"
        self.assertIsNone(parse_kakera_result_amount(content, ["karapisicik"]))

    def test_regular_kakera_filters_keep_ouroperks_distinct(self):
        self.assertEqual(
            get_regular_kakera_filter_reason(wish_only=True, is_wish=False),
            "character is not wished/starwished",
        )
        self.assertEqual(
            get_regular_kakera_filter_reason(op5_only=True, has_op5=False),
            "embed has no Ouroperk 5 sp emoji",
        )
        self.assertIsNone(
            get_regular_kakera_filter_reason(op5_only=True, has_op5=True)
        )

    def test_perk_eight_only_accepts_visible_marker_on_either_roll_source(self):
        self.assertIsNone(
            get_regular_kakera_filter_reason(
                perk_eight_only=True,
                has_perk_eight_discount=True,
            )
        )
        self.assertIsNone(
            get_regular_kakera_filter_reason(
                perk_eight_only=True,
                is_external_roll=True,
                has_perk_eight_discount=True,
            )
        )
        self.assertIsNotNone(get_regular_kakera_filter_reason(perk_eight_only=True))

    def test_purple_kakera_button_is_detected_even_with_a_variant_suffix(self):
        class Emoji:
            def __init__(self, name):
                self.name = name

        class Button:
            def __init__(self, name):
                self.emoji = Emoji(name)

        class Row:
            def __init__(self, *buttons):
                self.children = buttons

        self.assertTrue(has_purple_kakera_button([Row(Button("kakeraP2"))]))
        self.assertFalse(has_purple_kakera_button([Row(Button("kakeraL"))]))

    def test_independent_half_cost_discounts_stack(self):
        self.assertEqual(calculate_kakera_power_cost(30), 30)
        self.assertEqual(calculate_kakera_power_cost(30, has_chaos_discount=True), 15)
        self.assertEqual(calculate_kakera_power_cost(30, has_perk_eight_discount=True), 15)
        self.assertEqual(
            calculate_kakera_power_cost(
                30,
                has_chaos_discount=True,
                has_perk_eight_discount=True,
            ),
            7.5,
        )

    def test_external_roll_only_uses_authoritative_perk_marker(self):
        self.assertEqual(
            calculate_kakera_power_cost(
                30,
                has_chaos_discount=True,
                has_perk_eight_discount=True,
                is_external_roll=True,
            ),
            15,
        )

    def test_free_button_cost_is_always_zero(self):
        self.assertEqual(
            calculate_kakera_power_cost(
                30,
                has_chaos_discount=True,
                has_perk_eight_discount=True,
                is_free=True,
            ),
            0,
        )

    def test_op5_and_perk_eight_use_distinct_markers(self):
        self.assertTrue(has_op_perk_five_marker("<:sp:1234567890>"))
        self.assertTrue(has_op_perk_five_marker("<a:sp:1234567890>"))
        self.assertFalse(has_op_perk_five_marker("💎 / 2"))
        self.assertFalse(has_op_perk_five_marker("<:spR:1234567890>"))
        for marker in ("💎/2", "💎 / 2", "💎 ÷ 2", "💎 ➗ 2️⃣", "⚡/2", "⚡ / 2"):
            self.assertTrue(has_perk_eight_discount("Perk 8: {}".format(marker)), marker)
        self.assertFalse(has_perk_eight_discount("<:spR:1234567890>"))
        self.assertFalse(has_perk_eight_discount("46<:sp:123><:sp:456> ☑️"))
        self.assertTrue(has_perk_eight_marker("46<:sp:123><:sp:456> ☑️"))
        self.assertFalse(has_perk_eight_discount("46<a:sp:123> <a:sp:456> ☑️"))
        self.assertTrue(has_perk_eight_marker("46<a:sp:123> <a:sp:456> ☑️"))
        self.assertFalse(has_perk_eight_discount("46🔴🔴 ☑️"))
        self.assertTrue(has_perk_eight_marker("46🔴🔴 ☑️"))
        self.assertFalse(has_perk_eight_marker("46<:sp:123> ☑️"))
        self.assertTrue(has_perk_eight_discount("⚡/2 ... 23🔴 ☑️"))
        self.assertTrue(has_perk_eight_marker("⚡/2 ... 23🔴 ☑️"))
        self.assertFalse(has_perk_eight_marker("2x spheres"))

    def test_perk_markers_are_collected_from_embed_fields_and_footer(self):
        embed = SimpleNamespace(
            description="Series",
            fields=[SimpleNamespace(name="Bonus", value="46<:sp:123><:sp:456> ☑️")],
            footer=SimpleNamespace(text="<:sp:1234567890>"),
        )
        marker_text = kakera_embed_text(embed)
        self.assertTrue(has_perk_eight_marker(marker_text))
        self.assertTrue(has_op_perk_five_marker(marker_text))

    def test_red_sphere_button_aliases_match_the_same_target(self):
        self.assertEqual(normalize_character_sphere_emoji("sp"), "spR")
        self.assertEqual(normalize_character_sphere_emoji("spR2"), "spR")
        self.assertTrue(is_character_sphere_emoji("sp"))
        self.assertTrue(sphere_target_matches("sp", ["spR"]))
        self.assertTrue(sphere_target_matches("spR2", ["spR"]))
        self.assertFalse(sphere_target_matches("sp", ["spM"]))

    def test_deferred_clicks_prefer_cooldown_bypass_only_on_equal_priority(self):
        queued = [
            ("ordinary", queued_kakera_sort_key(50, False)),
            ("perk-eight", queued_kakera_sort_key(50, True)),
            ("sphere", queued_kakera_sort_key(999, False)),
        ]

        queued.sort(key=lambda item: item[1], reverse=True)

        self.assertEqual([name for name, _ in queued], ["sphere", "perk-eight", "ordinary"])

    def test_perk_eight_selection_is_used_for_external_and_own_rolls(self):
        normal = ["kakeraR"]
        chaos = ["kakeraO"]
        perk_eight = ["kakeraW"]
        for is_external in (False, True):
            self.assertEqual(
                get_kakera_emoji_targets(
                    normal,
                    chaos,
                    perk_eight,
                    has_chaos_discount=True,
                    has_perk_eight_discount=True,
                    is_external_roll=is_external,
                ),
                ("kakeraW",),
            )
        self.assertEqual(
            get_kakera_emoji_targets(
                normal,
                chaos,
                perk_eight,
                has_chaos_discount=True,
                is_external_roll=True,
            ),
            ("kakeraR",),
        )

    def test_explicit_empty_context_selection_stays_empty(self):
        self.assertEqual(
            get_kakera_emoji_targets(
                ["kakeraR"],
                ["kakeraO"],
                [],
                has_perk_eight_discount=True,
            ),
            (),
        )

    def test_purple_selection_detects_variants_and_normal_colors(self):
        self.assertTrue(list_includes_purple(["kakeraP"]))
        self.assertTrue(list_includes_purple(["kakeraR", "kakeraP2"]))
        self.assertTrue(list_includes_purple(["Kakerap"]))
        self.assertFalse(list_includes_purple(["kakeraR", "kakeraO"]))
        self.assertFalse(list_includes_purple([]))
        self.assertFalse(list_includes_purple(None))

    def test_mk_rolls_use_the_dedicated_mk_selection(self):
        normal = ["kakeraR"]
        chaos = ["kakeraO"]
        perk_eight = ["kakeraW"]
        mk = ["kakeraY"]

        self.assertEqual(
            get_kakera_emoji_targets(
                normal, chaos, perk_eight, mk, is_mk_roll=True,
            ),
            ("kakeraY",),
        )
        # Normal rolls must not leak the MK selection.
        self.assertEqual(
            get_kakera_emoji_targets(
                normal, chaos, perk_eight, mk,
            ),
            ("kakeraR",),
        )

    def test_mk_only_white_and_purple_share_the_same_mk_context(self):
        self.assertIsNone(
            get_regular_kakera_filter_reason(mk_only=True, is_mk_roll=True)
        )
        self.assertEqual(
            get_kakera_emoji_targets(
                ["kakeraR"], ["kakeraO"], ["kakeraY"],
                ["kakeraP", "kakeraW"], is_mk_roll=True,
            ),
            ("kakeraP", "kakeraW"),
        )

    def test_missing_mk_selection_inherits_regular_selection(self):
        self.assertEqual(
            get_kakera_emoji_targets(
                ["kakeraR"], ["kakeraO"], ["kakeraW"], None, is_mk_roll=True,
            ),
            ("kakeraR",),
        )
        # An explicit empty MK selection stays empty instead of restoring
        # every default colour.
        self.assertEqual(
            get_kakera_emoji_targets(
                ["kakeraR"], ["kakeraO"], ["kakeraW"], [], is_mk_roll=True,
            ),
            (),
        )

    def test_perk_eight_marker_still_beats_the_mk_selection(self):
        self.assertEqual(
            get_kakera_emoji_targets(
                ["kakeraR"],
                ["kakeraO"],
                ["kakeraW"],
                ["kakeraY"],
                has_perk_eight_discount=True,
                is_mk_roll=True,
            ),
            ("kakeraW",),
        )

    def test_ouroperk_five_selection_applies_only_to_marked_rolls(self):
        def targets(op5_emojis, **context):
            return get_kakera_emoji_targets(
                ["kakeraR"], ["kakeraO"], ["kakeraW"], ["kakeraY"],
                op5_emojis=op5_emojis, **context,
            )

        self.assertEqual(targets(["kakeraL"], has_op5=True), ("kakeraL",))
        self.assertEqual(targets(["kakeraL"], has_op5=True, is_mk_roll=True), ("kakeraL",))
        self.assertEqual(targets([], has_op5=True), ())
        self.assertEqual(targets(["kakeraL"]), ("kakeraR",))
        # Unchecked override keeps the context the roll had before.
        self.assertEqual(targets(None, has_op5=True), ("kakeraR",))
        self.assertEqual(targets(None, has_op5=True, is_mk_roll=True), ("kakeraY",))
        self.assertEqual(
            targets(["kakeraL"], has_op5=True, has_perk_eight_discount=True),
            ("kakeraW",),
        )

    def test_refreshed_repeated_buttons_prefer_position_over_shared_custom_id(self):
        def button(name, custom_id="shared"):
            return SimpleNamespace(
                emoji=SimpleNamespace(name=name),
                custom_id=custom_id,
            )

        yellow = button("kakeraY")
        first_orange = button("kakeraO")
        second_orange = button("kakeraO")
        rows = [SimpleNamespace(children=[yellow, first_orange, second_orange])]

        resolved = find_refreshed_component_button(
            rows,
            custom_id="shared",
            position=(0, 2),
            emoji_name="kakeraO",
        )
        self.assertIs(resolved, second_orange)

    def test_purple_and_chaos_configuration_semantics(self):
        """Verify exact semantics of only_chaos, collect_purple_kakera, wish_starwish_kakera_only, and kakera_emojis."""
        # Config 1: Reporter setup where only kakeraC is configured in kakera_emojis and chaos_emojis
        kakera_emojis = ["kakeraC"]
        chaos_emojis = ["kakeraC"]

        # Case 1: Ordinary character (not wish, no chaos discount) -> blocked by wish_only and chaos_only
        filter_reason = get_regular_kakera_filter_reason(
            wish_only=True,
            is_wish=False,
            chaos_only=True,
            has_chaos_discount=False,
        )
        self.assertEqual(filter_reason, "character is not wished/starwished")

        # Case 2: Wishlist character without chaos discount -> blocked by chaos_only
        filter_reason = get_regular_kakera_filter_reason(
            wish_only=True,
            is_wish=True,
            chaos_only=True,
            has_chaos_discount=False,
        )
        self.assertEqual(filter_reason, "Chaos Key Only requires 10+ keys on your own roll")

        # Case 3: Starwish character with a Chaos Key -> filter passes
        filter_reason = get_regular_kakera_filter_reason(
            wish_only=True,
            is_wish=True,
            chaos_only=True,
            has_chaos_discount=True,
        )
        self.assertIsNone(filter_reason)

        # Target list for regular roll with chaos discount:
        targets = get_kakera_emoji_targets(
            kakera_emojis,
            chaos_emojis,
            perk_eight_emojis=[],
            mk_emojis=None,
            has_chaos_discount=True,
        )
        self.assertEqual(targets, ("kakeraC",))
        # Ordinary purple is NOT in targets
        self.assertFalse(list_includes_purple(targets))

        # Case 4: If kakera_emojis includes kakeraP, ordinary purple IS in targets and collected
        kakera_emojis_with_purple = ["kakeraC", "kakeraP"]
        targets_with_purple = get_kakera_emoji_targets(
            kakera_emojis_with_purple,
            chaos_emojis,
            perk_eight_emojis=[],
            mk_emojis=None,
            has_chaos_discount=False,
        )
        self.assertTrue(list_includes_purple(targets_with_purple))

    def test_kakera_power_threshold_resolution_normal_vs_chaos(self):
        """Tester set: normal kakeraC: 100, chaos kakeraC: 40.

        Verify Chaos threshold strictly overrides normal kakera threshold and handles
        key variations (space, snake_case, lowercase, chaos fallback).
        """
        from mudae_core.kakera import resolve_kakera_power_threshold

        # Case 1: Exact keys from bug report: 'kakeraC': 100, 'chaos kakeraC': 40
        thresholds_space = {"kakeraC": 100, "chaos kakeraC": 40}
        # For Chaos kakeraC (own roll, chaos_count > 0): must resolve to 40, NOT 100
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_space, "kakeraC", chaos_count=1, is_snipe=False),
            40,
        )
        # For normal kakeraC: must resolve to 100
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_space, "kakeraC", chaos_count=0, is_snipe=False),
            100,
        )
        # For kakeraC2 (animated button emoji): must also strip '2' and match correctly
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_space, "kakeraC2", chaos_count=1, is_snipe=False),
            40,
        )
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_space, "kakeraC2", chaos_count=0, is_snipe=False),
            100,
        )

        # Case 2: Snake case and lowercase variations
        thresholds_snake = {"kakeraC": 100, "chaos_kakera_c": 40}
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_snake, "kakeraC", chaos_count=1, is_snipe=False),
            40,
        )
        thresholds_lower = {"kakeraC": 100, "chaos_kakerac": 40}
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_lower, "kakeraC", chaos_count=1, is_snipe=False),
            40,
        )

        # Case 3: Generic chaos threshold: 'chaos': 40
        thresholds_generic_chaos = {"kakeraC": 100, "chaos": 40}
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_generic_chaos, "kakeraC", chaos_count=1, is_snipe=False),
            40,
        )
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_generic_chaos, "kakeraC", chaos_count=0, is_snipe=False),
            100,
        )

        # Case 4: No chaos threshold specified -> does NOT fall back to normal kakera threshold (returns None)
        thresholds_normal_only = {"kakeraC": 100}
        self.assertIsNone(
            resolve_kakera_power_threshold(thresholds_normal_only, "kakeraC", chaos_count=1, is_snipe=False)
        )

        # Case 5: Snipe (is_snipe=True) -> chaos discount does not apply, uses normal threshold
        self.assertEqual(
            resolve_kakera_power_threshold(thresholds_space, "kakeraC", chaos_count=1, is_snipe=True),
            100,
        )

    def test_chaos_power_threshold_isolation_regression(self):
        """Exact regression test for Chaos power threshold isolation:

        - normal kakeraC @61%, kakeraC=100 -> blocked
        - chaos kakeraC @61%, only kakeraC=100 -> NOT blocked by 100
        - chaos kakeraC @61%, chaos_kakeraC=70 -> blocked
        - chaos kakeraC @75%, chaos_kakeraC=70 -> allowed
        - explicit chaos_kakeraY=80 remains unchanged
        """
        from mudae_core.kakera import resolve_kakera_power_threshold

        def is_blocked(threshold, power):
            return threshold is not None and power < threshold

        # Configuration 1: kakeraC=100, chaos_kakeraY=80 (no explicit Chaos kakeraC threshold)
        thresholds_1 = {
            "kakeraC": 100,
            "chaos_kakeraY": 80,
        }

        # 1. normal kakeraC @61%, kakeraC=100 -> blocked
        thresh_normal = resolve_kakera_power_threshold(thresholds_1, "kakeraC", chaos_count=0, is_snipe=False)
        self.assertEqual(thresh_normal, 100)
        self.assertTrue(is_blocked(thresh_normal, 61))

        # 2. chaos kakeraC @61%, only kakeraC=100 -> NOT blocked by 100 (threshold is None / unconfigured)
        thresh_chaos_c = resolve_kakera_power_threshold(thresholds_1, "kakeraC", chaos_count=1, is_snipe=False)
        self.assertIsNone(thresh_chaos_c)
        self.assertFalse(is_blocked(thresh_chaos_c, 61))

        # 5. explicit chaos_kakeraY=80 remains unchanged
        thresh_chaos_y = resolve_kakera_power_threshold(thresholds_1, "kakeraY", chaos_count=1, is_snipe=False)
        self.assertEqual(thresh_chaos_y, 80)
        self.assertTrue(is_blocked(thresh_chaos_y, 61))
        self.assertFalse(is_blocked(thresh_chaos_y, 85))

        # Configuration 2: kakeraC=100, chaos_kakeraC=70, chaos_kakeraY=80
        thresholds_2 = {
            "kakeraC": 100,
            "chaos_kakeraC": 70,
            "chaos_kakeraY": 80,
        }

        # 3. chaos kakeraC @61%, chaos_kakeraC=70 -> blocked
        thresh_chaos_c_70 = resolve_kakera_power_threshold(thresholds_2, "kakeraC", chaos_count=1, is_snipe=False)
        self.assertEqual(thresh_chaos_c_70, 70)
        self.assertTrue(is_blocked(thresh_chaos_c_70, 61))

        # 4. chaos kakeraC @75%, chaos_kakeraC=70 -> allowed
        self.assertFalse(is_blocked(thresh_chaos_c_70, 75))

    def test_perk_eight_chaos_power_threshold_regression(self):
        """Mandatory regression test for Perk8/Chaos kakera power threshold:

        - Normal kakeraC @29% with kakeraC=60 -> blocked
        - Chaos/Perk8 kakeraC @29%, no chaos-specific C threshold -> not blocked by normal 60
        - Chaos/Perk8 kakeraC @29%, chaos_kakeraC=40 -> blocked
        - Chaos/Perk8 kakeraC @45%, chaos_kakeraC=40 -> allowed
        - Explicit chaos_kakeraY=70 at power66 -> blocked, unchanged
        """
        def is_blocked(threshold, power):
            return threshold is not None and power < threshold

        # Configuration 1: kakeraC=60, chaos_kakeraY=70 (NO explicit chaos_kakeraC threshold)
        thresholds_1 = {
            "kakeraC": 60,
            "chaos_kakeraY": 70,
        }

        # Control 1: Normal kakeraC @29% with kakeraC=60 -> blocked
        thresh_normal = resolve_kakera_power_threshold(
            thresholds_1, "kakeraC", chaos_count=0, has_perk_eight_discount=False, is_snipe=False,
        )
        self.assertEqual(thresh_normal, 60)
        self.assertTrue(is_blocked(thresh_normal, 29))

        # Regression: Chaos/Perk8 kakeraC @29%, no chaos-specific C threshold -> not blocked by normal 60
        thresh_perk8_c = resolve_kakera_power_threshold(
            thresholds_1, "kakeraC", chaos_count=0, has_perk_eight_discount=True, is_snipe=False,
        )
        self.assertIsNone(thresh_perk8_c)
        self.assertFalse(is_blocked(thresh_perk8_c, 29))

        # Control 5: Explicit chaos_kakeraY=70 at power66 -> blocked, unchanged
        thresh_chaos_y = resolve_kakera_power_threshold(
            thresholds_1, "kakeraY", chaos_count=0, has_perk_eight_discount=True, is_snipe=False,
        )
        self.assertEqual(thresh_chaos_y, 70)
        self.assertTrue(is_blocked(thresh_chaos_y, 66))

        # Configuration 2: kakeraC=60, chaos_kakeraC=40, chaos_kakeraY=70
        thresholds_2 = {
            "kakeraC": 60,
            "chaos_kakeraC": 40,
            "chaos_kakeraY": 70,
        }

        # Control 3: Chaos/Perk8 kakeraC @29%, chaos_kakeraC=40 -> blocked
        thresh_perk8_c_40 = resolve_kakera_power_threshold(
            thresholds_2, "kakeraC", chaos_count=0, has_perk_eight_discount=True, is_snipe=False,
        )
        self.assertEqual(thresh_perk8_c_40, 40)
        self.assertTrue(is_blocked(thresh_perk8_c_40, 29))

        # Control 4: Chaos/Perk8 kakeraC @45%, chaos_kakeraC=40 -> allowed
        self.assertFalse(is_blocked(thresh_perk8_c_40, 45))


if __name__ == "__main__":
    unittest.main()
