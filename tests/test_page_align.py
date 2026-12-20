"""Chunk page tags must follow the displayed page text."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.page_align import chunk_pages_aligned, retag_chunk_pages
from app.progress import ProgressStore


PAGES = [
    {"page": 1, "text": "The interview begins beside the quiet river."},
    {"page": 2, "text": "Vì vậy, Trái Đất đã trở thành một bãi rác chung cho khu vực này."},
    {"page": 3, "text": "Hơn nữa, không thực sự có hoạt động nào được thực hiện để tìm kiếm."},
]

DRIFTED = [
    {"index": 0, "text": "The interview begins beside the quiet river.", "page": 1},
    {
        "index": 1,
        "text": "Vì vậy, Trái Đất đã trở thành một bãi rác chung cho khu vực này.",
        "page": 1,
    },
    {
        "index": 2,
        "text": "Hơn nữa, không thực sự có hoạt động nào được thực hiện để tìm kiếm.",
        "page": 1,
    },
]


class PageAlignTests(unittest.TestCase):
    def test_drifted_chunks_move_to_the_page_that_contains_them(self) -> None:
        self.assertFalse(chunk_pages_aligned(PAGES, DRIFTED))
        retagged = retag_chunk_pages(PAGES, DRIFTED)
        self.assertEqual([chunk["page"] for chunk in retagged], [1, 2, 3])
        self.assertTrue(chunk_pages_aligned(PAGES, retagged))

    def test_aligned_chunks_stay_on_their_pages(self) -> None:
        aligned = [
            {"index": 0, "text": DRIFTED[0]["text"], "page": 1},
            {"index": 1, "text": DRIFTED[1]["text"], "page": 2},
            {"index": 2, "text": DRIFTED[2]["text"], "page": 3},
        ]
        self.assertTrue(chunk_pages_aligned(PAGES, aligned))
        retagged = retag_chunk_pages(PAGES, aligned)
        self.assertEqual([chunk["page"] for chunk in retagged], [1, 2, 3])

    def test_store_repairs_saved_chunk_pages_when_the_book_is_opened(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(Path(tmp) / "library.db")
            store.create_book(
                book_id="book1",
                title="Drift",
                source_name="drift.docx",
                language="vi",
                voice="vi-VN-HoaiMyNeural",
                speed=1.0,
                chunks=DRIFTED,
                page_count=3,
                pages=PAGES,
            )
            book = store.get_book("book1")
            self.assertIsNotNone(book)
            chunk = store.get_chunk("book1", 1)
            self.assertEqual(chunk["page"], 2)
            self.assertEqual(book["progress"]["page"], 1)
            store.save_progress("book1", chunk_index=1, offset_seconds=3.3)
            resumed = store.get_book("book1")
            self.assertEqual(resumed["progress"]["chunk_index"], 1)
            self.assertEqual(resumed["progress"]["page"], 2)
            page = store.get_page_chunks("book1", 2)
            self.assertEqual([item["index"] for item in page], [1])


if __name__ == "__main__":
    unittest.main()
