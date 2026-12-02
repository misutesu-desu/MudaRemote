"""The Android host of the new interface: android_bridge glue, per-profile stop, the Kotlin wiring.

Fakes and made-up data only; nothing connects to Discord.
"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_PYTHON_DIR = os.path.join(ROOT, "android", "app", "src", "main", "python")
if ANDROID_PYTHON_DIR not in sys.path:
    sys.path.insert(0, ANDROID_PYTHON_DIR)
import android_bridge  # noqa: E402

KOTLIN = os.path.join(ROOT, "android", "app", "src", "main", "java", "com", "mudaremote", "android")
TOKEN_A = ".".join(("ZmFrZWFjY291bnRvbmVmb3J0ZXN0", "AbCdEf", "fake" * 7 + "AAAA"))
TOKEN_B = ".".join(("ZmFrZWFjY291bnR0d29mb3J0ZXN0", "GhIjKl", "fake" * 7 + "BBBB"))
SCHEMA = {"fields": {
    "channel_id": {"type": "text", "default": "", "section": "Connection", "label": "Channel"},
    "min_kakera": {"type": "number", "default": 100, "section": "Claiming", "label": "Minimum kakera"},
}}


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class FakeHost:
    """What the Kotlin UiHost answers, in Python."""

    def __init__(self):
        self.vault = {"profiles": json.dumps({"Main": {"tokens": [], "min_kakera": 120}}),
                      "tokens": json.dumps({"Main": TOKEN_A})}
        self.calls = []

    def readVault(self, name):
        return self.vault.get(name)

    def writeVault(self, name, value):
        self.vault[name] = value

    def startRuntime(self, profiles, tokens):
        self.calls.append(("start", json.loads(profiles), json.loads(tokens)))

    def stopRuntime(self):
        self.calls.append(("stop",))

    def stopProfiles(self, names):
        self.calls.append(("stop_profiles", json.loads(names)))

    def applyLive(self, name, profile, tokens):
        return False

    def serviceState(self):
        return "STOPPED"


class AndroidGlueTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, android_bridge, "_ui", None)

    def test_ui_init_and_call_use_the_vault_and_the_service(self):
        host = FakeHost()
        temp = tempfile.mkdtemp(prefix="ui-glue-")
        hello = json.loads(android_bridge.ui_init(host, json.dumps(SCHEMA), temp, "1.2.37", '["keepalive.state"]'))
        self.assertEqual(hello["platform"], "android")
        self.assertIn("keepalive.state", hello["capabilities"])
        listed = json.loads(android_bridge.ui_call('{"id":3,"method":"profiles.list","params":{}}'))
        self.assertEqual(listed["result"][0]["id"], "Main")
        self.assertEqual(listed["result"][0]["accounts"][0]["token"], {"set": True, "last4": "AAAA"})
        self.assertNotIn(TOKEN_A, json.dumps(listed))
        started = json.loads(android_bridge.ui_call('{"id":4,"method":"runtime.start","params":{"ids":["Main"]}}'))
        self.assertEqual(started["result"]["accepted"], ["Main"])
        self.assertEqual(host.calls[-1][0], "start")
        self.assertEqual(json.loads(host.calls[-1][2]["Main"]), [TOKEN_A])
        android_bridge.ui_call(json.dumps({"id": 5, "method": "secrets.set",
                                           "params": {"profile_id": "Main", "slot": "alt", "token": TOKEN_B}}))
        self.assertEqual(json.loads(host.vault["profiles"])["Main"]["tokens"], [TOKEN_B])
        self.assertEqual(json.loads(host.vault["profiles"])["Main"]["min_kakera"], 120)
        self.assertIsInstance(json.loads(android_bridge.ui_poll()), list)

    def test_calls_before_init_get_a_clear_answer(self):
        android_bridge._ui = None
        reply = json.loads(android_bridge.ui_call('{"id":9,"method":"hello","params":{}}'))
        self.assertEqual((reply["id"], reply["error"]["code"]), (9, "unavailable"))
        self.assertEqual(android_bridge.ui_poll(), "[]")

    def test_stop_of_some_profiles_goes_to_the_service(self):
        host = FakeHost()
        runtime = android_bridge._ServiceRuntime(host)
        runtime.stop(["Main"])
        runtime.stop(None)
        self.assertEqual(host.calls, [("stop_profiles", ["Main"]), ("stop",)])

    def test_stop_profiles_closes_only_the_named_profile(self):
        stopped = []

        class FakeEngine:
            @staticmethod
            def stop_mobile_presets(names, timeout):
                stopped.append(list(names))
                done.set()

        done = threading.Event()
        keep = threading.Event()
        worker_a = threading.Thread(target=done.wait, args=(5,), daemon=True)
        worker_b = threading.Thread(target=keep.wait, args=(5,), daemon=True)
        worker_a.start()
        worker_b.start()
        with mock.patch.object(android_bridge, "_running", True), \
                mock.patch.object(android_bridge, "_runtime_module", FakeEngine), \
                mock.patch.dict(android_bridge._profile_threads, {"A": [worker_a], "B": [worker_b]}, clear=True), \
                mock.patch.object(android_bridge, "_log"):
            result = json.loads(android_bridge.stop_profiles('["A"]', 2.0))
            self.assertEqual(stopped, [["A"]])
            self.assertEqual(result["status"], "stopped")
            self.assertEqual(result["active_profiles"], ["B"])
        keep.set()

    def test_stop_profiles_on_an_engine_without_it_touches_nothing(self):
        keep = threading.Event()
        worker_a = threading.Thread(target=keep.wait, args=(5,), daemon=True)
        worker_b = threading.Thread(target=keep.wait, args=(5,), daemon=True)
        worker_a.start()
        worker_b.start()
        with mock.patch.object(android_bridge, "_running", True), \
                mock.patch.object(android_bridge, "_runtime_module", object()), \
                mock.patch.dict(android_bridge._profile_threads, {"A": [worker_a], "B": [worker_b]}, clear=True), \
                mock.patch.object(android_bridge, "_log"):
            result = json.loads(android_bridge.stop_profiles('["A"]', 1.0))
            self.assertEqual(result["status"], "unsupported")
            self.assertEqual(sorted(result["active_profiles"]), ["A", "B"])
        keep.set()

    def test_app_update_check_never_applies_an_engine_update(self):
        manifest = {"version": "9.9.9", "source_files": [{"path": "x"}], "apk_version": "1.3.0",
                    "apk_url": "https://example.invalid/app.apk", "apk_version_code": 99, "changelog": "notes"}
        with mock.patch.object(android_bridge, "_download_manifest", return_value=manifest), \
                mock.patch.object(android_bridge, "_apk_download_available", return_value=True), \
                mock.patch.object(android_bridge, "_check_and_apply_update_unlocked") as apply_update, \
                mock.patch.object(android_bridge, "_configure_storage"), \
                mock.patch.object(android_bridge, "get_update_channel", return_value="main"):
            result = json.loads(android_bridge.check_app_update(tempfile.mkdtemp(prefix="apk-check-")))
        apply_update.assert_not_called()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["apk_update"]["version_code"], 99)
        self.assertEqual(result["apk_update"]["notes"], "notes")


class EngineProfileStopTests(unittest.TestCase):
    def setUp(self):
        try:
            import mudae_bot
        except Exception as error:  # the discord stub is not on the path
            self.skipTest("mudae_bot unavailable: {}".format(error))
        self.bot = mudae_bot

    def test_only_the_named_profiles_clients_close_and_do_not_reconnect(self):
        bot = self.bot

        class Reload:
            def __init__(self, name):
                self.name = name

        class Client:
            def __init__(self, name):
                self._preset_reload = Reload(name)

            def is_closed(self):
                return False

        a, b = Client("A"), Client("B")

        def close(client):
            with bot._active_clients_lock:
                bot._active_clients.remove(client)
            return None

        with mock.patch.object(bot, "_active_clients", [a, b]), \
                mock.patch.object(bot, "_mobile_stopped_presets", set()), \
                mock.patch.object(bot, "_request_mobile_client_close", side_effect=close):
            self.assertEqual(bot.stop_mobile_presets(["A"], 1.0), 0)
            self.assertEqual(bot._active_clients, [b])
            self.assertTrue(bot._mobile_preset_stopped("A #2", {"_source_preset_name": "A"}))
            self.assertFalse(bot._mobile_preset_stopped("B", {}))
            self.assertTrue(bot._mobile_wait_or_preset_stopped("A", {}, 5))
            with mock.patch.object(bot, "bot_lifecycle_wrapper"), mock.patch.object(bot.threading, "Thread"):
                bot.start_preset_thread("A", {"token": "x"})
            self.assertFalse(bot._mobile_preset_stopped("A", {}))

    def test_reset_clears_the_profile_stops(self):
        bot = self.bot
        with mock.patch.object(bot, "_mobile_stopped_presets", {"A"}):
            bot.reset_mobile_runtime()
            self.assertEqual(bot._mobile_stopped_presets, set())


class KotlinWiringTests(unittest.TestCase):
    """Kotlin cannot be compiled here; these read the sources for the wiring the Python side needs."""

    def test_python_calls_on_uihost_exist_in_kotlin(self):
        kotlin = read("android", "app", "src", "main", "java", "com", "mudaremote", "android", "WebUiActivity.kt")
        host = kotlin[kotlin.index("class UiHost"):]
        python = read("android", "app", "src", "main", "python", "android_bridge.py")
        called = set(re.findall(r"self\.host\.([A-Za-z]+)\(", python))
        self.assertEqual(called, {"readVault", "writeVault", "startRuntime", "stopRuntime", "stopProfiles",
                                  "applyLive", "serviceState"})
        for name in called:
            self.assertIn("fun {}(".format(name), host, name)

    def test_android_bridge_functions_the_activity_calls_exist(self):
        kotlin = read("android", "app", "src", "main", "java", "com", "mudaremote", "android", "WebUiActivity.kt")
        python = read("android", "app", "src", "main", "python", "android_bridge.py")
        names = set(re.findall(r'callAttr\(\s*"([a-z_]+)"', kotlin)) | set(re.findall(r'replyFromBridge\(id, "([a-z_]+)"', kotlin))
        names.discard("python_version")
        self.assertTrue({"ui_init", "ui_call", "ui_poll", "check_app_update", "check_and_apply_update"} <= names, names)
        for name in names:
            self.assertRegex(python, r"(?m)^def {}\(".format(name), name)

    def test_service_has_the_profile_stop_path(self):
        service = read("android", "app", "src", "main", "java", "com", "mudaremote", "android", "MudaRemoteService.kt")
        self.assertIn('callAttr("stop_profiles", namesJson, 12.0)', service)
        self.assertIn("fun stopProfiles(context: Context, namesJson: String)", service)
        self.assertIn("intent?.action == ACTION_STOP_PROFILES", service)

    def test_classic_screen_stays_reachable(self):
        main = read("android", "app", "src", "main", "java", "com", "mudaremote", "android", "MainActivity.kt")
        self.assertIn("WebUiActivity.EXTRA_CLASSIC", main)
        self.assertIn("WebUiActivity.classicSelected(this)", main)
        self.assertIn("WebUiActivity.isSupported()", main)
        self.assertIn('"✨ New interface"', main)
        web = read("android", "app", "src", "main", "java", "com", "mudaremote", "android", "WebUiActivity.kt")
        self.assertIn('"app.classic" -> { replyOk(id, JSONObject()); openClassic(remember = true) }', web)
        manifest = read("android", "app", "src", "main", "AndroidManifest.xml")
        self.assertIn('android:name=".WebUiActivity"', manifest)
        self.assertIn('android:name=".MainActivity"', manifest)

    def test_build_packs_the_pages_without_dev_files(self):
        gradle = read("android", "app", "build.gradle.kts")
        self.assertIn('include("shared/**", "android/**")', gradle)
        self.assertIn('exclude("shared/bridge.fake.js", "shared/fixture.schema.js")', gradle)
        self.assertIn('implementation("androidx.webkit:webkit:1.12.1")', gradle)
        self.assertIn("isMinifyEnabled = false", gradle)

    def test_no_fork_names_in_the_android_host(self):
        for path in (os.path.join(KOTLIN, "WebUiActivity.kt"), os.path.join(KOTLIN, "UiLayout.kt"),
                     os.path.join(ANDROID_PYTHON_DIR, "android_bridge.py")):
            with open(path, encoding="utf-8") as handle:
                text = handle.read().lower()
            self.assertNotIn("mudafork", text, path)
        for current, _dirs, files in os.walk(os.path.join(ROOT, "ui", "android")):
            for name in files:
                with open(os.path.join(current, name), encoding="utf-8") as handle:
                    self.assertNotIn("mudafork", handle.read().lower(), name)


if __name__ == "__main__":
    unittest.main()
