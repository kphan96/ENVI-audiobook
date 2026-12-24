"""A visible page should still find its spoken chunks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import main
from app.progress import ProgressStore


class PageAudioLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = ProgressStore(root / "library.db")
        self.book_id = "page-link-book"
        self.store.create_pending_book(
            book_id=self.book_id,
            title="Page link",
            source_name="page-link.txt",
            language="en",
            voice="en-US-AriaNeural",
            speed=1.0,
        )
        self.store.finalize_book(
            book_id=self.book_id,
            language="en",
            voice="en-US-AriaNeural",
            speed=1.0,
            page_count=3,
            pages=[
                {"page": 1, "text": "The river was quiet before sunrise."},
                {
                    "page": 2,
                    "text": "11,600 BCE — The Polar Axis of Earth shifted to a sea area.",
                },
                {
                    "page": 3,
                    "text": "The last Ice Age came to an end abruptly as the polar ice caps melted.",
                },
            ],
            chunks=[
                {
                    "index": 0,
                    "text": "The river was quiet before sunrise.",
                    "page": 1,
                },
                {
                    "index": 1,
                    "text": "11,600 BCE — The Polar Axis of Earth shifted to a sea area.",
                    # Tagged to the wrong page, as a stale alignment can do.
                    "page": 1,
                },
            ],
        )
        self.store_patch = patch.object(main, "store", self.store)
        self.store_patch.start()

    def tearDown(self):
        self.store_patch.stop()
        self.tmp.cleanup()

    def test_page_with_text_recovers_chunk_tagged_elsewhere(self):
        payload = main.get_page(self.book_id, 2)
        self.assertFalse(payload["empty"])
        self.assertIn("Polar Axis", payload["text"])
        self.assertEqual(payload["first_chunk"], 1)
        self.assertEqual(payload["chunks"][0]["index"], 1)
        self.assertFalse(payload["page_speech"])

    def test_page_with_text_and_no_chunks_offers_page_speech(self):
        payload = main.get_page(self.book_id, 3)
        self.assertFalse(payload["empty"])
        self.assertIsNone(payload["first_chunk"])
        self.assertTrue(payload["page_speech"])
        self.assertGreaterEqual(len(payload["speech_parts"]), 1)
        self.assertIn("Ice Age", payload["speech_parts"][0]["text"])
        # Existing chunk indexes stay unchanged.
        self.assertEqual(self.store.get_book(self.book_id)["chunk_count"], 2)


if __name__ == "__main__":
    unittest.main()
