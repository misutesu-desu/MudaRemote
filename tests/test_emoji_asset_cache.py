import asyncio
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import mudae_bot


class EmojiAssetCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = os.path.join(self.tmp.name, "mudae_emoji_assets")
        patcher = mock.patch.object(mudae_bot, "MUDAE_EMOJI_ASSET_DIR", directory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.destination = os.path.join(directory, "kakeraP.png")

    def download(self):
        response = SimpleNamespace(content=b"made-up-png", raise_for_status=lambda: None)
        with mock.patch.object(mudae_bot.requests, "get", return_value=response) as get:
            asyncio.run(mudae_bot.cache_mudae_emoji_asset(SimpleNamespace(name="kakeraP", id=123456789)))
        return get

    def test_artwork_is_saved(self):
        get = self.download()
        self.assertEqual(get.call_count, 1)
        with open(self.destination, "rb") as handle:
            self.assertEqual(handle.read(), b"made-up-png")

    def test_artwork_is_saved_without_asyncio_to_thread(self):
        # Python 3.8 has no asyncio.to_thread; the download must still run off the event loop.
        missing = object()
        original = getattr(asyncio, "to_thread", missing)
        if original is not missing:
            del asyncio.to_thread
        try:
            self.download()
        finally:
            if original is not missing:
                asyncio.to_thread = original
        self.assertTrue(os.path.isfile(self.destination))


if __name__ == "__main__":
    unittest.main()
