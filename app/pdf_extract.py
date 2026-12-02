"""Extract text from uploaded PDF (and plain text) files, page by page."""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader

from .bilingual import extract_bilingual_columns
from .pdf_clean import clean_pdf_text

# Soft page size for plain-text files without form feeds
_TXT_PAGE_CHARS = 1800


def _count_page_images(page) -> int:
    """Count embedded image XObjects on a PDF page."""
    try:
        resources = page.get("/Resources")
        if resources is None:
            return 0
        resources = resources.get_object()
        xobject = resources.get("/XObject")
        if xobject is None:
            return 0
        xobject = xobject.get_object()
        count = 0
        for name in xobject:
            obj = xobject[name].get_object()
            if obj.get("/Subtype") == "/Image":
                count += 1
        return count
    except Exception:
        return 0


def _extract_raw_texts(page) -> tuple[str, str]:
    """Return (default_extract, layout_extract). Layout may be empty on failure."""
    try:
        raw = page.extract_text() or ""
    except Exception:
        raw = ""
    layout = ""
    try:
        layout = page.extract_text(extraction_mode="layout") or ""
    except TypeError:
        # Older pypdf without extraction_mode
        layout = ""
    except Exception:
        layout = ""
    return raw, layout


def extract_text_from_pdf(path: Path) -> tuple[list[dict], list[dict]]:
    """
    Returns (pages, meta).
    pages entries may include bilingual speech columns:
      speech_en / speech_vi when the page is an EN|VI side-by-side table.
    """
    reader = PdfReader(str(path))
    pages: list[dict] = []
    meta: list[dict] = []

    for i, page in enumerate(reader.pages):
        page_no = i + 1
        raw, layout = _extract_raw_texts(page)
        text = clean_pdf_text(raw)
        image_count = _count_page_images(page)

        bilingual = extract_bilingual_columns(layout) if layout else None
        entry: dict = {
            "page": page_no,
            "text": text,
            "image_count": image_count,
            "bilingual": bool(bilingual),
        }

        if bilingual:
            # Clean each language column as normal prose (not as a Pros/Cons table)
            speech_en = clean_pdf_text(bilingual["en"], for_speech=True, bilingual_column=True)
            speech_vi = clean_pdf_text(bilingual["vi"], for_speech=True, bilingual_column=True)
            entry["speech_en"] = speech_en
            entry["speech_vi"] = speech_vi
            # Default speech_text is EN; chunk_pages overrides by book language
            entry["speech_text"] = speech_en or speech_vi
        else:
            entry["speech_text"] = clean_pdf_text(raw, for_speech=True)

        pages.append(entry)
        preview = " ".join(text.split())[:120]
        meta.append(
            {
                "page": page_no,
                "chars": len(text),
                "preview": preview,
                "image_count": image_count,
                "bilingual": bool(bilingual),
            }
        )

    return pages, meta


def extract_text_from_txt(path: Path) -> tuple[list[dict], list[dict]]:
    data = path.read_bytes()
    for encoding in ("utf-8", "utf-8-sig", "cp1258", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Prefer explicit form-feed page breaks when present
    if "\f" in text:
        raw_pages = [p.strip() for p in text.split("\f")]
    else:
        raw_pages = _paginate_plain_text(text)

    pages: list[dict] = []
    meta: list[dict] = []
    for i, body in enumerate(raw_pages):
        page_no = i + 1
        body = clean_pdf_text(body or "")
        pages.append(
            {
                "page": page_no,
                "text": body,
                "speech_text": body,
                "image_count": 0,
                "bilingual": False,
            }
        )
        preview = " ".join(body.split())[:120]
        meta.append(
            {"page": page_no, "chars": len(body), "preview": preview, "image_count": 0}
        )

    if not pages:
        pages = [
            {
                "page": 1,
                "text": "",
                "speech_text": "",
                "image_count": 0,
                "bilingual": False,
            }
        ]
        meta = [{"page": 1, "chars": 0, "preview": "", "image_count": 0}]

    return pages, meta


def _paginate_plain_text(text: str) -> list[str]:
    """Split long plain text into soft pages near paragraph boundaries."""
    text = text.strip()
    if not text:
        return [""]
    if len(text) <= _TXT_PAGE_CHARS:
        return [text]

    pages: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= _TXT_PAGE_CHARS:
            pages.append(remaining.strip())
            break
        window = remaining[:_TXT_PAGE_CHARS]
        # Prefer break at blank line, then newline, then space
        cut = window.rfind("\n\n")
        if cut < _TXT_PAGE_CHARS * 0.4:
            cut = window.rfind("\n")
        if cut < _TXT_PAGE_CHARS * 0.4:
            cut = window.rfind(" ")
        if cut < _TXT_PAGE_CHARS * 0.3:
            cut = _TXT_PAGE_CHARS
        pages.append(remaining[:cut].strip())
        remaining = remaining[cut:].lstrip()
    return pages or [text]


def extract_document(path: Path) -> tuple[list[dict], list[dict]]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return extract_text_from_pdf(path)
    if suffix in {".txt", ".md", ".text"}:
        return extract_text_from_txt(path)
    if suffix == ".docx":
        from .docx_extract import extract_text_from_docx

        return extract_text_from_docx(path)
    if suffix == ".doc":
        raise ValueError(
            "Legacy .doc is not supported. Open the file in Word and save as .docx, then upload."
        )
    raise ValueError(f"Unsupported file type: {suffix}. Use PDF, DOCX, or TXT.")


def pages_full_text(pages: list[dict]) -> str:
    return "\n\n".join(p["text"] for p in pages if p.get("text"))
