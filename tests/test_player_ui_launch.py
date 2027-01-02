"""The program must open even where the new interface cannot."""
import json
import os
import unittest
from unittest.mock import Mock, patch

import mudae_preset_editor
from mudae_core import player_ui

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class LaunchTests(unittest.TestCase):
    def _launch(self, **launch):
        root = Mock()
        with patch.object(mudae_preset_editor.tk, "Tk", return_value=root), \
                patch.object(mudae_preset_editor, "PresetEditor"), \
                patch.object(mudae_preset_editor, "messagebox"), \
                patch("mudae_core.player_ui.launch", **launch):
            mudae_preset_editor.launch_gui(check_updates=False)
        root.mainloop.assert_called_once_with()
        return root

    def test_old_window_opens_without_the_browser_package(self):
        self._launch(return_value=False).deiconify.assert_called_once_with()

    def test_old_window_opens_when_the_interface_file_is_broken(self):
        self._launch(side_effect=ValueError("bad file")).deiconify.assert_called_once_with()

    def test_old_window_stays_hidden_behind_the_new_one(self):
        cleanup = Mock()
        self._launch(return_value=cleanup).deiconify.assert_not_called()
        cleanup.assert_called_once_with()

    def _window_that_closes(self, ready):
        editor = Mock(presets={}, extensions=[], bot_processes={})
        ticks = []
        editor.root.after.side_effect = lambda _ms, callback: ticks.append(callback)
        pipe, process = Mock(), Mock(exitcode=0)
        pipe.poll.side_effect = [True] if ready else []
        pipe.recv.return_value = ("ready", {})
        process.is_alive.side_effect = [True, False] if ready else [False]
        context = Mock()
        context.Pipe.return_value = (pipe, Mock())
        context.Process.return_value = process
        fallback = Mock()
        with patch.object(player_ui.multiprocessing, "get_context", return_value=context), \
                patch("importlib.util.find_spec", return_value=object()):
            player_ui.launch(editor, fallback=fallback)
        while ticks:
            ticks.pop(0)()
        return editor, fallback

    def test_a_window_that_never_loads_hands_over_to_the_old_one(self):
        editor, fallback = self._window_that_closes(ready=False)
        fallback.assert_called_once_with()
        editor.root.attributes.assert_called_with("-topmost", False)
        editor.on_close.assert_not_called()

    def test_closing_a_loaded_window_closes_the_program(self):
        editor, fallback = self._window_that_closes(ready=True)
        fallback.assert_not_called()
        editor.root.attributes.assert_called_once_with("-topmost", True)
        editor.on_close.assert_called_once_with()

    def test_updates_deliver_the_interface(self):
        with open(os.path.join(PROJECT_ROOT, "version.json"), encoding="utf-8") as handle:
            paths = {entry["path"] for entry in json.load(handle)["source_files"]}
        self.assertLessEqual({"mudae_core/player.json", "mudae_core/player_ui.py", "mudae_core/player_stats.py"}, paths)


if __name__ == "__main__":
    unittest.main()
