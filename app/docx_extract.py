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
from .pdf_extract import _paginate_plain_text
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

    display_blocks: list[str] = []
    en_blocks: list[str] = []
    vi_blocks: list[str] = []
    shared_before: list[str] = []
    bilingual_hits = 0
    table_count = 0
    saw_bilingual_table = False

    for block in _iter_block_items(document):
        if isinstance(block, Paragraph):
            text = _para_text(block)
            if not text:
                continue
            display_blocks.append(text)
            if not saw_bilingual_table:
                shared_before.append(text)
            else:
                # After bilingual tables start, assign loose paragraphs by language
                if detect_language_hint(text) == "vi":
                    vi_blocks.append(text)
                else:
                    en_blocks.append(text)
            continue

        if isinstance(block, Table):
            table_count += 1
            cols = _table_columns(block)
            plain = _table_plain(block)
            if plain:
                display_blocks.append(plain)
            if cols:
                classified = classify_bilingual_columns(cols[0], cols[1])
                if classified:
                    bilingual_hits += 1
                    saw_bilingual_table = True
                    # Flush shared intro into both streams once
                    if shared_before:
                        intro = "\n\n".join(shared_before)
                        en_blocks.append(intro)
                        vi_blocks.append(intro)
                        shared_before.clear()
                    en_blocks.append(classified["en"])
                    vi_blocks.append(classified["vi"])
                    continue
            if plain:
                if detect_language_hint(plain) == "vi":
                    vi_blocks.append(plain)
                else:
                    en_blocks.append(plain)

    display_text = "\n\n".join(display_blocks).strip()
    if not display_text:
        raise ValueError("No extractable text found in this Word document")

    is_bilingual = bilingual_hits >= 1 and bilingual_hits >= max(1, table_count // 4)

    if is_bilingual and (en_blocks or vi_blocks):
        if shared_before:
            intro = "\n\n".join(shared_before)
            en_blocks.insert(0, intro)
            vi_blocks.insert(0, intro)
        en_text = "\n\n".join(en_blocks).strip()
        vi_text = "\n\n".join(vi_blocks).strip()
        return _pages_from_bilingual(display_text, en_text, vi_text)

    cleaned = clean_pdf_text(display_text)
    speech = clean_pdf_text(display_text, for_speech=True)
    return _pages_from_plain(cleaned, speech)


def _pages_from_plain(display: str, speech: str) -> tuple[list[dict], list[dict]]:
    display_pages = _paginate_plain_text(display)
    speech_pages = _paginate_plain_text(speech) if speech else display_pages
    pages: list[dict] = []
    meta: list[dict] = []
    count = max(len(display_pages), len(speech_pages), 1)
    for i in range(count):
        page_no = i + 1
        text = clean_pdf_text(display_pages[i] if i < len(display_pages) else "")
        speech_text = clean_pdf_text(
            speech_pages[i] if i < len(speech_pages) else text, for_speech=True
        )
        pages.append(
            {
                "page": page_no,
                "text": text,
                "speech_text": speech_text,
                "image_count": 0,
                "bilingual": False,
            }
        )
        preview = " ".join(text.split())[:120]
        meta.append(
            {
                "page": page_no,
                "chars": len(text),
                "preview": preview,
                "image_count": 0,
                "bilingual": False,
            }
        )
    return pages, meta


def _pages_from_bilingual(
    display: str, en_text: str, vi_text: str
) -> tuple[list[dict], list[dict]]:
    display_pages = _paginate_plain_text(display)
    en_pages = _paginate_plain_text(en_text)
    vi_pages = _paginate_plain_text(vi_text)
    count = max(len(display_pages), len(en_pages), len(vi_pages), 1)
    pages: list[dict] = []
    meta: list[dict] = []
    for i in range(count):
        page_no = i + 1
        text = clean_pdf_text(display_pages[i] if i < len(display_pages) else "")
        speech_en = clean_pdf_text(
            en_pages[i] if i < len(en_pages) else "",
            for_speech=True,
            bilingual_column=True,
        )
        speech_vi = clean_pdf_text(
            vi_pages[i] if i < len(vi_pages) else "",
            for_speech=True,
            bilingual_column=True,
        )
        pages.append(
            {
                "page": page_no,
                "text": text,
                "speech_en": speech_en,
                "speech_vi": speech_vi,
                "speech_text": speech_en or speech_vi,
                "image_count": 0,
                "bilingual": True,
            }
        )
        preview = " ".join(text.split())[:120]
        meta.append(
            {
                "page": page_no,
                "chars": len(text),
                "preview": preview,
                "image_count": 0,
                "bilingual": True,
            }
        )
    return pages, meta
