"""Keep spoken chunks tagged to the display page that contains them."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def tokenize(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return _TOKEN.findall(normalized)


def _find_sequence(haystack: list[str], needle: list[str], start: int = 0) -> int:
    size = len(needle)
    if size == 0 or start < 0:
        return -1
    last = len(haystack) - size
    for index in range(start, last + 1):
        if haystack[index : index + size] == needle:
            return index
    return -1


def _needles(tokens: list[str]) -> list[list[str]]:
    """Opening token runs, longest first. Prefer dropping a leading one-letter artifact."""
    variants = [tokens]
    if len(tokens) > 3 and len(tokens[0]) == 1:
        variants.insert(0, tokens[1:])
    needles: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    # Long distinctive openings first, across both variants, then shorter fallbacks.
    for size in (8, 6, 5, 4, 3, 2, 1):
        for variant in variants:
            if len(variant) < size:
                continue
            needle = variant[:size]
            key = tuple(needle)
            if key in seen:
                continue
            seen.add(key)
            needles.append(needle)
    return needles


def _coverage(page_tokens: list[str], start: int, chunk_tokens: list[str]) -> int:
    """How many chunk tokens appear in order on this page from the match."""
    if start < 0 or not chunk_tokens:
        return 0
    page_pos = start
    matched = 0
    chunk_pos = 0
    # A leading artifact letter may be absent from the display page.
    if (
        chunk_tokens
        and len(chunk_tokens[0]) == 1
        and (page_pos >= len(page_tokens) or page_tokens[page_pos] != chunk_tokens[0])
    ):
        chunk_pos = 1
    while chunk_pos < len(chunk_tokens) and page_pos < len(page_tokens):
        if page_tokens[page_pos] == chunk_tokens[chunk_pos]:
            matched += 1
            chunk_pos += 1
            page_pos += 1
            continue
        # Display text can keep a short token that speech cleanup dropped.
        window_end = min(len(page_tokens), page_pos + 3)
        found = -1
        for look in range(page_pos, window_end):
            if page_tokens[look] == chunk_tokens[chunk_pos]:
                found = look
                break
        if found < 0:
            break
        page_pos = found
    return matched


def chunk_pages_aligned(pages: list[dict[str, Any]], chunks: list[dict[str, Any]]) -> bool:
    """True when spoken chunk openings already sit on their tagged display pages."""
    page_tokens = {
        int(page["page"]): tokenize(page.get("text") or "")
        for page in pages
        if page.get("page") is not None
    }
    checked = 0
    hits = 0
    for chunk in chunks:
        tokens = tokenize(chunk.get("text") or "")
        if len(tokens) < 4 or chunk.get("page") is None:
            continue
        checked += 1
        haystack = page_tokens.get(int(chunk["page"])) or []
        for needle in _needles(tokens):
            if len(needle) < 4:
                break
            if _find_sequence(haystack, needle) >= 0:
                hits += 1
                break
    if checked == 0:
        return True
    return hits / checked >= 0.85


def retag_chunk_pages(
    pages: list[dict[str, Any]], chunks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """
    Assign each chunk to the display page that contains its spoken text.

    Search walks forward through the book so a repeated sentence stays with
    the occurrence the reader has actually reached.
    """
    ordered_pages = sorted(
        (page for page in pages if page.get("page") is not None),
        key=lambda page: int(page["page"]),
    )
    if not ordered_pages or not chunks:
        return [dict(chunk) for chunk in chunks]

    page_tokens = [tokenize(page.get("text") or "") for page in ordered_pages]
    page_numbers = [int(page["page"]) for page in ordered_pages]

    page_index = 0
    token_index = 0
    previous_page = page_numbers[0]
    retagged: list[dict[str, Any]] = []

    for chunk in chunks:
        tokens = tokenize(chunk.get("text") or "")
        found = _locate(page_tokens, tokens, page_index, token_index)
        updated = dict(chunk)
        if found is None:
            updated["page"] = previous_page
            retagged.append(updated)
            continue

        found_page, found_token, matched_len = found
        covered = _coverage(page_tokens[found_page], found_token, tokens)
        # A sentence can start on the last word of a page and continue on the next.
        continuation = tokens[covered : covered + 3] or tokens[:3]
        if (
            covered < 3
            and found_page + 1 < len(page_tokens)
            and continuation
            and _find_sequence(page_tokens[found_page + 1], continuation) >= 0
        ):
            found_page += 1
            found_token = _find_sequence(
                page_tokens[found_page], tokens[covered : covered + 3] or tokens[:1]
            )
            if found_token < 0:
                found_token = 0
            matched_len = max(matched_len, 1)

        updated["page"] = page_numbers[found_page]
        previous_page = updated["page"]
        page_index = found_page
        token_index = found_token + max(1, matched_len)
        if token_index >= len(page_tokens[page_index]):
            page_index = min(page_index + 1, len(page_tokens) - 1)
            token_index = 0
        retagged.append(updated)

    return retagged


def _locate(
    page_tokens: list[list[str]],
    chunk_tokens: list[str],
    page_index: int,
    token_index: int,
) -> tuple[int, int, int] | None:
    if not chunk_tokens:
        return None
    for needle in _needles(chunk_tokens):
        # Short phrases repeat. Only accept them on the current or next page.
        page_limit = len(page_tokens) if len(needle) >= 4 else min(len(page_tokens), page_index + 2)
        for current in range(page_index, page_limit):
            start = token_index if current == page_index else 0
            found_at = _find_sequence(page_tokens[current], needle, start)
            if found_at < 0 and current == page_index and start > 0:
                # The previous chunk may have ended just after this phrase on the same page.
                found_at = _find_sequence(page_tokens[current], needle, 0)
                if found_at >= 0 and found_at < start and len(needle) < 4:
                    found_at = -1
            if found_at >= 0:
                return current, found_at, len(needle)
    return None
