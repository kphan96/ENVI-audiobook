"""Grouped numbers must stay one value and one spoken unit."""

from __future__ import annotations

import unittest

from app.speech_numbers import format_numbers_for_speech, repair_split_thousands
from app.text_chunk import (
    ensure_readable_punctuation,
    normalize_text,
    split_into_chunks,
)
from app.tts import prepare_speech_text
from app.voices import split_text_by_language, voices_for_segments


PAGE_200 = (
    "10,400 TCN — Theo nhà sử học Trái Đất, Herodotus, những ghi chép từ nền văn "
    "minh sụp đổ của Atlantis, có chứa công nghệ điện tử và các công nghệ khác của "
    "xã hội đấy, bị chôn trong hầm dưới chân của tượng Nhân Sư (The Sphinx)."
)


class SpeechNumberTests(unittest.TestCase):
    def test_chunking_keeps_comma_thousands_together(self) -> None:
        cleaned = ensure_readable_punctuation(normalize_text(PAGE_200))
        self.assertIn("10,400", cleaned)
        self.assertNotIn("10, 400", cleaned)
        chunks = split_into_chunks(PAGE_200)
        self.assertTrue(chunks)
        self.assertIn("10,400", chunks[0].text)
        self.assertNotIn("10, 400", chunks[0].text)
        langs = split_text_by_language(chunks[0].text)
        self.assertEqual(len(langs), 1)
        self.assertEqual(langs[0][0], "vi")
        self.assertIn("10,400", langs[0][1])

    def test_vietnamese_speech_reads_grouped_thousands_as_one_number(self) -> None:
        spoken = format_numbers_for_speech(prepare_speech_text(PAGE_200), "vi")
        self.assertTrue(spoken.startswith("10400 TCN"))
        self.assertNotIn("10, 400", spoken)
        self.assertNotIn("10,400", spoken)
        voices = voices_for_segments(prepare_speech_text(PAGE_200), "vi-VN-HoaiMyNeural")
        self.assertEqual(voices[0][0], "vi")
        self.assertEqual(voices[0][1], "vi-VN-HoaiMyNeural")

    def test_already_split_chunk_text_is_repaired_before_speech(self) -> None:
        stale = "10, 400 TCN — Theo nhà sử học Trái Đất."
        self.assertEqual(repair_split_thousands(stale), "10,400 TCN — Theo nhà sử học Trái Đất.")
        spoken = format_numbers_for_speech(prepare_speech_text(stale), "vi")
        self.assertTrue(spoken.startswith("10400 "))

    def test_dot_thousands_and_decimals_stay_distinct(self) -> None:
        self.assertEqual(
            [chunk.text for chunk in split_into_chunks("14.000 feet.")],
            ["14.000 feet."],
        )
        self.assertIn("3.14", prepare_speech_text(" about 3.14 meters"))
        self.assertIn("10,5", prepare_speech_text("Giá 10,5 kg."))
        self.assertEqual(format_numbers_for_speech("10.400 TCN", "vi"), "10400 TCN")
        self.assertEqual(format_numbers_for_speech("3.14 meters", "en"), "3.14 meters")
        self.assertEqual(format_numbers_for_speech("14.000 feet", "en"), "14000 feet")
        self.assertEqual(format_numbers_for_speech("10,400 BCE", "en"), "10400 BCE")

    def test_clause_commas_still_get_a_pause_space(self) -> None:
        cleaned = normalize_text("Trái Đất,Herodotus")
        self.assertEqual(cleaned, "Trái Đất, Herodotus")
        spoken = prepare_speech_text("Hello,world.")
        self.assertEqual(spoken, "Hello, world.")


if __name__ == "__main__":
    unittest.main()
