import os
import unittest


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_project_file(*parts):
    with open(os.path.join(PROJECT_ROOT, *parts), "r", encoding="utf-8") as handle:
        return handle.read()


class AndroidRuntimeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.activity = read_project_file(
            "android", "app", "src", "main", "java", "com", "mudaremote", "android", "MainActivity.kt"
        )
        cls.service = read_project_file(
            "android", "app", "src", "main", "java", "com", "mudaremote", "android", "MudaRemoteService.kt"
        )
        cls.chips = read_project_file(
            "android", "app", "src", "main", "java", "com", "mudaremote", "android", "ChipListView.kt"
        )
        cls.bridge = read_project_file("android", "app", "src", "main", "python", "android_bridge.py")

    def test_service_uses_immutable_intent_payloads_and_serial_command_execution(self):
        self.assertIn("putExtra(EXTRA_PROFILES, profilesJson)", self.service)
        self.assertIn("putExtra(EXTRA_TOKENS, tokensJson)", self.service)
        self.assertIn("Executors.newSingleThreadScheduledExecutor", self.service)
        self.assertNotIn("launchProfiles", self.service)
        self.assertNotIn("launchTokens", self.service)

    def test_service_reports_structured_bridge_outcomes_instead_of_unconditional_success(self):
        self.assertIn('"started", "added", "already-active"', self.service)
        self.assertIn('"no-runnable-profiles"', self.service)
        self.assertIn('"stopping"', self.service)
        self.assertNotIn("Foreground service started successfully", self.service)

    def test_account_tokens_are_masked_and_have_an_explicit_remove_action(self):
        self.assertIn('private val isSensitive = key == "tokens"', self.chips)
        self.assertIn('text = if (isSensitive) "Remove"', self.chips)
        self.assertIn('minHeight = UiTheme.dp(context, 48)', self.chips)
        self.assertIn('visibility = if (isSensitive) GONE else VISIBLE', self.chips)
        self.assertIn("maskedTokenLabel(item)", self.chips)

    def test_profile_share_and_runtime_staging_strip_all_token_fields(self):
        self.assertIn('exportJson.remove("token")', self.activity)
        self.assertIn('exportJson.remove("tokens")', self.activity)
        self.assertIn('exportJson.remove("additional_tokens")', self.activity)
        self.assertIn('data.pop("token", None)', self.bridge)
        self.assertIn('data.pop("tokens", None)', self.bridge)
        self.assertIn('data.pop("additional_tokens", None)', self.bridge)

    def test_activity_preflight_accepts_canonical_multi_account_tokens(self):
        self.assertIn("allTokensForProfile", self.activity)
        self.assertIn("Selected profile(s) have no usable account token.", self.activity)
        self.assertIn("Start request sent", self.activity)
        self.assertNotIn("Foreground service started successfully", self.activity)

    def test_stop_and_sticky_restart_are_generation_scoped(self):
        self.assertIn("DESIRED_RUNNING_KEY", self.service)
        self.assertIn("lastStopStartId > startId", self.service)
        self.assertIn("scheduleWithFixedDelay", self.service)
        self.assertIn("latestCommandStartId == watchedStartId", self.service)

    def test_explicit_save_queues_live_apply_without_restarting(self):
        self.assertIn('if (showStatus) {\n            val applying = MudaRemoteService.applySavedProfile', self.activity)
        apply_source = self.service.split('fun applySavedProfile(', 1)[1]
        self.assertIn('if (runtimeState != RuntimeState.RUNNING) return false', apply_source)
        self.assertIn('if (!profiles.has(name)) return false', apply_source)
        self.assertIn('setAction(ACTION_APPLY)', apply_source)
        self.assertNotIn('stop(context)', apply_source)
        self.assertNotIn('start(context,', apply_source)
        self.assertIn('.callAttr("apply_profile", name, profileJson)', self.service)
        self.assertIn('Live update requested', self.activity)
        for key in ('token', 'tokens', 'additional_tokens'):
            self.assertIn('remove("{}")'.format(key), apply_source)

    def test_live_apply_does_not_supersede_lifecycle_command(self):
        branch = self.service.split('if (intent?.action == ACTION_APPLY)', 1)[1].split('val isStop =', 1)[0]
        self.assertNotIn('latestCommandStartId =', branch)
        self.assertNotIn('latestCommandIsStop =', branch)
        self.assertNotIn('stopRuntime(', branch)
        self.assertIn('if (latestCommandStartId == startId) latestServiceStartId else startId', self.service)
        self.assertIn('stopSelfResult(stopDeliveryId(startId))', self.service)

    def test_keep_alive_receivers_and_user_stop(self):
        manifest = read_project_file("android", "app", "src", "main", "AndroidManifest.xml")
        keep_alive = read_project_file(
            "android", "app", "src", "main", "java", "com", "mudaremote", "android", "KeepAlive.kt"
        )
        for receiver in ("KeepAliveReceiver", "BootReceiver"):
            self.assertIn('android:name=".{}"'.format(receiver), manifest)
            self.assertIn("class {} : BroadcastReceiver()".format(receiver), keep_alive)
        self.assertIn("android.permission.RECEIVE_BOOT_COMPLETED", manifest)
        self.assertIn("android.permission.FOREGROUND_SERVICE_SPECIAL_USE", manifest)
        self.assertIn('android:foregroundServiceType="dataSync|specialUse"', manifest)
        self.assertIn("PROPERTY_SPECIAL_USE_FGS_SUBTYPE", manifest)
        # Receivers resume only when the user left the runtime running.
        self.assertEqual(keep_alive.count("if (!KeepAlive.shouldBeRunning(context)) return"), 2)
        # A user stop ends the watchdog chain before the asynchronous teardown.
        stop_branch = self.service.split('commandVault.put(DESIRED_RUNNING_KEY, "false")', 1)[1].split("} else if", 1)[0]
        self.assertIn("KeepAlive.cancelWatchdog(this)", stop_branch)
        # A watchdog or boot resume never disturbs a runtime that is still active.
        self.assertIn("if (isResume && wasActive) {", self.service)

    def test_app_updater_trusts_only_this_repository_and_release_signer(self):
        gradle = read_project_file("android", "app", "build.gradle.kts")
        workflow = read_project_file(".github", "workflows", "android-release.yml")
        versioning = read_project_file("mudae_core", "versioning.py")
        manifest = read_project_file("android", "app", "src", "main", "AndroidManifest.xml")
        updater = read_project_file(
            "android", "app", "src", "main", "java", "com", "mudaremote", "android", "AppUpdater.kt"
        )
        signer = workflow.split('EXPECTED_SIGNER_SHA256="', 1)[1].split('"', 1)[0]
        self.assertRegex(signer, r"^[0-9a-f]{64}$")
        self.assertIn('"RELEASE_SIGNER_SHA256",\n            "\\"{}\\""'.format(signer), gradle)
        self.assertIn('"UPDATE_REPO", "\\"misutesu-desu/MudaRemote\\""', gradle)
        self.assertIn("https://api.github.com/repos/misutesu-desu/MudaRemote/releases", versioning)
        self.assertIn('android:authorities="${applicationId}.updates"', manifest)
        self.assertIn('app.packageName + ".updates"', updater)
        self.assertIn("android.permission.REQUEST_INSTALL_PACKAGES", manifest)


if __name__ == "__main__":
    unittest.main()
