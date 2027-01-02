"""Joins ``harem_give`` to one running account.

Every account has one: on an alt it starts the gives, on the main it answers
them. Each account runs in its own thread with its own event loop, so the
main's messages are handed over to the main's loop.
"""

import asyncio
import random

from .harem_give import HAREM_GIVE_DEFAULTS, HaremGiver, HaremGiveSettings

SETTING_KEYS = frozenset(HAREM_GIVE_DEFAULTS)
RUN_WAIT_SECONDS = 180.0
RUN_POLL_SECONDS = 3.0
ANSWER_TIMEOUT_SECONDS = 30.0


class RunningMain:
    """The main account as the alt sees it."""

    def __init__(self, service, user_id):
        self._service = service
        self.user_id = str(user_id)

    def busy_reason(self):
        return self._service.receiver_busy_reason()

    def hold(self, on):
        self._service.hold(on)

    async def answer(self, channel_id, text):
        loop = self._service.client.loop
        if loop is asyncio.get_running_loop():
            return await self._service.answer(channel_id, text)
        future = asyncio.run_coroutine_threadsafe(self._service.answer(channel_id, text), loop)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=ANSWER_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            return None


class HaremGiveService:
    """``client.harem_give``. ``accounts()`` lists the running clients of this app."""

    def __init__(self, client, *, send, delay, log, channel, own_names, busy, wake, accounts):
        self.client = client
        self.giver = None
        self._send = send
        self._delay = delay
        self._log_line = log
        self._channel = channel
        self._own_names = own_names
        self._others_busy = busy
        self._wake = wake
        self._accounts = accounts
        self._answering = False
        self._task = None
        self._last_skip = None

    def _log(self, message, level):
        self._log_line(message.encode("ascii", "backslashreplace").decode("ascii"), level)

    def signed_in(self, user_id, *, store, click):
        """The account is known now: its state is kept under its user id, and it may give and receive."""
        self.giver = HaremGiver(key=str(user_id), store=store, send=self._send, click=click, wait=self._delay,
                                log=self._log)

    # -- settings ------------------------------------------------------------
    def settings(self) -> HaremGiveSettings:
        return HaremGiveSettings.from_preset({key: getattr(self.client, key) for key in SETTING_KEYS})

    def settings_changed(self, changed):
        if changed & (SETTING_KEYS | {"main_account_id"}):
            self.schedule("settings changed")

    # -- who waits for whom ----------------------------------------------------
    @property
    def holds(self) -> bool:
        """Rolls, $tu and perk 10 wait: Mudae waits for the next word of this account."""
        return self._answering or (self.giver is not None and self.giver.active)

    def hold(self, on):
        """Called by the alt, from its own thread, around the main's answer."""
        if self._answering == on:
            return
        self._answering = on
        if not on:
            try:
                self.client.loop.call_soon_threadsafe(self._wake)
            except (AttributeError, RuntimeError):
                pass  # the main is stopping

    def receiver_busy_reason(self):
        if self.giver is None:
            return "still starting"
        if self.giver.active:
            return "giving harem pages"
        return self._others_busy()

    def _main_id(self):
        return str(getattr(self.client, "main_account_id", "") or "").strip()

    def _own_id(self):
        return str(getattr(self.client.user, "id", "") or "")

    def running_main(self):
        main_id = self._main_id()
        for other in self._accounts():
            service = getattr(other, "harem_give", None)
            if other is self.client or service is None or service.giver is None:
                continue
            if main_id and service._own_id() == main_id:
                return RunningMain(service, main_id)
        return None

    # -- the main's side -------------------------------------------------------
    async def answer(self, channel_id, text):
        """Runs on this account's own loop."""
        channel = self.client.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self.client.fetch_channel(int(channel_id))
            except Exception as error:
                self._log("Harem give: the main cannot open the alt's channel ({}).".format(type(error).__name__), "WARN")
                return None
        self._log("Harem give: answering {} to the alt's $give.".format(text), "INFO")
        return await self._send(channel, text)

    def answered_by_hand(self, channel_id):
        """The player typed y, n or $exit with this account: nothing more is sent for that question."""
        if self.giver is None:
            return
        self.giver.answered_by_hand(channel_id)
        own_id = self._own_id()
        for other in self._accounts():
            service = getattr(other, "harem_give", None)
            if service is not None and service.giver is not None and service._main_id() == own_id:
                service.giver.answered_by_hand(channel_id)

    # -- runs --------------------------------------------------------------------
    def schedule(self, reason):
        if self.giver is None or self.giver.active or self._task is not None or not self.client.auto_give_harem:
            return
        self._task = self.client.loop.create_task(self.run_harem_give(reason))

    async def run_harem_give(self, reason):
        try:
            # A run keeps to the settings it started with; other ones end it before its next step.
            settings, main_id = self.settings(), self._main_id()
            main = self.running_main()

            def busy():
                if (self.settings(), self._main_id()) != (settings, main_id):
                    return "the settings changed"
                return self._others_busy()

            def skipped():
                return self.giver.blocker(settings, own_id=self._own_id(), main_id=main_id, partner=main)

            waited = 0.0
            while skipped() is None and waited < RUN_WAIT_SECONDS and (busy() or main.busy_reason()):
                if not await self._delay(RUN_POLL_SECONDS):
                    return
                waited += RUN_POLL_SECONDS
            if skipped() is None:
                if not await self._delay(2.0 + random.uniform(0.2, 1.0)):
                    return
                channel = await self._channel()
                if channel is None:
                    return
                outcome = await self.giver.maybe_give(
                    channel, settings, own_id=self._own_id(), own_names=self._own_names(), main_id=main_id,
                    partner=main, prefix=self.client.mudae_prefix, busy=busy)
                self._wake()
                why = outcome.reason if outcome.status == "skipped" else None
            else:
                why = skipped()
            # The minutes in a waiting reason change each time; the line is worth one look.
            kind = (why or "").split(" about ")[0]
            if kind and kind != self._last_skip:
                self._log("Harem give waits: {} ({}).".format(why, reason), "DEBUG")
            self._last_skip = kind
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._log("Harem give error: {}".format(error), "ERROR")
        finally:
            self._task = None

    # -- events --------------------------------------------------------------------
    def on_message(self, message, text):
        if self.giver is not None and self.giver.active:
            self.giver.on_message(message, text)

    def on_edit(self, message):
        if self.wants_edit(message):
            self.giver.on_edit(message)

    def wants_edit(self, message):
        return self.giver is not None and self.giver.reader.wants_edit(message)

    def watching(self, message_id):
        return self.giver is not None and self.giver.reader.watching(message_id)

    def on_refused(self, message_id):
        if self.giver is not None:
            self.giver.on_refused(message_id)
