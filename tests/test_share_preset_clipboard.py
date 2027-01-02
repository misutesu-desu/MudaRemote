"""Share Preset only reports success when the text can really be pasted."""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import mudae_preset_editor as editor_module


class SharePresetClipboardTests(unittest.TestCase):
    def setUp(self):
        self.editor = editor_module.PresetEditor.__new__(editor_module.PresetEditor)
        self.editor.root = mock.Mock()
        self.editor.is_dirty = False
        self.editor.current_preset = "Main"
        self.editor.presets = {"Main": {"token": "secret", "tokens": ["secret"], "wishlist": ["Rem", "Émilia"]}}
        patcher = mock.patch.object(editor_module, "messagebox")
        self.messagebox = patcher.start()
        self.addCleanup(patcher.stop)

    def _share_on_windows(self, clipboard):
        with mock.patch.object(editor_module, "sys", SimpleNamespace(platform="win32")), \
                mock.patch.object(editor_module, "_windows_clipboard", clipboard):
            self.editor.share_preset()

    def test_the_text_is_written_and_read_back_without_the_token(self):
        held = []

        def clipboard(text=None):
            if text is None:
                return held[-1]
            held.append(text)

        self._share_on_windows(clipboard)
        self.assertEqual(json.loads(held[0]), {"token": "", "wishlist": ["Rem", "Émilia"]})
        self.messagebox.showinfo.assert_called_once()
        self.editor.root.clipboard_append.assert_not_called()

    def test_several_presets_go_together_by_name_without_secrets(self):
        self.editor.presets["Alt"] = {"token": "other", "webhook_url": "https://hook", "additional_tokens": ["x"]}
        with mock.patch.object(editor_module, "copy_to_clipboard") as copy:
            self.editor.share_presets(["Main", "Alt"])
        self.assertEqual(json.loads(copy.call_args[0][1]),
                         {"Main": {"token": "", "wishlist": ["Rem", "\u00c9milia"]}, "Alt": {"token": ""}})
        self.assertEqual(self.editor.presets["Alt"]["token"], "other")

    def test_an_emptied_clipboard_is_an_error(self):
        self._share_on_windows(lambda text=None: None)
        self.messagebox.showinfo.assert_not_called()
        self.messagebox.showerror.assert_called_once()

    def test_a_busy_clipboard_is_an_error(self):
        self._share_on_windows(mock.Mock(side_effect=OSError("another program is using the clipboard")))
        self.messagebox.showinfo.assert_not_called()
        self.assertIn("another program", self.messagebox.showerror.call_args[0][1])

    def test_other_systems_use_tk(self):
        with mock.patch.object(editor_module, "sys", SimpleNamespace(platform="linux")):
            self.editor.share_preset()
        self.editor.root.clipboard_append.assert_called_once()
        self.messagebox.showinfo.assert_called_once()


if __name__ == "__main__":
    unittest.main()
