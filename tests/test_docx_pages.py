"""Bilingual Word pages must keep speech on the same soft page as the display."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from docx import Document

from app.docx_extract import extract_text_from_docx
from app.page_align import tokenize
from app.text_chunk import chunk_pages


def _add_bilingual_table(document: Document, rows: list[tuple[str, str]]) -> None:
    table = document.add_table(rows=len(rows), cols=2)
    for index, (english, vietnamese) in enumerate(rows):
        table.rows[index].cells[0].text = english
        table.rows[index].cells[1].text = vietnamese


class DocxPageTests(unittest.TestCase):
    def test_vietnamese_speech_stays_on_the_display_page(self) -> None:
        document = Document()
        document.add_paragraph("Alien Interview bilingual notes")
        rows = []
        for index in range(1, 9):
            english = (
                f"Question {index}: What did the visitor say about the long history "
                f"of this region and the people who lived there before the interview? "
                f"The officer wrote a careful English answer for row {index} with extra detail."
            )
            vietnamese = (
                f"Câu hỏi {index}: Người khách đã nói gì về lịch sử lâu dài của khu vực này "
                f"và những người đã sống ở đó trước cuộc phỏng vấn số {index}?"
            )
            rows.append((english, vietnamese))
        _add_bilingual_table(document, rows[:4])
        _add_bilingual_table(document, rows[4:])

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bilingual.docx"
            document.save(path)
            pages, _meta = extract_text_from_docx(path)

        self.assertGreaterEqual(len(pages), 2)
        self.assertTrue(all(page.get("bilingual") for page in pages))
        chunks, _count = chunk_pages(pages, language="vi")
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(any(chunk.page == 2 for chunk in chunks))

        page_tokens = {page["page"]: tokenize(page["text"]) for page in pages}
        missing = []
        for chunk in chunks:
            needle = tokenize(chunk.text)[:4]
            haystack = page_tokens.get(chunk.page) or []
            found = any(
                haystack[start : start + len(needle)] == needle
                for start in range(0, max(0, len(haystack) - len(needle) + 1))
            )
            if needle and not found:
                missing.append((chunk.index, chunk.page, chunk.text[:80]))
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
