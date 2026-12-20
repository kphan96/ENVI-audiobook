"""Extract text from Microsoft Word .docx files (page-softened for TTS)."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from .bilingual import classify_bilingual_columns
from .pdf_clean import clean_pdf_text
from .pdf_extract import _TXT_PAGE_CHARS, _paginate_plain_text
from .voices import detect_language_hint


def _iter_block_items(document: DocumentObject):
    """Yield paragraphs and tables in document order."""
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def _para_text(paragraph: Paragraph) -> str:
    return (paragraph.text or "").strip()


def _cell_text(cell) -> str:
    parts = [(p.text or "").strip() for p in cell.paragraphs]
    return "\n".join(p for p in parts if p).strip()


def _table_columns(table: Table) -> tuple[str, str] | None:
    """If table has exactly 2 columns, return (left_text, right_text)."""
    if not table.rows:
        return None
    col_count = len(table.rows[0].cells)
    if col_count != 2:
        return None
    left_parts: list[str] = []
    right_parts: list[str] = []
    for row in table.rows:
        cells = row.cells
        if len(cells) < 2:
            continue
        left = _cell_text(cells[0])
        right = _cell_text(cells[1])
        if left:
            left_parts.append(left)
        if right:
            right_parts.append(right)
    left_text = "\n".join(left_parts).strip()
    right_text = "\n".join(right_parts).strip()
    if len(left_text) < 20 or len(right_text) < 20:
        return None
    return left_text, right_text


def _table_plain(table: Table) -> str:
    lines: list[str] = []
    for row in table.rows:
        cells = [_cell_text(c) for c in row.cells]
        deduped: list[str] = []
        for c in cells:
            if c and (not deduped or deduped[-1] != c):
                deduped.append(c)
        if deduped:
            lines.append(" | ".join(deduped))
    return "\n".join(lines).strip()


def extract_text_from_docx(path: Path) -> tuple[list[dict], list[dict]]:
    """
    Extract Word .docx into soft pages.
    Two-column tables that look EN|VI become bilingual speech columns.
    """
    try:
        document = Document(str(path))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not read Word document: {exc}") from exc

    segments: list[dict[str, str]] = []
    bilingual_hits = 0
    table_count = 0
    saw_bilingual_table = False

    for block in _iter_block_items(document):
        if isinstance(block, Paragraph):
            text = _para_text(block)
            if not text:
                continue
            if not saw_bilingual_table:
                # Intro paragraphs are spoken in whichever language the book uses.
                segments.append({"display": text, "en": text, "vi": text})
            elif detect_language_hint(text) == "vi":
                segments.append({"display": text, "en": "", "vi": text})
            else:
                segments.append({"display": text, "en": text, "vi": ""})
            continue

        if isinstance(block, Table):
            table_count += 1
            cols = _table_columns(block)
            plain = _table_plain(block)
            classified = classify_bilingual_columns(cols[0], cols[1]) if cols else None
            if classified:
                bilingual_hits += 1
                saw_bilingual_table = True
                segments.extend(_bilingual_table_segments(block, cols, classified))
                continue
            if plain:
                if detect_language_hint(plain) == "vi":
                    segments.append({"display": plain, "en": "", "vi": plain})
                else:
                    segments.append({"display": plain, "en": plain, "vi": ""})

    display_text = "\n\n".join(seg["display"] for seg in segments if seg["display"]).strip()
    if not display_text:
        raise ValueError("No extractable text found in this Word document")

    is_bilingual = bilingual_hits >= 1 and bilingual_hits >= max(1, table_count // 4)
    return _pages_from_segments(segments, bilingual=is_bilingual)


def _bilingual_table_segments(
    table: Table,
    cols: tuple[str, str],
    classified: dict[str, str],
) -> list[dict[str, str]]:
    """Keep each table row's display text with the same row's speech columns."""
    left_hint = detect_language_hint(cols[0])
    right_hint = detect_language_hint(cols[1])
    if left_hint == "en" and right_hint == "vi":
        left_is_en = True
    elif left_hint == "vi" and right_hint == "en":
        left_is_en = False
    else:
        left_is_en = classified["vi"] != cols[0]
    segments: list[dict[str, str]] = []
    for row in table.rows:
        cells = row.cells
        if len(cells) < 2:
            continue
        left = _cell_text(cells[0])
        right = _cell_text(cells[1])
        if not left and not right:
            continue
        display = " | ".join(part for part in (left, right) if part)
        if left_is_en:
            en, vi = left, right
        else:
            en, vi = right, left
        segments.append({"display": display, "en": en, "vi": vi})
    if segments:
        return segments
    return [
        {
            "display": _table_plain(table),
            "en": classified["en"],
            "vi": classified["vi"],
        }
    ]


def _split_long_segment(segment: dict[str, str]) -> list[dict[str, str]]:
    display = segment["display"]
    if len(display) <= _TXT_PAGE_CHARS:
        return [segment]
    parts = _paginate_plain_text(display)
    if len(parts) <= 1:
        return [segment]
    # Keep speech with the display slice it belongs to. When a column matches
    # the display text, split it on the same boundaries; otherwise split by share.
    return [
        {
            "display": part,
            "en": _slice_speech(segment["en"], display, part, index, len(parts)),
            "vi": _slice_speech(segment["vi"], display, part, index, len(parts)),
        }
        for index, part in enumerate(parts)
    ]


def _slice_speech(speech: str, display: str, part: str, index: int, count: int) -> str:
    if not speech:
        return ""
    if speech == display:
        return part
    start = int(len(speech) * index / count)
    end = int(len(speech) * (index + 1) / count)
    return speech[start:end].strip()


def _pages_from_segments(
    segments: list[dict[str, str]], *, bilingual: bool
) -> tuple[list[dict], list[dict]]:
    """Pack display and speech together so a page's audio comes from that page."""
    packed: list[list[dict[str, str]]] = []
    current: list[dict[str, str]] = []
    size = 0
    for segment in segments:
        for piece in _split_long_segment(segment):
            extra = len(piece["display"]) + (2 if current else 0)
            if current and size + extra > _TXT_PAGE_CHARS:
                packed.append(current)
                current = []
                size = 0
                extra = len(piece["display"])
            current.append(piece)
            size += extra
    if current:
        packed.append(current)
    if not packed:
        packed = [[{"display": "", "en": "", "vi": ""}]]

    pages: list[dict] = []
    meta: list[dict] = []
    for index, group in enumerate(packed):
        page_no = index + 1
        display = "\n\n".join(item["display"] for item in group if item["display"])
        text = clean_pdf_text(display)
        if bilingual:
            speech_en = clean_pdf_text(
                "\n\n".join(item["en"] for item in group if item["en"]),
                for_speech=True,
                bilingual_column=True,
            )
            speech_vi = clean_pdf_text(
                "\n\n".join(item["vi"] for item in group if item["vi"]),
                for_speech=True,
                bilingual_column=True,
            )
            page = {
                "page": page_no,
                "text": text,
                "speech_en": speech_en,
                "speech_vi": speech_vi,
                "speech_text": speech_en or speech_vi,
                "image_count": 0,
                "bilingual": True,
            }
        else:
            speech_text = clean_pdf_text(display, for_speech=True)
            page = {
                "page": page_no,
                "text": text,
                "speech_text": speech_text,
                "image_count": 0,
                "bilingual": False,
            }
        pages.append(page)
        preview = " ".join(text.split())[:120]
        meta.append(
            {
                "page": page_no,
                "chars": len(text),
                "preview": preview,
                "image_count": 0,
                "bilingual": bilingual,
            }
        )
    return pages, meta
