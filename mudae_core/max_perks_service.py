"""Joins ``max_perks`` to one running account.

The bot file only calls in: where the stock changes, where messages, edits and
reactions arrive, and where other work asks whether the account is busy.
Everything a run needs from the bot is handed in once.
"""

import asyncio

from .max_perks import MaxPerksSettings, MaxPerksUpgrader

SETTING_KEYS = frozenset({
    "auto_max_perks", "max_perks_min_spheres", "max_perks_list", "max_perks_keep_spheres", "max_perks_daily_cap",
})
RUN_WAIT_SECONDS = 180.0
RUN_POLL_SECONDS = 3.0
SETTLE_SECONDS = 4.0
MAKE_WAY_SECONDS = 90.0


class MaxPerksService:
    """``client.max_perks``: when a run is due and who waits for whom.

    ``perk10_first()`` says whether perk 10 is about to run: it goes first.
    """

    LABEL = "Max perks"
    BUTTON = "Maximize perks now"

    def __init__(self, client, *, store, send, click, perk10_first, delay, log, channel, own_names, games, busy, spent):
        self.client = client
        self._delay = delay
        self._log = log
        self._channel = channel
        self._own_names = own_names
        self._games = games
        self._others_busy = busy
        self._perk10_first = perk10_first
        self._spent = spent
        self._asking = False
        self._rolls_wait = 0
        self._task = None
        self._last_skip = None
        self._now_round = getattr(client, "max_perks_now_round", 0)
        self.upgrader = MaxPerksUpgrader(key="", store=store, send=send, click=click, wait=self._delay, log=self._log)

    def signed_in(self, user_id):
        """The account is known now: its state is kept under its user id, and runs may start."""
        self.upgrader.key = str(user_id)
        self.schedule("start")

    # -- settings ------------------------------------------------------------
    def settings(self) -> MaxPerksSettings:
        client = self.client
        return MaxPerksSettings(
            enabled=bool(client.auto_max_perks), min_spheres=client.max_perks_min_spheres,
            list_kind=client.max_perks_list, keep=client.max_perks_keep_spheres, daily_cap=client.max_perks_daily_cap)

    def settings_changed(self, changed):
        """After a saved profile was applied: look at once, and see a press of "Maximize perks now"."""
        if changed & SETTING_KEYS and self.upgrader.key:
            self.upgrader.settings_changed()
            self.schedule("settings changed")
        pressed, self._now_round = self._now_round, getattr(self.client, "max_perks_now_round", 0)
        if self._now_round > pressed and self.upgrader.key:
            self.client.loop.create_task(self.run_now())

    # -- who waits for whom ----------------------------------------------------
    @property
    def holds(self) -> bool:
        """A run is open: rolls and perk 10 wait."""
        return self.upgrader.active and not self._asking

    async def make_way(self) -> bool:
        """Called before a batch of rolls: an open run stops before its next step. False: it is still open."""
        self._rolls_wait += 1
        try:
            waited = 0.0
            while self.upgrader.active:
                if waited >= MAKE_WAY_SECONDS or not await self._delay(0.5):
                    return False
                waited += 0.5
            return True
        finally:
            self._rolls_wait -= 1

    def _busy(self):
        if self._rolls_wait:
            return "rolls are due"
        # The bot's own answer to "is this account busy" counts this run; not for the run itself.
        self._asking = True
        try:
            return self._others_busy()
        finally:
            self._asking = False

    def _wait_to_start(self):
        """Why a run that starts by itself waits (None: it goes on)."""
        return self._busy() or ("perk 10 goes first" if self._perk10_first() else None)

    # -- runs --------------------------------------------------------------------
    def schedule(self, reason):
        if not self.upgrader.key or not self.settings().enabled or self.upgrader.active or self._task is not None:
            return
        self._task = self.client.loop.create_task(self.run(reason))

    async def run(self, reason):
        try:
            waited = 0.0
            while self._wait_to_start() is not None and waited < RUN_WAIT_SECONDS:
                if not await self._delay(RUN_POLL_SECONDS):
                    return
                waited += RUN_POLL_SECONDS
            if not await self._delay(SETTLE_SECONDS):
                return
            channel = await self._channel()
            if channel is None:
                return
            waited = 0.0
            while self.upgrader.others_first(channel) and waited < RUN_WAIT_SECONDS:
                if not await self._delay(RUN_POLL_SECONDS):
                    return
                waited += RUN_POLL_SECONDS
            outcome = await self._run(self.upgrader.maybe_upgrade, channel)
            if outcome.status == "skipped":
                if outcome.reason != self._last_skip:
                    self._last_skip = outcome.reason
                    self._log("{} waits: {} ({}).".format(self.LABEL, outcome.reason, reason), "DEBUG")
                return
            self._last_skip = None
            if outcome.status == "upgraded":
                self._spent()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log("{} error: {}".format(self.LABEL, exc), "ERROR")
        finally:
            self._task = None

    async def run_now(self):
        """The button: works with the switch off."""
        try:
            channel = await self._channel()
            if channel is None:
                self._log("{} {}: not run, no command channel.".format(self.LABEL, self.BUTTON), "WARN")
                return
            outcome = await self._run(self.upgrader.upgrade_now, channel)
            if outcome.status == "ignored":
                self._log("{} {}: press ignored - {}.".format(self.LABEL, self.BUTTON, outcome.reason), "INFO")
                return
            if outcome.status == "upgraded":
                self._spent()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log("{} error: {}".format(self.LABEL, exc), "ERROR")

    def _account(self):
        return {"own_names": [name for name in self._own_names() if name], "prefix": self.client.mudae_prefix,
                "games": self._games}

    def _run(self, start, channel):
        started = []

        def settings():
            started.append(self.settings())
            return started[-1]

        def busy():
            # A run keeps to the settings it started with; other ones end it before the next step.
            # A press that still waits has none yet: it takes those of the moment it starts.
            return self._busy() or ("the settings changed" if started and self.settings() != started[-1] else None)
        return start(channel, settings, own_id=str(getattr(self.client.user, "id", "") or ""),
                     totals=self.client.account_totals, busy=busy, **self._account())

    def on_message(self, message, text):
        if self.upgrader.active or self.upgrader.reader.active:
            self.upgrader.on_message(message, text)
