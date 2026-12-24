"""Edge TTS drops should retry and surface a short player message."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import tts


class _FakeCommunicate:
    calls = 0

    def __init__(self, speech, voice, rate):
        self.speech = speech
        self.voice = voice
        self.rate = rate

    async def save(self, path: str) -> None:
        type(self).calls += 1
        if type(self).calls < 3:
            raise RuntimeError(
                "The service closed the connection before sending any audio "
                "(close code 1006). See https://github.com/rany2/edge-tts"
            )
        Path(path).write_bytes(b"ID3fake-mp3")


class TtsRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_drop_retries_then_succeeds(self):
        _FakeCommunicate.calls = 0
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "clip.mp3"
            with patch.object(tts.edge_tts, "Communicate", _FakeCommunicate):
                with patch.object(tts.asyncio, "sleep", return_value=None):
                    path = await tts._synthesize_one(
                        "Xin chào.",
                        out,
                        voice="vi-VN-HoaiMyNeural",
                        speed=1.0,
                    )
            self.assertEqual(path, out)
            self.assertTrue(out.exists())
            self.assertEqual(_FakeCommunicate.calls, 3)

    async def test_exhausted_retries_hide_the_edge_tts_url(self):
        class AlwaysDrop(_FakeCommunicate):
            async def save(self, path: str) -> None:
                raise RuntimeError(
                    "No audio was received. close code 1006 "
                    "https://github.com/rany2/edge-tts/blob/master/TROUBLESHOOTING.md"
                )

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "clip.mp3"
            with patch.object(tts.edge_tts, "Communicate", AlwaysDrop):
                with patch.object(tts.asyncio, "sleep", return_value=None):
                    with self.assertRaises(RuntimeError) as raised:
                        await tts._synthesize_one(
                            "Xin chào.",
                            out,
                            voice="vi-VN-HoaiMyNeural",
                            speed=1.0,
                        )
        message = str(raised.exception)
        self.assertIn("Press Play to try again", message)
        self.assertNotIn("github.com", message)
        self.assertNotIn("1006", message)


if __name__ == "__main__":
    unittest.main()
