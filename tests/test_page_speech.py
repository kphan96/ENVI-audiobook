"""Pages with visible text and no chunk indexes can still be spoken."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import main
from app.progress import ProgressStore


class PageSpeechTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = ProgressStore(root / "library.db")
        self.audio = root / "audio"
        self.audio.mkdir()
        self.book_id = "page-speech-book"
        self.store.create_pending_book(
            book_id=self.book_id,
            title="Page speech",
            source_name="page-speech.txt",
            language="en",
            voice="en-US-AriaNeural",
            speed=1.0,
        )
        self.store.finalize_book(
            book_id=self.book_id,
            language="en",
            voice="en-US-AriaNeural",
            speed=1.0,
            page_count=2,
            pages=[
                {"page": 1, "text": "The river was quiet before sunrise."},
                {
                    "page": 2,
                    "text": "The last Ice Age came to an end abruptly as the polar ice caps melted.",
                },
            ],
            chunks=[
                {
                    "index": 0,
                    "text": "The river was quiet before sunrise.",
                    "page": 1,
                }
            ],
        )
        self.calls: list[str] = []

        async def fake_synth(text, out_path, *, voice, speed=1.0, foreground=True):
            self.calls.append(text)
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_bytes(b"ID3fake-mp3")
            return Path(out_path), "en"

        self.synth_patch = patch.object(main, "synthesize_to_file", fake_synth)
        self.store_patch = patch.object(main, "store", self.store)
        self.audio_patch = patch.object(main, "AUDIO", self.audio)
        self.synth_patch.start()
        self.store_patch.start()
        self.audio_patch.start()
        main._audio_jobs.clear()

    async def asyncTearDown(self):
        self.synth_patch.stop()
        self.store_patch.stop()
        self.audio_patch.stop()
        self.tmp.cleanup()

    async def test_unlinked_page_audio_does_not_reuse_chunk_files(self):
        path = await main.ensure_page_audio(
            self.book_id,
            2,
            0,
            "en-US-AriaNeural",
            1.0,
        )
        self.assertTrue(path.exists())
        self.assertIn("page_00002_part_00", path.name)
        self.assertNotIn("chunk_", path.name)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("Ice Age", self.calls[0])
        # A second request joins the cached file.
        again = await main.ensure_page_audio(
            self.book_id,
            2,
            0,
            "en-US-AriaNeural",
            1.0,
        )
        self.assertEqual(path, again)
        self.assertEqual(len(self.calls), 1)

    async def test_linked_page_rejects_page_speech_endpoint(self):
        with self.assertRaises(main.HTTPException) as raised:
            main._page_speech_parts_or_404(self.book_id, 1)
        self.assertEqual(raised.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
