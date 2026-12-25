"""Keep grouped numbers intact for chunking and text-to-speech."""

from __future__ import annotations

import re

# 10, 400 / 10. 400 — a thousands group that cleanup split with a pause space.
_SPACED_THOUSANDS = re.compile(r"(?<=\d)([.,])\s+(?=\d{3}(?!\d))")
# 10,400 or 1,234,567
_COMMA_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d.,])")
# 10.400 or 1.234.567
_DOT_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:\.\d{3})+(?![\d.,])")
_DOT_THOUSANDS_UNAMBIGUOUS = re.compile(
    r"(?<![\d.,])\d{1,3}(?:\.\d{3})*\.000(?![\d.,])"
    r"|(?<![\d.,])\d{1,3}(?:\.\d{3}){2,}(?![\d.,])"
)


def repair_split_thousands(text: str) -> str:
    """Join thousands groups that were split into '10, 400' or '10. 400'."""
    prev = None
    out = text or ""
    while prev != out:
        prev = out
        out = _SPACED_THOUSANDS.sub(r"\1", out)
    return out


def _strip_group_separators(match: re.Match[str]) -> str:
    return match.group(0).replace(",", "").replace(".", "")


def format_numbers_for_speech(text: str, lang: str) -> str:
    """
    Rewrite grouped thousands as plain digits so the voice reads one number.

    Vietnamese treats a comma as the decimal mark, so '10,400' is not read as
    10400. A pause space makes it worse: '10, 400' becomes 10 then 400.
    """
    out = repair_split_thousands(text or "")
    speaking = "vi" if (lang or "").lower().startswith("vi") else "en"
    out = _COMMA_THOUSANDS.sub(_strip_group_separators, out)
    if speaking == "vi":
        out = _DOT_THOUSANDS.sub(_strip_group_separators, out)
    else:
        out = _DOT_THOUSANDS_UNAMBIGUOUS.sub(_strip_group_separators, out)
    return out


def separator_inside_number(text: str, index: int) -> bool:
    """True when text[index] is a comma or dot between two digits."""
    if index <= 0 or index + 1 >= len(text):
        return False
    if text[index] not in ".,":
        return False
    return text[index - 1].isdigit() and text[index + 1].isdigit()
