"""Extract text from uploaded PDF (and plain text) files, page by page."""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader

from .bilingual import extract_bilingual_columns
from .pdf_clean import clean_pdf_text

# Soft page size for plain-text files without form feeds
_TXT_PAGE_CHARS = 1800
# Probe this many pages with layout mode before deciding the book is not bilingual.
_BILINGUAL_PROBE_PAGES = 6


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


def _extract_default(page) -> str:
    try:
        return page.extract_text() or ""
    except Exception:
        return ""


def _extract_layout(page) -> str:
    try:
        return page.extract_text(extraction_mode="layout") or ""
    except TypeError:
        return ""
    except Exception:
        return ""


def _page_entry(
    page,
    page_no: int,
    *,
    bilingual_mode: bool | None,
) -> tuple[dict, dict, bool | None]:
    """Extract one PDF page. Returns (entry, meta, updated_bilingual_mode)."""
    image_count = 0 if bilingual_mode is True else _count_page_images(page)
    use_layout = bilingual_mode is not False and (
        bilingual_mode is True or page_no <= _BILINGUAL_PROBE_PAGES
    )

    raw = ""
    layout = ""
    bilingual = None
    if use_layout:
        layout = _extract_layout(page)
        bilingual = extract_bilingual_columns(layout) if layout else None
        if bilingual:
            bilingual_mode = True
        elif bilingual_mode is None and page_no >= _BILINGUAL_PROBE_PAGES:
            bilingual_mode = False
        if not bilingual:
            raw = _extract_default(page) or layout
    else:
        raw = _extract_default(page)

    text = clean_pdf_text(raw if raw else layout)
    entry: dict = {
        "page": page_no,
        "text": text,
        "image_count": image_count,
        "bilingual": bool(bilingual),
    }

    if bilingual:
        speech_en = clean_pdf_text(
            bilingual["en"], for_speech=True, bilingual_column=True
        )
        speech_vi = clean_pdf_text(
            bilingual["vi"], for_speech=True, bilingual_column=True
        )
        entry["speech_en"] = speech_en
        entry["speech_vi"] = speech_vi
        entry["speech_text"] = speech_en or speech_vi
        if not text:
            entry["text"] = clean_pdf_text(f"{bilingual['en']}\n{bilingual['vi']}")
    else:
        entry["speech_text"] = clean_pdf_text(raw or layout, for_speech=True)

    preview = " ".join((entry["text"] or "").split())[:120]
    meta = {
        "page": page_no,
        "chars": len(entry["text"] or ""),
        "preview": preview,
        "image_count": image_count,
        "bilingual": bool(bilingual),
    }
    return entry, meta, bilingual_mode


def extract_pdf_batch(
    path: Path,
    start_page: int = 1,
    limit: int = 12,
    bilingual_mode: bool | None = None,
) -> dict:
    """
    Extract a slice of PDF pages for timeout-safe cloud processing.
    start_page is 1-based. Returns pages/meta plus continuation state.
    """
    reader = PdfReader(str(path))
    total = len(reader.pages)
    start_idx = max(0, int(start_page) - 1)
    end_idx = min(total, start_idx + max(1, int(limit)))
    pages: list[dict] = []
    meta: list[dict] = []
    mode = bilingual_mode

    for i in range(start_idx, end_idx):
        entry, page_meta, mode = _page_entry(
            reader.pages[i], i + 1, bilingual_mode=mode
        )
        pages.append(entry)
        meta.append(page_meta)

    next_page = end_idx + 1
    return {
        "pages": pages,
        "meta": meta,
        "total_pages": total,
        "next_page": next_page if end_idx < total else None,
        "done": end_idx >= total,
        "bilingual_mode": mode,
    }


def extract_text_from_pdf(path: Path) -> tuple[list[dict], list[dict]]:
    """
    Returns (pages, meta).
    pages entries may include bilingual speech columns:
      speech_en / speech_vi when the page is an EN|VI side-by-side table.

    Layout extraction is expensive; only use it while probing / once bilingual
    pages are confirmed. Non-bilingual books skip layout after the probe window.
    """
    batch = extract_pdf_batch(path, start_page=1, limit=10_000_000, bilingual_mode=None)
    return batch["pages"], batch["meta"]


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
