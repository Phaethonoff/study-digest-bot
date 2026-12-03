import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import main
    from telethon.tl.types import PeerChannel
    HAVE_DEPS = True
except ImportError:
    HAVE_DEPS = False


class FakeEngine:
    def __init__(self):
        self.calls = 0

    async def generate(self, parts, purpose=None):
        self.calls += 1
        return "текст"


class FakeClient:
    def __init__(self):
        self.downloads = 0

    async def download_media(self, msg, file=None):
        self.downloads += 1
        return b"audio"


def audio_msg(mid, size, duration):
    f = SimpleNamespace(mime_type="audio/mpeg", duration=duration, size=1024)
    return SimpleNamespace(id=mid, peer_id=PeerChannel(1000000003), voice=None,
                           video_note=None, audio=SimpleNamespace(size=size), file=f)


@unittest.skipUnless(HAVE_DEPS, "нет зависимостей")
class VoiceLimitsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = FakeEngine()
        self.client = FakeClient()
        patches = [
            mock.patch.object(main, "_ENGINE", self.engine),
            mock.patch.object(main, "_voice_cache", {}),
            mock.patch.object(main, "_save_voice_cache", lambda: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    async def test_big_file_not_downloaded(self):
        msg = audio_msg(1, 150 * 1024 * 1024, 300)
        self.assertIsNone(await main.transcribe_voice(self.client, msg))
        self.assertEqual(self.client.downloads, 0)

    async def test_big_file_without_duration_not_downloaded(self):
        msg = audio_msg(2, 300 * 1024 * 1024, 0)
        self.assertIsNone(await main.transcribe_voice(self.client, msg))
        self.assertEqual(self.client.downloads, 0)

    async def test_unknown_size_and_duration_skipped(self):
        msg = audio_msg(3, 0, 0)
        self.assertIsNone(await main.transcribe_voice(self.client, msg))
        self.assertEqual(self.client.downloads, 0)

    async def test_normal_voice_transcribed(self):
        msg = audio_msg(4, 500 * 1024, 40)
        self.assertEqual(await main.transcribe_voice(self.client, msg), "текст")
        self.assertEqual(self.client.downloads, 1)
        self.assertEqual(self.engine.calls, 1)


if __name__ == "__main__":
    unittest.main()
