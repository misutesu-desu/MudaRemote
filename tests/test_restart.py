"""Restart closes the running bots and opens them again together."""

import unittest
from unittest import mock

import mudae_preset_editor as editor_module


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.editor = editor_module.PresetEditor.__new__(editor_module.PresetEditor)
        self.editor.root, self.editor.run_status_label = mock.Mock(), mock.Mock()
        self.editor.secret_store = mock.Mock()
        self.editor.secret_store.get_tokens.side_effect = lambda name, old: [] if name == "No token" else [name]
        preset = dict(editor_module.build_recommended_preset(), channel_id="123456789012345678")
        self.editor.presets = {name: dict(preset) for name in ("A", "B", "Off", "No token")}
        self.editor.current_preset = "Off"
        self.events = []
        self.old = {name: self.process(name) for name in ("A", "B", "No token")}
        self.editor.bot_processes = dict(self.old)

    def process(self, name):
        process = mock.Mock(name=name)
        process.poll.return_value = None
        process.terminate.side_effect = lambda: self.events.append("close " + name)
        return process

    def popen(self, command, **_):
        name = command[command.index("--preset") + 1]
        self.events.append("open {} {}".format(name, command[-1]))
        return self.process(name)

    def test_running_ones_restart_together_without_turns(self):
        with mock.patch.object(editor_module.subprocess, "Popen", side_effect=self.popen):
            restarted, problems = self.editor.restart_presets(list(self.editor.presets))
        self.assertEqual((restarted, list(problems)), (["A", "B"], ["No token"]))
        self.assertEqual(self.events, ["close A", "close B", "open A 0", "open B 0"])
        self.assertIs(self.editor.bot_processes["No token"], self.old["No token"])
        self.assertEqual(self.editor.current_preset, "Off")

    def test_one_that_does_not_close_is_not_opened_twice(self):
        self.old["A"].wait.side_effect = editor_module.subprocess.TimeoutExpired("bot", 10)
        with mock.patch.object(editor_module.subprocess, "Popen", side_effect=self.popen):
            restarted, problems = self.editor.restart_presets(["A", "B"])
        self.assertEqual((restarted, list(problems)), (["B"], ["A"]))
        self.assertNotIn("open A 0", self.events)

    def test_the_closed_process_shows_no_error(self):
        with mock.patch.object(editor_module.subprocess, "Popen", side_effect=self.popen):
            self.editor.restart_presets(["A"])
        self.old["A"].poll.return_value = 1
        with mock.patch.object(editor_module.messagebox, "showerror") as error:
            self.editor._poll_bot_process("A", self.old["A"])
            error.assert_not_called()
            self.editor.bot_processes["A"].poll.return_value = 1
            self.editor._poll_bot_process("A", self.editor.bot_processes["A"])
            error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
