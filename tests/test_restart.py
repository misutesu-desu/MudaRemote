"""Restart closes the running bots and opens each again once it has ended."""

import unittest
from unittest import mock

import mudae_preset_editor as editor_module
from mudae_core.running_bots import RunningBot


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.editor = editor_module.PresetEditor.__new__(editor_module.PresetEditor)
        self.editor.root, self.editor.run_status_label = mock.Mock(), mock.Mock()
        self.editor.secret_store = mock.Mock()
        self.editor.secret_store.get_tokens.side_effect = lambda name, old: [] if name == "No token" else [name]
        preset = dict(editor_module.build_recommended_preset(), channel_id="123456789012345678")
        self.editor.presets = {name: dict(preset) for name in ("A", "B", "Off", "No token")}
        self.editor.current_preset = "Off"
        self.editor.restarting = {}
        self.editor.start_turns = {"A": editor_module.time.monotonic() + 100}
        self.found = {}
        self.editor.running_bots = lambda: dict(self.found)
        self.events = []
        self.old = {name: self.process(name) for name in ("A", "B", "No token")}
        self.editor.bot_processes = dict(self.old)
        for target, action in (("end_process_tree", lambda process: self.events.append("close " + process.preset)),
                               ("stop_running_bot", lambda bot: self.events.append("close pid {}".format(bot.pid)))):
            patch = mock.patch.object(editor_module, target, side_effect=action)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(editor_module.subprocess, "Popen", side_effect=self.popen)
        patch.start()
        self.addCleanup(patch.stop)

    def process(self, name):
        process = mock.Mock(preset=name)
        process.poll.return_value = None
        return process

    def popen(self, command, **_):
        name = command[command.index("--preset") + 1]
        self.events.append("open {} {}".format(name, command[-1]))
        return self.process(name)

    def ended(self, *names):
        for name in names:
            self.old[name].poll.return_value = 1

    def test_running_ones_restart_in_turn_and_a_broken_one_keeps_running(self):
        restarting, problems = self.editor.restart_presets(list(self.editor.presets))
        self.assertEqual((restarting, list(problems)), (["A", "B"], ["No token"]))
        self.ended("A", "B")
        self.editor._finish_restarts()
        self.assertEqual(self.events, ["close A", "close B", "open A 0", "open B 1"])
        self.assertIs(self.editor.bot_processes["No token"], self.old["No token"])
        self.assertEqual(self.editor.current_preset, "Off")
        self.assertEqual(self.editor.restarting, {})

    def test_nothing_opens_while_the_old_bot_is_alive(self):
        self.found["A"] = [RunningBot(7, ["A"])]
        self.editor.restart_presets(["A"])
        self.ended("A")  # its launcher is gone, the bot itself is not
        self.editor._finish_restarts()
        self.assertEqual(self.events, ["close pid 7"])
        self.assertTrue(self.editor.is_running("A"))
        self.found.clear()
        self.editor._finish_restarts()
        self.assertEqual(self.events, ["close pid 7", "open A 0"])

    def test_one_that_does_not_close_is_not_opened_twice(self):
        with mock.patch.object(editor_module, "RESTART_WAIT_SECONDS", -1), \
                mock.patch.object(editor_module.messagebox, "showerror") as error:
            self.editor.restart_presets(["A", "B"])
            self.ended("B")
            self.editor._finish_restarts()
        error.assert_called_once()
        self.assertEqual(self.events, ["close A", "close B", "open B 0"])

    def test_stop_during_a_restart_wins(self):
        self.editor.restart_presets(["A"])
        self.editor._stop_processes("A")
        self.ended("A")
        self.editor._finish_restarts()
        self.assertFalse([event for event in self.events if event.startswith("open")])

    def test_presets_of_one_process_come_back_together(self):
        self.editor.bot_processes = {}
        bot = RunningBot(7, ["A", "B"])
        self.found.update(A=[bot], B=[bot])
        self.assertEqual(self.editor.restart_presets(["A"]), (["A", "B"], {}))
        self.found.clear()
        self.editor._finish_restarts()
        self.assertEqual(self.events, ["close pid 7", "open A 0", "open B 1"])

    def test_closing_the_app_waits_for_the_restart(self):
        self.editor.extensions, self.editor.prompt_unsaved_changes = [], lambda: True
        self.editor.restart_presets(["A"])
        self.editor.on_close()
        self.editor.root.destroy.assert_not_called()
        self.ended("A")
        self.editor._finish_restarts()
        self.editor.on_close()
        self.editor.root.destroy.assert_called_once()

    def test_the_closed_process_shows_no_error(self):
        self.editor.restart_presets(["A"])
        self.ended("A")
        self.editor._finish_restarts()
        with mock.patch.object(editor_module.messagebox, "showerror") as error:
            self.editor._poll_bot_process("A", self.old["A"])
            error.assert_not_called()
            self.editor.bot_processes["A"].poll.return_value = 1
            self.editor._poll_bot_process("A", self.editor.bot_processes["A"])
            error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
