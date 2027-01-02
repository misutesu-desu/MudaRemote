"""The real bot against a simulated Mudae: one ``$tu`` for each hourly reset, whatever happens.

The simulated Mudae is in ``tests/mudae_sim.py``.
"""
import contextlib
import os
import re
import unittest

import mudae_bot
from tests import mudae_sim
from tests.mudae_sim import HOUR, MUDAE_ID, START, Sim


@contextlib.contextmanager
def simulation(seed=3, accounts=2, minute=9, stock=None, server=None, **preset):
    with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet), Sim(seed) as sim:
        sim.main = sim.server(minute=minute, **(server or {}))
        sim.main.claimable_every = 17
        for number in range(accounts):
            sim.account(sim.main, f"Alt{number}", profile=f"Profile{number}", stock=stock, **preset)
        yield sim


class SimulatedTest(unittest.TestCase):
    def assertOneAnHour(self, sim, tries=1):
        self.assertEqual(sim.errors, [])
        for name, server, player, _data in sim.accounts:
            hours = dict(sim.windows(player, server))
            self.assertLessEqual(max(hours.values(), default=0), tries, (name, hours))
        self.assertEqual(sim.needless(), 0)

    def assertClock(self, sim, server=None, claims=True):
        """Every account of the server waits for the resets Mudae really has."""
        server = server or sim.main
        off = sim.clock.skew
        for bot in sim.bots:
            if bot.server is not server:
                continue
            mudae_bot.advance_client_reset_anchors(bot) if hasattr(mudae_bot, "advance_client_reset_anchors") else None
            rolls = bot.roll_reset_anchor.next_boundary_at_utc.timestamp() - off
            self.assertAlmostEqual((rolls - server.next_roll_reset()) % HOUR, 0, delta=61, msg=bot.player.name)
            if claims:
                self.assertEqual(bot.claim_interval, server.claim_interval)
                claim = bot.claim_reset_anchor.next_boundary_at_utc.timestamp() - off
                step = server.claim_interval * 60
                away = (claim - server.next_claim_reset()) % step
                self.assertLessEqual(min(away, step - away), 61, bot.player.name)

    def assertTruth(self, sim):
        """The accounts know what Mudae knows: rolls, claim right and kakera power."""
        for bot in sim.bots:
            player, server = bot.player, bot.server
            server.settle(player)
            self.assertLessEqual(bot.rolls_left, player.left + player.bonus, player.name)
            self.assertEqual(bot.claim_right_available, sim.clock.now >= player.claimed_until, player.name)
            self.assertAlmostEqual(bot._runtime_get_current_dk_power(), server.power(player), delta=3, msg=player.name)

    def when(self, sim, condition, action):
        """Do ``action`` for each account the moment its player fits ``condition``."""
        waiting = {bot.player.name for bot in sim.bots}

        def look():
            for bot in list(sim.bots):
                if bot.player.name in waiting and condition(bot.player):
                    waiting.discard(bot.player.name)
                    action(bot)
            if waiting:
                sim.at(0.3, look)
        look()

    def empty_hours(self, sim):
        return [player.stats["empty hours"] for _name, _server, player, _data in sim.accounts]


class NightTests(SimulatedTest):
    def test_a_night_with_faults(self):
        with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
            sim = mudae_sim.night(10.0, 3)
        self.addCleanup(sim.__exit__, None, None, None)
        self.assertOneAnHour(sim, tries=2)
        rows = sim.report()
        self.assertLessEqual(sum(row[1] for row in rows), 7 * 13)
        self.assertGreaterEqual(sum(row[4] for row in rows), 720)
        self.assertGreaterEqual(sum(row[6] for row in rows), 21)
        self.assertGreaterEqual(sum(row[10] for row in rows), 40)
        self.assertEqual(sum(row[11] for row in rows), 0)
        self.assertEqual(sim.lines("Deferring"), [])
        self.assertLess(len(sim.lines("Coalesced")), 40)
        self.assertEqual(len(sim.lines("Sending $tu")), sum(row[1] for row in rows))


class RhythmTests(SimulatedTest):
    def test_a_quiet_day_is_one_for_each_reset(self):
        with simulation(accounts=3) as sim:
            sim.start_accounts()
            sim.hours(8)
            self.assertOneAnHour(sim)
            self.assertEqual([len(player.tu_times) for _n, _s, player, _d in sim.accounts], [9, 9, 9])
            for number in range(1, 9):
                moments = sorted(player.tu_times[number] for _n, _s, player, _d in sim.accounts)
                self.assertGreater(moments[1] - moments[0], 1.0)
                self.assertGreater(moments[2] - moments[1], 1.0)

    def test_saved_rolls_and_the_rolls_item_cost_none(self):
        with simulation(stock=dict(us_stock=60, rolls_items=4), auto_us_enabled=True, auto_rolls_enabled=True) as sim:
            sim.main.lose_tick, sim.main.claimable_every = 0.5, 0
            sim.start_accounts()
            sim.hours(6)
            self.assertOneAnHour(sim)
            for _name, _server, player, _data in sim.accounts:
                self.assertEqual((player.stats["us taken"], player.stats["item taken"]), (60, 4))
                self.assertEqual(player.lost_rolls, 0)

    def test_a_restored_claim_is_used_without_the_tick(self):
        """$rt whose ✅ got lost: the next claim tells whether it was given."""
        with simulation() as sim:
            sim.main.lose_tick, sim.main.claimable_every = 1.0, 4
            sim.start_accounts()
            sim.run(9 * 60 + 5 * 60)
            self.assertOneAnHour(sim)
            for _name, _server, player, _data in sim.accounts:
                self.assertEqual(player.stats["rt"], 1)
                self.assertGreaterEqual(player.stats["claims"], 2)
                self.assertEqual(player.stats["claims refused"], 0)

    def test_restarts_and_reconnects_within_the_hour(self):
        with simulation() as sim:
            sim.start_accounts()
            for number in range(8):
                sim.run(0.4 * HOUR)
                if number % 2:
                    sim.restart_app(20)
                else:
                    for bot in sim.bots:
                        sim.reconnect(bot, 5)
            sim.hours(1)
            self.assertOneAnHour(sim)

    def test_a_restart_goes_on_from_what_was_counted(self):
        with simulation(accounts=3, stock=dict(us_stock=200), auto_us_enabled=True, auto_us_limit=20,
                        kakera_reaction_snipe_mode=False) as sim:
            sim.main.kakera_every, sim.main.claimable_every = 4, 29
            sim.start_accounts()
            sim.run(5 * 60)
            for _ in range(16):
                counted = [bot.rolls_left for bot in sim.bots]
                sim.restart_app(5)
                sim.run(2)
                self.assertEqual([bot.rolls_left for bot in sim.bots], counted)
                sim.run(60)
                self.assertTruth(sim)
                sim.run(11 * 60)
            self.assertOneAnHour(sim)
            for _name, _server, player, _data in sim.accounts:
                self.assertEqual((player.stats["claims refused"], player.stats["limit"]), (0, 0))
                self.assertGreaterEqual(player.stats["claims"], 1)
                self.assertGreaterEqual(player.stats["kakera"], 1)
                pulled = {}
                for at, name, text in sim.main.sent:
                    if name == player.name and text.startswith("$us "):
                        hour = int((at - START - 9 * 60) // HOUR)
                        pulled[hour] = pulled.get(hour, 0) + int(text.split()[1])
                self.assertEqual(max(pulled.values()), 20)

    def test_killed_between_saved_rolls_and_the_answer(self):
        """$us went out and the app was gone before its tick: they are rolled, not asked for again."""
        with simulation(accounts=1, stock=dict(us_stock=200), auto_us_enabled=True, auto_us_limit=20) as sim:
            sim.main.claimable_every = 0
            sim.start_accounts()
            while not sim.accounts[0][2].stats["us taken"]:
                sim.run(0.05)
            sim.restart_app(5)
            sim.run(5 * 60)
            player = sim.accounts[0][2]
            self.assertEqual((player.stats["us taken"], player.stats["rolls"], player.stats["limit"]), (20, 30, 0))

    def test_another_account_in_the_place_starts_afresh(self):
        """The first account of a profile was taken out: its place now belongs to another player."""
        with simulation(accounts=0) as sim:
            sim.main.claimable_every = 0
            sim.account(sim.main, "Alt0", profile="Both", index=1)
            sim.start_accounts()
            sim.run(15 * 60)
            sim.stop_accounts()
            player = sim.account(sim.main, "Fresh", profile="Both", index=1)
            del sim.accounts[0]
            sim.restart_app(5)
            sim.run(5 * 60)
            self.assertEqual((len(player.tu_times), player.stats["rolls"]), (1, 10))

    def test_a_vote_is_used_in_the_next_hour(self):
        with simulation(accounts=1, auto_rolls_enabled=True) as sim:
            sim.main.claimable_every = 0
            sim.start_accounts()
            player = sim.accounts[0][2]
            sim.at(40 * 60, lambda: setattr(player, "rolls_items", 1))  # voted on the website: nobody sees it
            sim.hours(1.4)
            self.assertEqual(player.stats["item taken"], 1)
            self.assertOneAnHour(sim)

    def test_p_is_never_too_early(self):
        for seed in (1, 2):
            with self.subTest(seed=seed), simulation(
                    seed, stock=dict(p_ready_at=START), auto_p_enabled=True) as sim:
                sim.start_accounts()
                sim.hours(9)
                for _name, _server, player, _data in sim.accounts:
                    self.assertEqual(player.stats["p refused"], 0)
                    self.assertGreaterEqual(player.stats["p"], 4)

    def test_a_check_by_hand_serves_the_hour(self):
        with simulation(accounts=1) as sim:
            sim.start_accounts()
            bot = sim.bots[0]  # the person types just after the reset, and once in the middle of an hour
            sim.at(9 * 60 + 2, sim.by_hand, bot, "$tu")
            sim.at(100 * 60, sim.by_hand, bot, "$tu")
            sim.hours(3)
            self.assertOneAnHour(sim)
            self.assertEqual([round((at - START) / 60) for at in bot.player.tu_times], [0, 70, 130])

    def test_the_check_at_once_always_goes_out(self):
        with simulation(accounts=1) as sim:
            sim.start_accounts()
            bot = sim.bots[0]
            sim.at(40 * 60, lambda: bot._request_forced_status_check())
            sim.hours(2)
            times = [round((at - START) / 60) for at in bot.player.tu_times]
            self.assertEqual(len(times), 4, times)
            self.assertIn(40, times)

    def test_slash_goes_through_the_same_ceiling(self):
        for status in (None, 500, 400):
            with self.subTest(status=status), simulation(use_slash_rolls=True) as sim:
                if status is not None:
                    sim.main.slash_fails = [(START + 1.9 * HOUR, START + 3.9 * HOUR, status)]
                sim.start_accounts()
                sim.hours(5)
                self.assertOneAnHour(sim)
                self.assertGreater(sim.accounts[0][2].stats["slash"], 10)


class SilenceTests(SimulatedTest):
    def quiet(self, kind, *window, tries=2, hours=8):
        with simulation() as sim:
            getattr(sim.main, kind).append((START + 2.5 * HOUR, START + 4.5 * HOUR, *window))
            sim.start_accounts()
            sim.hours(hours)
            self.assertOneAnHour(sim, tries)
            for _name, _server, player, _data in sim.accounts:
                after = [start for start in player.tu_windows if start >= START + 5 * HOUR]
                self.assertEqual(len(after), 3)
            return self.empty_hours(sim)

    def test_mudae_is_down(self):
        self.assertLessEqual(max(self.quiet("down")), 2)

    def test_only_tu_goes_unanswered(self):
        self.assertEqual(max(self.quiet("mute_tu")), 0)

    def test_maintenance(self):
        self.assertLessEqual(max(self.quiet("maintenance")), 2)

    def test_no_answer_at_all_since_the_app_was_opened(self):
        """The whole hour is rolled, though nothing is known but Mudae's usual ten."""
        for kind in ("mute_tu", "down"):
            with self.subTest(kind=kind, start="new"), simulation() as sim:
                sim.run(15 * 60)
                getattr(sim.main, kind).append((sim.clock.now, sim.clock.now + 8 * 60))
                sim.main.claimable_every = 0
                sim.start_accounts()
                sim.run(50 * 60)
                self.assertOneAnHour(sim, 2)
                self.assertEqual([player.stats["rolls"] for _n, _s, player, _d in sim.accounts], [10, 10])
            with self.subTest(kind=kind, start="again"), simulation() as sim:
                sim.main.claimable_every = 0
                sim.start_accounts()
                sim.run(40 * 60)
                before = [player.stats["rolls"] for _n, _s, player, _d in sim.accounts]
                sim.stop_accounts()
                sim.run(31 * 60)
                getattr(sim.main, kind).append((sim.clock.now, sim.clock.now + 8 * 60))
                sim.restart_app(1)
                sim.run(50 * 60)
                self.assertOneAnHour(sim, 2)
                self.assertEqual([player.stats["rolls"] for _n, _s, player, _d in sim.accounts],
                                 [count + 10 for count in before])

    def cut_short(self, kind, minutes, condition, **preset):
        with simulation(**preset) as sim:
            sim.main.claimable_every = 0
            sim.start_accounts()
            sim.run(65 * 60)
            self.when(sim, condition, lambda bot: getattr(sim.main, kind).append(
                (sim.clock.now, sim.clock.now + minutes * 60)))
            sim.hours(2)
            self.assertOneAnHour(sim)
            for _name, server, player, _data in sim.accounts:
                server.settle(player)
                self.assertEqual((player.lost_rolls, player.lost_bonus), (0, 0), player.name)

    def test_maintenance_in_the_middle_of_a_batch(self):
        self.cut_short("maintenance", 11, lambda player: player.left == 5)

    def test_maintenance_in_the_middle_of_saved_rolls(self):
        self.cut_short("maintenance", 11, lambda player: player.bonus == 12, stock=dict(us_stock=100),
                       auto_us_enabled=True, auto_us_limit=20)

    def test_saved_rolls_of_the_old_hour_do_not_spoil_the_new_one(self):
        """The rest is gone with the reset; «limited» to it does not mean there are no saved rolls."""
        with simulation(stock=dict(us_stock=100), auto_us_enabled=True, auto_us_limit=20) as sim:
            sim.main.claimable_every = 0
            sim.start_accounts()
            sim.run(65 * 60)
            self.when(sim, lambda player: player.bonus == 12, lambda bot: sim.main.maintenance.append(
                (sim.clock.now, sim.clock.now + 62 * 60)))
            sim.run(120 * 60)
            self.assertEqual([player.stats["us taken"] for _n, _s, player, _d in sim.accounts], [80, 80])

    def test_silence_before_the_last_rolls(self):
        """Too few open rolls to call it silence at once: the repeated ones tell."""
        for left in (1, 2, 4):
            with self.subTest(left=left):
                self.cut_short("down", 7, lambda player: player.left == left)

    def test_a_slow_answer_is_waited_for(self):
        self.assertEqual(max(self.quiet("slow_tu", 14, tries=1)), 0)


class MovedClockTests(SimulatedTest):
    """An admin changes the timers: one reading is enough, and at most that one hour is lost."""

    def moved(self, change, *, at=2.6, hours=8, minute=9, setup=None, empty=1, claims=True, news=None, **preset):
        with simulation(minute=minute, **preset) as sim:
            sim.start_accounts()
            sim.at(at * HOUR, change, sim)
            if setup is not None:
                setup(sim)
            sim.hours(hours)
            self.assertOneAnHour(sim)
            self.assertClock(sim, claims=claims)
            self.assertLessEqual(max(self.empty_hours(sim)), empty)
            for _name, _server, player, _data in sim.accounts:
                self.assertEqual(player.stats["claims refused"], 0)
            lines = sim.lines("Rolls now reset at")
            if news is not None:
                self.assertEqual(lines, news)

    def test_forward(self):
        news = ["Rolls now reset at :42 (was :09)."]
        self.moved(lambda sim: sim.main.change(minute=42), news=news)
        self.moved(lambda sim: sim.main.change("$setinterval 42", minute=42), news=news)

    def test_back(self):
        news = ["Rolls now reset at :09 (was :42)."]
        self.moved(lambda sim: sim.main.change(minute=9), minute=42, news=news)
        self.moved(lambda sim: sim.main.change("$setinterval 9", minute=9), minute=42, news=news)

    def test_over_the_edge_of_the_hour(self):
        self.moved(lambda sim: sim.main.change(minute=2), minute=58, news=["Rolls now reset at :02 (was :58)."])

    def test_while_rolling(self):
        self.moved(lambda sim: sim.main.change("$setinterval 42", minute=42), at=2 + 9.4 / 60)

    def test_while_paused(self):
        def pause(sim):
            sim.at(2.4 * HOUR, lambda: [mudae_bot.set_client_paused(bot, True) for bot in sim.bots])
            sim.at(4.4 * HOUR, lambda: [mudae_bot.set_client_paused(bot, False) for bot in sim.bots])
        self.moved(lambda sim: sim.main.change(minute=42), setup=pause, empty=3)

    def test_while_the_app_was_closed(self):
        with simulation() as sim:
            sim.start_accounts()
            sim.hours(2.5)
            sim.stop_accounts()
            sim.main.change(minute=42)
            sim.restart_app(20 * 60)
            sim.hours(4)
            self.assertOneAnHour(sim)
            self.assertClock(sim)
            self.assertLessEqual(max(self.empty_hours(sim)), 1)

    def test_a_typed_minute_stays(self):
        with simulation(server_reset_minute=9) as sim:
            sim.start_accounts()
            sim.at(2.6 * HOUR, lambda: sim.main.change(minute=42))
            sim.hours(8)
            self.assertOneAnHour(sim)
            self.assertEqual([bot.server_reset_minute for bot in sim.bots], [9, 9])

    def test_claims_come_more_often_or_more_rarely(self):
        self.moved(lambda sim: sim.main.change(claim_interval=120))
        self.moved(lambda sim: sim.main.change(claim_interval=600), hours=16)

    def test_the_hour_of_the_claim_reset(self):
        self.moved(lambda sim: sim.main.change(claim_hour=1))
        self.moved(lambda sim: sim.main.change("$shifthour 1", claim_hour=1))

    def test_two_servers_are_kept_apart(self):
        with simulation(accounts=1) as sim:
            other = sim.server(guild_id=2, channel_id=456, minute=33)
            sim.account(other, "Beta", profile="Beta")
            sim.start_accounts()
            sim.at(2.6 * HOUR, lambda: sim.main.change("$setinterval 42", minute=42))
            sim.hours(6)
            self.assertOneAnHour(sim)
            self.assertClock(sim)
            self.assertClock(sim, other)
            self.assertEqual(len(sim.lines("Rolls now reset at", "Beta")), 0)

    def test_somebodys_daily_is_no_rolls_reset(self):
        """A player who hides the rolls reset asks twice: his $daily timer is not the server's hour."""
        with simulation() as sim:
            for minute in (144, 147):
                sim.at(minute * 60, sim.main.post, MUDAE_ID, "Mudae",
                       "**Zed**, you __can__ claim right now!\nYou have **4** rolls left.\n"
                       f"$rt is available!\nPower: **80%**\nNext $daily reset in **{180 - minute}** min.")
            sim.start_accounts()
            sim.hours(5)
            self.assertOneAnHour(sim)
            self.assertClock(sim)
            self.assertEqual(sim.lines("Rolls now reset at"), [])

    def test_an_answer_that_hides_the_rolls_reset(self):
        """$tuarrange took it out, or put it above the rolls: the hour's rhythm stays."""
        def without(text, _timer):
            return text

        def above(text, timer):
            first, rest = text.split("\n", 1)
            return f"{first}\n{timer.strip()}\n{rest}"

        for change in (without, above):
            with self.subTest(change.__name__), simulation() as sim:
                sim.main.claimable_every, whole = 0, sim.main.status_text

                def status_text(player):
                    text = whole(player)
                    timer = re.search(r" Next rolls reset in \S+ min\.", text).group(0)
                    return change(text.replace(timer, ""), timer)
                sim.main.status_text = status_text
                sim.start_accounts()
                sim.hours(8)
                self.assertOneAnHour(sim)
                self.assertClock(sim)
                self.assertEqual([player.lost_rolls for _n, _s, player, _d in sim.accounts], [0, 0])
                self.assertEqual(sim.lines("Rolls now reset at"), [])
                self.assertEqual(len(sim.lines("missing the 'rollsreset'", "Alt0")), change is without)

    def test_a_false_reading_moves_nothing(self):
        with simulation() as sim:
            sim.start_accounts()
            sim.at(2.5 * HOUR, lambda: sim.main.post(
                MUDAE_ID, "Mudae", "**Alt0**, the roulette is limited to 10 uses per hour. **3** min left."))
            sim.hours(5)
            self.assertOneAnHour(sim)
            self.assertClock(sim)
            self.assertEqual(sim.lines("Rolls now reset at"), [])

    def test_a_wrong_phone_clock_does_no_harm(self):
        for skew in (420.0, -3900.0):
            with self.subTest(skew=skew), simulation() as sim:
                sim.clock.skew = skew
                sim.start_accounts()
                sim.hours(5)
                self.assertOneAnHour(sim)
                self.assertClock(sim)
                self.assertEqual(max(self.empty_hours(sim)), 0)


if __name__ == "__main__":
    unittest.main()
