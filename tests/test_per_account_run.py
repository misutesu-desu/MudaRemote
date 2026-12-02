"""Per-account Run/Stop on Home: start or stop the main or one alt while the others keep their state.

Bridge (mudae_core.ui_bridge), PC runtime (mudae_core.pc_host.PcRuntime), Android glue
(android_bridge.start / stop_profiles) and the engine's mobile stop (mudae_bot). Fakes and
made-up ids only; tokens are assembled at run time.
"""
import copy
import json
import os
import shutil
import tempfile
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest import mock

from mudae_core.account_roles import account_run_note
from mudae_core.pc_host import PcRuntime
from mudae_core.ui_bridge import UiBridge
from tests.test_pc_host import FakeManager
from tests.test_ui_bridge import SCHEMA, TOKEN_A, TOKEN_B, TOKEN_C, FakeStore, FakeRuntime, stored_profile

MAIN, NIGHT = "Main garden", "Night shift"
# RuntimeManager instance ids: the preset name with dashes, then the account number.
IID = "Main-garden"


class AccountRuntime(FakeRuntime):
    """A runtime that can run single accounts: it reports which accounts of each profile run."""

    def __init__(self):
        super().__init__()
        self.accounts = {}
        self.account_stops = []

    def stop_accounts(self, name, indexes):
        self.account_stops.append((name, list(indexes)))

    def run(self, **accounts):
        """run(Main_garden=[2]) -> those accounts run; the service is RUNNING."""
        self.accounts = {name.replace("_", " "): list(v) for name, v in accounts.items() if v}
        self.active = {name: len(v) for name, v in self.accounts.items()}
        self.service = "RUNNING" if self.active else "STOPPED"

    def snapshot(self):
        return {"service": self.service, "active": dict(self.active), "accounts": copy.deepcopy(self.accounts)}


class BridgeAccountTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore(OrderedDict((
            ("Main garden", stored_profile(tokens=[TOKEN_B])),
            ("Night shift", stored_profile()),
        )), {"Main garden": TOKEN_A, "Night shift": TOKEN_C})
        self.runtime = AccountRuntime()
        self.now = [1000.0]
        self.bridge = self.make()

    def make(self):
        return UiBridge(self.store, self.runtime, schema=SCHEMA, clock=lambda: self.now[0])

    def ok(self, method, **params):
        reply = json.loads(self.bridge.call(json.dumps({"v": 1, "id": 1, "method": method, "params": params})))
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def err(self, method, **params):
        reply = json.loads(self.bridge.call(json.dumps({"v": 1, "id": 1, "method": method, "params": params})))
        self.assertFalse(reply["ok"], reply)
        return reply["error"]

    def accounts(self, pid=MAIN):
        return [a["state"] for a in self.ok("runtime.status")["profiles"][pid]["accounts"]]

    def test_the_page_sees_the_methods_only_when_the_runtime_can_run_one_account(self):
        self.assertIn("runtime.start_account", self.ok("hello")["capabilities"])
        self.assertIn("runtime.stop_account", self.ok("hello")["capabilities"])
        old = UiBridge(self.store, FakeRuntime(), schema=SCHEMA)
        caps = json.loads(old.call(json.dumps({"v": 1, "id": 1, "method": "hello", "params": {}})))["result"]["capabilities"]
        self.assertNotIn("runtime.start_account", caps)

    def test_start_one_alt_alone_then_the_main_then_stop_the_main(self):
        result = self.ok("runtime.start_account", id=MAIN, index=2)
        self.assertEqual(result, {"accepted": True, "id": MAIN, "index": 2})
        profiles, tokens = self.runtime.started[-1]
        self.assertEqual(list(profiles), ["Main garden"])
        self.assertEqual(profiles["Main garden"]["_run_accounts"], [2])
        self.assertNotIn("tokens", profiles["Main garden"])
        self.assertEqual(json.loads(tokens["Main garden"]), [TOKEN_A, TOKEN_B], "every token, so index 2 is the alt")
        status = self.ok("runtime.status")["profiles"][MAIN]
        self.assertEqual(status["state"], "starting")
        self.assertEqual([a["state"] for a in status["accounts"]], ["stopped", "starting"])

        self.runtime.run(Main_garden=[2])
        status = self.ok("runtime.status")["profiles"][MAIN]
        self.assertEqual((status["state"], status["running"], status["total"]), ("running", 1, 2))
        self.assertEqual([a["state"] for a in status["accounts"]], ["stopped", "running"])

        # double tap: nothing new is started
        count = len(self.runtime.started)
        self.assertEqual(self.ok("runtime.start_account", id=MAIN, index=2)["reason"], "already_running")
        self.assertEqual(len(self.runtime.started), count)

        # profile-level Start on a partly running profile starts only the missing account
        result = self.ok("runtime.start", ids=[MAIN])
        self.assertEqual(result["accepted"], [MAIN])
        self.assertEqual(self.runtime.started[-1][0]["Main garden"]["_run_accounts"], [1])
        self.assertEqual(self.accounts(), ["starting", "running"])
        self.runtime.run(Main_garden=[1, 2])
        self.assertEqual(self.accounts(), ["running", "running"])
        self.assertEqual(self.ok("runtime.start", ids=[MAIN])["skipped"], [{"id": MAIN, "reason": "already_running"}])

        # stop the main only: the alt keeps running
        self.assertTrue(self.ok("runtime.stop_account", id=MAIN, index=1)["accepted"])
        self.assertEqual(self.runtime.account_stops, [("Main garden", [1])])
        self.assertEqual(self.runtime.stopped, [])
        self.assertEqual(self.accounts(), ["stopping", "running"])
        self.assertEqual(self.ok("runtime.stop_account", id=MAIN, index=1)["accepted"], True, "still running: harmless again")
        self.runtime.run(Main_garden=[2])
        self.assertEqual(self.accounts(), ["stopped", "running"])
        self.assertEqual(self.ok("runtime.stop_account", id=MAIN, index=1)["reason"], "not_running")
        self.assertEqual(len(self.runtime.account_stops), 2)

    def test_stopping_the_last_running_account_is_the_profile_stop(self):
        self.runtime.run(Main_garden=[2], Night_shift=[1])
        self.ok("runtime.stop_account", id=MAIN, index=2)
        self.assertEqual(self.runtime.stopped[-1], ["Main garden"])
        self.assertEqual(self.runtime.account_stops, [])
        self.assertEqual(self.ok("runtime.status")["profiles"][MAIN]["state"], "stopping")
        self.runtime.run(Main_garden=[2])
        self.ok("runtime.stop_account", id=MAIN, index=2)
        self.assertIsNone(self.runtime.stopped[-1], "the only running profile: the full stop")

    def test_stop_all_and_start_all_still_work_with_mixed_states(self):
        self.runtime.run(Main_garden=[2])
        result = self.ok("runtime.start", ids=[MAIN, NIGHT])
        self.assertEqual(result["accepted"], [MAIN, NIGHT])
        started = self.runtime.started[-1][0]
        self.assertEqual(started["Main garden"]["_run_accounts"], [1])
        self.assertNotIn("_run_accounts", started["Night shift"], "a stopped profile starts every account")
        self.ok("runtime.stop", all=True)
        self.assertIsNone(self.runtime.stopped[-1])

    def test_state_survives_a_page_reload(self):
        self.runtime.run(Main_garden=[2])
        again = self.make()
        status = json.loads(again.call(json.dumps({"v": 1, "id": 2, "method": "runtime.status", "params": {}})))["result"]
        self.assertEqual([a["state"] for a in status["profiles"][MAIN]["accounts"]], ["stopped", "running"])
        self.assertEqual(status["profiles"][MAIN]["running"], 1)

    def test_bad_requests_and_accounts_without_a_token(self):
        self.assertEqual(self.err("runtime.start_account", id=MAIN, index=0)["code"], "invalid")
        self.assertEqual(self.err("runtime.start_account", id=MAIN, index="2")["code"], "invalid")
        self.assertEqual(self.err("runtime.start_account", id=MAIN, index=3)["code"], "not_found")
        self.assertEqual(self.err("runtime.stop_account", id="pNOPE", index=1)["code"], "not_found")
        self.store.tokens.pop("Night shift")
        self.assertEqual(self.ok("runtime.start_account", id=NIGHT, index=1)["reason"], "no_token")
        self.assertEqual(self.accounts(NIGHT), ["no_token"])
        self.assertEqual(self.runtime.started, [])

    def test_pending_start_expires_when_nothing_comes_up(self):
        self.ok("runtime.start_account", id=MAIN, index=2)
        self.runtime.service = "STARTING"
        self.assertEqual(self.accounts(), ["stopped", "starting"])
        self.now[0] += 200
        self.assertEqual(self.accounts(), ["stopped", "stopped"])

    def test_an_older_runtime_without_account_lists_keeps_profile_level_states(self):
        runtime = FakeRuntime()
        bridge = UiBridge(self.store, runtime, schema=SCHEMA)
        runtime.service, runtime.active = "RUNNING", {"Main garden": 2}
        status = json.loads(bridge.call(json.dumps({"v": 1, "id": 1, "method": "runtime.status", "params": {}})))["result"]
        self.assertEqual([a["state"] for a in status["profiles"][MAIN]["accounts"]], ["running", "running"])
        reply = json.loads(bridge.call(json.dumps({"v": 1, "id": 1, "method": "runtime.start", "params": {"ids": [MAIN]}})))
        self.assertEqual(reply["result"]["skipped"], [{"id": MAIN, "reason": "already_running"}])


class NoteTests(unittest.TestCase):
    def test_one_line_only_when_the_main_stops_and_alts_keep_running(self):
        line = account_run_note([1], [2])
        self.assertIn("Main stopped", line)
        self.assertIn("alt 1 keeps running", line)
        self.assertIn("Main Account ID", line)
        self.assertIn("alt 1, alt 2 keep running", account_run_note([1], [3, 2]))
        self.assertIsNone(account_run_note([2], [1]), "an alt stopped alone needs no line")
        self.assertIsNone(account_run_note([1], []), "nothing left running")
        self.assertIsNone(account_run_note([1], [1, 2]))


class PcRuntimeAccountTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="pc-acc-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.log = os.path.join(self.folder, "pc.log")
        self.manager = FakeManager()
        self.runtime = PcRuntime(log_path=self.log, manager=self.manager)
        self.data = {"min_kakera": 1}
        self.tokens = {"Main garden": json.dumps([TOKEN_A, TOKEN_B])}

    def settle(self):
        for worker in self.runtime.stoppers:
            worker.join(5)

    def test_one_account_starts_and_stops_alone(self):
        self.runtime.start({"Main garden": dict(self.data, _run_accounts=[2])}, self.tokens)
        self.assertEqual(len(self.manager.single), 1)
        name, payload, credentials, iid = self.manager.single[0]
        self.assertEqual((name, iid), ("Main garden #2", IID + "-2"))
        self.assertEqual((payload["_account_index"], payload["_account_count"]), (2, 2))
        self.assertEqual(payload["_source_preset_name"], "Main garden")
        self.assertNotIn("_run_accounts", payload)
        self.assertEqual(credentials, {"token": TOKEN_B})
        self.assertEqual(self.runtime.snapshot()["accounts"], {"Main garden": [2]})

        self.runtime.start({"Main garden": dict(self.data, _run_accounts=[2])}, self.tokens)
        self.assertEqual(len(self.manager.single), 1, "a double tap starts nothing")

        self.runtime.start({"Main garden": dict(self.data)}, self.tokens)  # profile Start: the missing main
        self.assertEqual([entry[3] for entry in self.manager.single], [IID + "-2", IID + "-1"])
        self.assertEqual(self.manager.single[1][2], {"token": TOKEN_A})
        self.assertEqual(self.runtime.snapshot()["accounts"], {"Main garden": [1, 2]})

        self.runtime.stop_accounts("Main garden", [1])
        self.settle()
        self.assertEqual(self.manager.states[IID + "-1"], "stopped")
        self.assertEqual(self.manager.states[IID + "-2"], "running")
        self.assertEqual(self.runtime.snapshot(), {"service": "RUNNING", "active": {"Main garden": 1},
                                                   "accounts": {"Main garden": [2]}})
        with open(self.log, encoding="utf-8") as handle:
            text = handle.read()
        self.assertEqual(text.count("Main stopped"), 1)
        self.assertNotIn(TOKEN_A[:12], text)

        # live settings reach the running alt only, with its own index
        self.assertTrue(self.runtime.apply_live("Main garden", self.data, [TOKEN_A, TOKEN_B]))
        self.assertEqual([(iid, d["_account_index"]) for iid, d in self.manager.applied], [(IID + "-2", 2)])
        self.assertFalse(self.runtime.apply_live("Main garden", self.data, [TOKEN_A]), "a token change needs a start")

        self.runtime.start({"Main garden": dict(self.data, _run_accounts=[1])}, self.tokens)
        self.assertIn(IID + "-1", self.manager.removed, "the stopped instance is replaced")
        self.assertEqual(self.runtime.snapshot()["accounts"], {"Main garden": [1, 2]})
        self.runtime.stop(["Main garden"])
        self.settle()
        self.assertEqual(self.runtime.snapshot()["service"], "STOPPED")

    def test_an_account_whose_last_run_has_not_ended_is_not_started_twice(self):
        self.manager.states[IID + "-2"] = "failed"
        self.manager.remove_instance = lambda iid: False
        self.runtime.start({"Main garden": dict(self.data, _run_accounts=[2])}, self.tokens)
        self.assertEqual(self.manager.single, [])
        with open(self.log, encoding="utf-8") as handle:
            self.assertIn("Could not start account 2", handle.read())


try:
    from tests.test_android_updater import android_bridge
except Exception:  # pragma: no cover - the Android sources are not in every checkout
    android_bridge = None


class _Worker:
    def __init__(self, index=None):
        self.alive = True
        self.joined = 0
        if index is not None:
            self._muda_account_index = index

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.joined += 1


@unittest.skipIf(android_bridge is None, "Android sources not present")
class AndroidAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = SimpleNamespace(
            presets={},
            prepare_active_presets=lambda names, presets, start_index=0: [
                ("Main garden" if i == 1 else "Main garden #{}".format(i),
                 {"_account_index": i, "_account_count": 2, "token": "t{}".format(i)}) for i in (1, 2)],
            start_preset_thread=mock.Mock(side_effect=lambda name, data: _Worker()),
            stop_mobile_presets=mock.Mock(return_value=0),
            stop_mobile_accounts=mock.Mock(return_value=0),
        )
        self.main, self.alt = _Worker(1), _Worker(2)
        patch = mock.patch.multiple(
            android_bridge, _running=True, _stopping=False, _runtime_module=self.engine,
            _profile_threads={"Main garden": [self.alt]}, _active_profiles={"Main garden": {}},
            _active_tokens={"Main garden": json.dumps(["t1", "t2"])}, _threads=[self.alt],
            _stage_runtime=mock.Mock(), _inject_runtime_presets=mock.Mock(), _configure_storage=mock.Mock(),
            _log=mock.Mock(), _runtime_thread=SimpleNamespace(is_alive=lambda: True),
        )
        patch.start()
        self.addCleanup(patch.stop)

    def start(self, data):
        payload = json.dumps({"Main garden": data})
        return json.loads(android_bridge.start(payload, json.dumps({"Main garden": json.dumps(["t1", "t2"])}), "/nowhere"))

    def test_start_adds_only_the_missing_account_of_an_active_profile(self):
        response = self.start({"_run_accounts": [2]})
        self.assertEqual(response["status"], "already-active")
        self.engine.start_preset_thread.assert_not_called()
        response = self.start({})
        self.assertEqual(response["status"], "added")
        self.assertEqual([c.args[0] for c in self.engine.start_preset_thread.call_args_list], ["Main garden"])
        self.assertEqual(response["profile_accounts"], {"Main garden": [1, 2]})
        self.assertNotIn("_run_accounts", android_bridge._active_profiles["Main garden"], "never staged into presets")

    def test_stop_one_account_keeps_the_profile_and_logs_why(self):
        android_bridge._profile_threads["Main garden"] = [self.main, self.alt]
        self.engine.stop_mobile_accounts.side_effect = lambda name, idx, timeout: setattr(self.main, "alive", False) or 0
        response = json.loads(android_bridge.stop_profiles(json.dumps([{"name": "Main garden", "accounts": [1]}]), 1.0))
        self.engine.stop_mobile_accounts.assert_called_once()
        self.assertEqual(self.engine.stop_mobile_accounts.call_args.args[:2], ("Main garden", [1]))
        self.engine.stop_mobile_presets.assert_not_called()
        self.assertEqual(response["status"], "stopped")
        self.assertEqual(response["active_profiles"], ["Main garden"])
        self.assertEqual(response["profile_accounts"], {"Main garden": [2]})
        notes = [c.args[0] for c in android_bridge._log.call_args_list if "Main stopped" in str(c.args[0])]
        self.assertEqual(len(notes), 1)

    def test_stopping_every_running_account_is_the_profile_stop(self):
        with mock.patch.object(android_bridge, "stop", return_value=json.dumps({"status": "stopped"})) as full:
            android_bridge.stop_profiles(json.dumps([{"name": "Main garden", "accounts": [2]}]), 1.0)
        full.assert_called_once()   # the only active profile: the full stop
        self.engine.stop_mobile_accounts.assert_not_called()

    def test_an_older_engine_without_account_stop_touches_nothing(self):
        android_bridge._profile_threads["Main garden"] = [self.main, self.alt]
        del self.engine.stop_mobile_accounts
        response = json.loads(android_bridge.stop_profiles(json.dumps([{"name": "Main garden", "accounts": [1]}]), 1.0))
        self.assertEqual(response["status"], "unsupported")
        self.assertTrue(self.main.alive)

    def test_service_runtime_reports_accounts_and_sends_account_stops_through_stop_profiles(self):
        host = mock.Mock()
        host.serviceState.return_value = "RUNNING"
        runtime = android_bridge._ServiceRuntime(host)
        self.assertEqual(runtime.snapshot()["accounts"], {"Main garden": [2]})
        runtime.stop_accounts("Main garden", [1])
        self.assertEqual(json.loads(host.stopProfiles.call_args.args[0]), [{"name": "Main garden", "accounts": [1]}])


class EngineAccountStopTests(unittest.TestCase):
    def setUp(self):
        try:
            import mudae_bot
        except Exception as error:  # pragma: no cover
            self.skipTest("mudae_bot not importable here: {}".format(error))
        self.bot = mudae_bot
        patch = mock.patch.multiple(mudae_bot, _mobile_stopped_presets=set(), _mobile_stopped_accounts=set(),
                                    _active_clients=[])
        patch.start()
        self.addCleanup(patch.stop)

    def data(self, index):
        return {"_source_preset_name": "Main garden", "_account_index": index, "_account_count": 2}

    def test_one_account_stop_does_not_stop_the_other(self):
        closed = []
        clients = []
        for index in (1, 2):
            client = SimpleNamespace(_account_link=SimpleNamespace(account_index=index),
                                     _preset_reload=SimpleNamespace(name="Main garden"),
                                     is_closed=lambda: False)
            clients.append(client)
            self.bot._active_clients.append(client)

        def close(client):
            closed.append(client._account_link.account_index)
            self.bot._active_clients.remove(client)
            return None
        with mock.patch.object(self.bot, "_request_mobile_client_close", side_effect=close):
            left = self.bot.stop_mobile_accounts("Main garden", [1], 1.0)
        self.assertEqual((left, closed), (0, [1]))
        self.assertTrue(self.bot._mobile_preset_stopped("Main garden", self.data(1)))
        self.assertFalse(self.bot._mobile_preset_stopped("Main garden #2", self.data(2)))
        self.assertEqual(self.bot._active_clients, [clients[1]])

    def test_starting_one_account_after_a_profile_stop_keeps_the_others_stopped(self):
        self.bot._mobile_stopped_presets.add("Main garden")
        with mock.patch.object(self.bot.threading, "Thread") as thread:
            thread.return_value = mock.Mock()
            self.bot.start_preset_thread("Main garden #2", dict(self.data(2), token="x" * 30))
        self.assertFalse(self.bot._mobile_preset_stopped("Main garden #2", self.data(2)))
        self.assertTrue(self.bot._mobile_preset_stopped("Main garden", self.data(1)),
                        "the main's loop must not reconnect on its own")
        with mock.patch.object(self.bot.threading, "Thread") as thread:
            thread.return_value = mock.Mock()
            self.bot.start_preset_thread("Main garden", dict(self.data(1), token="y" * 30))
        self.assertFalse(self.bot._mobile_preset_stopped("Main garden", self.data(1)))
        self.assertEqual(self.bot._mobile_stopped_accounts, set())


if __name__ == "__main__":
    unittest.main()
