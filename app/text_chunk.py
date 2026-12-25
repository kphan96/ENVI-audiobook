"""Punctuation-aware text normalization and chunking for TTS."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .speech_numbers import repair_split_thousands, separator_inside_number

# Sentence-ending and clause punctuation we want the TTS to honor
SENTENCE_END = set(".?!…")
CLAUSE_BREAK = set(",;:")
QUOTE_CHARS = set("\"“”‘’«»'")

# Split after sentence end, keeping the punctuation with the sentence.
_SENTENCE_SPLIT = re.compile(
    r"(?<=[.?!…])\s+(?=[\"“‘'(\[]?[A-ZÀÁẢÃẠĂÂÈÉẺẼẸÊÌÍỈĨỊÒÓỎÕỌÔƠÙÚỦŨỤƯỲÝỶỸỴĐ0-9])"
    r"|(?<=[.?!…][\"”’»')\]])\s+(?=[\"“‘'(\[]?[A-ZÀÁẢÃẠĂÂÈÉẺẼẸÊÌÍỈĨỊÒÓỎÕỌÔƠÙÚỦŨỤƯỲÝỶỸỴĐ0-9])",
    re.UNICODE,
)

_MULTI_SPACE = re.compile(r"[ \t]+")
_MULTI_NL = re.compile(r"\n{3,}")
# Soft hyphen / odd PDF artifacts
_ARTIFACTS = re.compile(r"[\u00ad\ufeff]")


@dataclass
class Chunk:
    index: int
    text: str
    page: int | None = None


_WORD_OR_DIGIT = re.compile(r"[A-Za-zÀ-ỹĐđ0-9]")


def _space_after_marks(text: str, marks: str, *, words_only: bool = False) -> str:
    """Insert a pause space after punctuation, but never inside 10,400 or 3.14."""
    out: list[str] = []
    for i, ch in enumerate(text):
        out.append(ch)
        if ch not in marks or i + 1 >= len(text):
            continue
        nxt = text[i + 1]
        if nxt.isspace():
            continue
        if words_only and not _WORD_OR_DIGIT.match(nxt):
            continue
        if separator_inside_number(text, i):
            continue
        out.append(" ")
    return "".join(out)


def normalize_text(raw: str) -> str:
    """
    Clean PDF/TXT text while keeping line breaks.

    Newlines are preserved so each next line can be read as a new sentence.
    Only hyphenated wraps (exam-\\nple) are rejoined.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _ARTIFACTS.sub("", text)
    # Join hyphenated line breaks: "exam-\nple" -> "example"
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    # Collapse excess blank lines; keep single newlines as sentence breaks
    text = _MULTI_NL.sub("\n\n", text)
    # Trim spaces on each line, keep the line structure
    lines = [_MULTI_SPACE.sub(" ", line).strip() for line in text.split("\n")]
    # Drop empty lines between content, but keep a blank line as paragraph gap
    cleaned: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if cleaned and not prev_blank:
                cleaned.append("")
            prev_blank = True
            continue
        cleaned.append(line)
        prev_blank = False
    text = "\n".join(cleaned).strip()
    text = repair_split_thousands(text)
    # Ensure space after comma / sentence punctuation when missing (within a line)
    text = _space_after_marks(text, ",;:")
    text = re.sub(r"([.?!…])(?=[A-Za-zÀ-ỹĐđ])", r"\1 ", text)
    return text


def ensure_readable_punctuation(text: str) -> str:
    """
    Nudge punctuation so neural TTS pauses naturally:
    - keep .,?! as sentence boundaries
    - keep commas / quotes intact
    - preserve newlines (line = new sentence)
    - normalize ellipsis lightly
    """
    text = text.replace("...", "…")
    parts: list[str] = []
    for line in text.split("\n"):
        if not line.strip():
            parts.append("")
            continue
        line = line.strip()
        # Remove spaces before clause/sentence punctuation
        line = re.sub(r"\s+([,;:.?!…])", r"\1", line)
        line = repair_split_thousands(line)
        # Ensure a space after punctuation when the next char is a word or digit
        line = _space_after_marks(line, ",;:.?!…", words_only=True)
        # Space before an opening quote when glued to a word: said"Hello" -> said "Hello"
        line = re.sub(r"(\w)([\"“])", r"\1 \2", line)
        # Keep closing quote attached to the mark/word before it
        line = re.sub(r"([.?!…,])\s+([\"”])", r"\1\2", line)
        parts.append(_MULTI_SPACE.sub(" ", line).strip())
    return "\n".join(parts).strip()


def _ends_with_sentence_punct(text: str) -> bool:
    t = text.rstrip()
    if not t:
        return False
    # Allow closing quotes/brackets after the mark: Hello!"  Yes.)
    while t and t[-1] in QUOTE_CHARS | set(")]}"):
        t = t[:-1]
    return bool(t) and t[-1] in SENTENCE_END


def as_spoken_sentence(text: str) -> str:
    """
    Make a line/segment read as a full sentence for TTS.
    If it has no ., ?, !, or …, append a period so the voice pauses
    before the next line.
    """
    text = text.strip()
    if not text:
        return text
    if _ends_with_sentence_punct(text):
        return text
    # Don't add a period after bare list markers / single numbers
    if re.fullmatch(r"[\dIVXivx]+[.)]?", text):
        return text
    # TOC / heading rows that already end with a page number
    if re.search(r"\b\d{1,4}$", text):
        return text
    words = text.split()
    # Short headings ("Contents", "Author") — keep as-is; chunk boundary pauses
    if len(words) <= 2 and not re.search(r"\d", text):
        return text
    if len(words) == 1 and len(text) <= 3:
        return text
    return text + "."


def _sentence_parts(text: str) -> list[str]:
    """Split into sentence-like parts without appending terminal periods."""
    text = ensure_readable_punctuation(normalize_text(text))
    if not text:
        return []
    sentences: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        for line in lines:
            # Keep TOC / short headings as one spoken unit (don't split on
            # internal dots that may remain after cleanup)
            if re.search(r"\b\d{1,4}$", line) and len(line) < 140:
                sentences.append(line)
                continue
            parts = _SENTENCE_SPLIT.split(line)
            for part in parts:
                part = part.strip()
                if part:
                    sentences.append(part)
    return sentences


def _sentences_from_text(text: str) -> list[str]:
    return [as_spoken_sentence(part) for part in _sentence_parts(text)]


def _pack_sentences(sentences: list[str], *, max_chars: int) -> list[str]:
    chunks: list[str] = []
    buf = ""

    def flush() -> None:
        nonlocal buf
        if buf.strip():
            chunks.append(buf.strip())
        buf = ""

    for sentence in sentences:
        if len(sentence) <= max_chars:
            if buf and len(buf) + 1 + len(sentence) > max_chars:
                flush()
            buf = f"{buf} {sentence}".strip() if buf else sentence
            # Keep TOC / short heading rows as their own spoken units
            if re.search(r"\b\d{1,4}$", sentence) and len(sentence) < 140:
                flush()
                continue
            if (
                not _ends_with_sentence_punct(sentence)
                and len(sentence.split()) <= 2
                and not re.search(r"\d", sentence)
            ):
                flush()
                continue
            if buf and _ends_with_sentence_punct(buf):
                if len(buf) >= max_chars * 0.55:
                    flush()
            continue

        pieces = re.split(r"(?<=[,;:])\s+", sentence)
        for piece in pieces:
            if not piece:
                continue
            if len(piece) > max_chars:
                words = piece.split()
                for word in words:
                    if buf and len(buf) + 1 + len(word) > max_chars:
                        flush()
                    buf = f"{buf} {word}".strip() if buf else word
            else:
                if buf and len(buf) + 1 + len(piece) > max_chars:
                    flush()
                buf = f"{buf} {piece}".strip() if buf else piece
                if buf and buf[-1] in CLAUSE_BREAK and len(buf) >= max_chars * 0.7:
                    flush()
    flush()
    return chunks


def split_into_chunks(
    text: str,
    *,
    max_chars: int = 450,
    page: int | None = None,
) -> list[Chunk]:
    """
    Split normalized text into TTS-sized chunks ending at punctuation
    and line breaks (each next line is treated as a new sentence).
    """
    packed = _pack_sentences(_sentences_from_text(text), max_chars=max_chars)
    return [Chunk(index=i, text=t, page=page) for i, t in enumerate(packed)]


def _speech_source_for_page(entry: dict, language: str) -> tuple[str, bool]:
    """
    Pick the text that should be spoken for a page.
    Returns (source_text, is_bilingual_column).
    """
    lang = (language or "en").lower()
    if entry.get("bilingual") or entry.get("speech_en") or entry.get("speech_vi"):
        if lang == "vi":
            col = (entry.get("speech_vi") or entry.get("speech_en") or "").strip()
        else:
            col = (entry.get("speech_en") or entry.get("speech_vi") or "").strip()
        if col:
            return col, True
    source = entry.get("speech_text")
    if source is None:
        source = entry.get("text") or ""
    return source, False


def chunk_pages(
    pages: list[dict],
    *,
    max_chars: int = 450,
    language: str = "en",
) -> tuple[list[Chunk], int]:
    """
    Chunk document pages and tag chunks with page numbers.
    Returns (chunks with global indexes, page_count).

    For bilingual EN|VI side-by-side pages, speaks only the column matching
    `language` (`en` or `vi`).

    Incomplete sentences at a page break are carried into the next page so TTS
    does not insert a false full-stop pause mid-thought.

    Empty pages, TOC, headers/footers, captions, tables, diagrams/charts,
    and image-only scraps are kept out of audio so playback skips them.
    """
    from .pdf_clean import speech_text_from_page

    bodies: list[tuple[int, str]] = []
    page_count = 0
    for entry in pages:
        page_no = int(entry.get("page") or (page_count + 1))
        page_count = max(page_count, page_no)
        source, bilingual_col = _speech_source_for_page(entry, language)
        body = speech_text_from_page(
            source,
            image_count=int(entry.get("image_count") or 0),
            bilingual_column=bilingual_col,
        )
        bodies.append((page_no, body or ""))

    result: list[Chunk] = []
    carry = ""
    carry_origin: int | None = None
    last_speech_page = 1
    for i, (page_no, body) in enumerate(bodies):
        if not body and not carry:
            continue
        used_carry = bool(carry)
        origin = carry_origin if used_carry and carry_origin is not None else page_no
        text = f"{carry} {body}".strip() if carry else body
        carry = ""
        carry_origin = None
        if not text:
            continue
        last_speech_page = page_no
        parts = _sentence_parts(text)
        has_more = any(b for _, b in bodies[i + 1 :] if b)
        # Mid-sentence page wrap → continue on the next page instead of
        # sealing with a period (which creates an audible break).
        if has_more and parts and not _ends_with_sentence_punct(parts[-1]):
            carry = parts.pop()
            carry_origin = page_no
        sealed = [as_spoken_sentence(part) for part in parts]
        pieces = _pack_sentences(sealed, max_chars=max_chars)
        for j, piece in enumerate(pieces):
            # Keep the continued sentence tagged to the page it began on so
            # Play-from-page still finds audio for that page.
            tag = origin if (used_carry and j == 0) else page_no
            result.append(Chunk(index=len(result), text=piece, page=tag))

    if carry:
        tag = carry_origin or last_speech_page
        for piece in _pack_sentences(
            [as_spoken_sentence(carry)], max_chars=max_chars
        ):
            result.append(Chunk(index=len(result), text=piece, page=tag))

    if page_count == 0:
        page_count = 1
    return result, page_count
