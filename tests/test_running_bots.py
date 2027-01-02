"""The app sees every bot of its folder, whoever started it."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import mudae_bot
import mudae_preset_editor as editor_module
from mudae_core import running_bots as module
from mudae_core.running_bots import Presence, running_bots, stop

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOT = """
import sys, time
from mudae_core.running_bots import Presence
presence = Presence(sys.argv[1])
for name in sys.argv[2:]:
    presence.add(name)
print("ready", flush=True)
time.sleep(60)
"""
LAUNCHER = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2], "Main"]).wait()
"""


class RunningBotsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = directory.name

    def start(self, *presets):
        process = subprocess.Popen([sys.executable, "-c", BOT, self.base, *presets], cwd=ROOT, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(self.wait_for, 0)  # a virtual environment starts Python through a second process
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), b"ready")
        return process

    def wait_for(self, count):
        deadline = time.time() + 15
        while len(running_bots(self.base)) != count and time.time() < deadline:
            time.sleep(0.05)

    def test_another_process_is_seen_with_its_presets_and_can_be_stopped(self):
        self.start("Main")
        self.start("Alt", "レム")
        bots = {tuple(bot.presets): bot for bot in running_bots(self.base)}
        self.assertEqual(set(bots), {("Main",), ("Alt", "レム")})
        stop(bots["Main",])
        self.wait_for(1)
        self.assertEqual([bot.presets for bot in running_bots(self.base)], [["Alt", "レム"]])

    def test_a_crashed_bot_is_not_running_and_its_file_goes_away(self):
        process = self.start("Main")
        process.kill()
        self.wait_for(0)
        self.assertEqual(running_bots(self.base), [])
        folder = os.path.join(self.base, "running")
        for name in os.listdir(folder):
            os.utime(os.path.join(folder, name), (1, 1))
        self.assertEqual(running_bots(self.base), [])
        self.assertEqual(os.listdir(folder), [])

    def test_presets_added_later_show_up_and_closing_ends_it(self):
        presence = Presence(self.base)
        self.addCleanup(presence.close)
        for name in ("Main", "Main", "Alt"):
            presence.add(name)
        with open(presence.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"pid": os.getpid(), "presets": ["Main", "Alt"]})
        presence.close()
        self.assertEqual(running_bots(self.base), [])

    def test_a_folder_that_cannot_be_written_never_stops_the_bot(self):
        with mock.patch.object(module.os, "makedirs", side_effect=PermissionError(13, "denied")):
            Presence(self.base).add("Main")
        self.assertEqual(running_bots(self.base), [])


class CommandLineTests(unittest.TestCase):
    def test_one_account_started_from_a_terminal_is_shown_as_running(self):
        preset = {"token": "x", "channel_id": "1"}
        with mock.patch.object(mudae_bot, "load_desktop_presets"), \
                mock.patch.object(mudae_bot, "cleanup_after_update"), \
                mock.patch.object(mudae_bot, "load_startup_update_check_setting", return_value=False), \
                mock.patch.object(mudae_bot, "presets", {"Main": preset}), \
                mock.patch.object(mudae_bot, "bot_lifecycle_wrapper") as run, \
                mock.patch.object(mudae_bot, "_presence") as presence:
            run.side_effect = lambda *_: presence.add.assert_called_once_with("Main")
            mudae_bot.run_cli(["--preset", "Main"])
        run.assert_called_once()


class StopFromTheAppTests(unittest.TestCase):
    def setUp(self):
        self.editor = editor_module.PresetEditor.__new__(editor_module.PresetEditor)
        self.editor.root, self.editor.run_status_label = mock.Mock(), mock.Mock()
        self.editor.current_preset = "Main"
        self.editor.running_bots = lambda: {}
        self.process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self.process.wait)
        self.addCleanup(self.process.kill)
        self.editor.bot_processes, self.editor.restarting = {"Main": self.process}, {}

    def finished(self):
        with mock.patch.object(editor_module, "messagebox") as box:
            self.process.wait(15)
            self.editor._poll_bot_process("Main", self.process)
        return box.showerror.call_count

    def test_stopping_a_bot_is_not_reported_as_a_failure(self):
        self.editor._stop_processes("Main")
        self.assertEqual(self.finished(), 0)

    @unittest.skipUnless(os.name == "nt", "the executable starts its bot through a second process on Windows")
    def test_a_bot_that_is_not_listed_yet_ends_with_its_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            launcher = subprocess.Popen([sys.executable, "-c", LAUNCHER, BOT, folder], cwd=ROOT, stdout=subprocess.PIPE)
            self.addCleanup(launcher.stdout.close)
            self.assertEqual(launcher.stdout.readline().strip(), b"ready")
            self.editor.bot_processes = {"Main": launcher}
            self.editor._stop_processes("Main")
            launcher.wait(15)
            deadline = time.time() + 5
            while running_bots(folder) and time.time() < deadline:
                time.sleep(0.05)
            left = running_bots(folder)
            for bot in left:
                stop(bot)
            self.assertEqual(left, [])

    def test_a_listed_bot_is_ended_and_its_launcher_left_to_clean_up(self):
        launcher = mock.Mock(pid=1, **{"poll.return_value": None})
        self.editor.bot_processes = {"Main": launcher}
        self.editor.running_bots = lambda: {"Main": [module.RunningBot(2, ["Main"])]}
        with mock.patch.object(editor_module, "stop_running_bot") as end, \
                mock.patch.object(editor_module, "end_process_tree") as end_tree:
            self.editor._stop_processes("Main")
        end.assert_called_once_with(module.RunningBot(2, ["Main"]))
        end_tree.assert_not_called()
        launcher.terminate.assert_not_called()

    def test_a_bot_that_ends_by_itself_still_is(self):
        self.process.kill()
        self.assertEqual(self.finished(), 1)


class StartSeveralTests(unittest.TestCase):
    def setUp(self):
        self.editor = editor_module.PresetEditor.__new__(editor_module.PresetEditor)
        self.editor.root, self.editor.run_status_label = mock.Mock(), mock.Mock()
        self.editor.secret_store = mock.Mock()
        self.editor.secret_store.get_tokens.side_effect = lambda name, old: [] if name == "No token" else [name]
        preset = dict(editor_module.build_recommended_preset(), channel_id="123456789012345678")
        self.editor.presets = {name: dict(preset) for name in ("Open", "No token", "A", "B")}
        self.editor.current_preset, self.editor.bot_processes, self.editor.start_turns = "Open", {}, {}
        self.editor.running_bots, self.editor.restarting = lambda: {"Open": [mock.Mock(pid=1)]}, {}

    def turns(self, popen):
        return {call.args[0][call.args[0].index("--preset") + 1]: call.args[0][-1] for call in popen.call_args_list}

    def test_each_account_waits_for_its_turn(self):
        with mock.patch.object(editor_module.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            started, problems = self.editor.start_presets(["Open", "No token", "A", "B"])
        self.assertEqual((started, list(problems)), (["A", "B"], ["No token"]))
        self.assertEqual(self.turns(popen), {"A": "0", "B": "1"})

    def test_a_single_start_waits_only_for_recent_launches(self):
        self.editor.current_preset = "A"
        self.editor.bot_processes["B"] = mock.Mock(**{"poll.return_value": None})
        for ends_in, turn in ((-60, "0"), (15, "1")):
            self.editor.bot_processes.pop("A", None)
            self.editor.start_turns["B"] = editor_module.time.monotonic() + ends_in
            with mock.patch.object(editor_module.subprocess, "Popen") as popen:
                popen.return_value.poll.return_value = None
                self.editor.run_bot(saved=True)
            self.assertEqual(self.turns(popen), {"A": turn})


if __name__ == "__main__":
    unittest.main()
