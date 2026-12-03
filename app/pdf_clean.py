"""Clean common PDF extraction artifacts before chunking/TTS."""

from __future__ import annotations

import re

# Some Vietnamese PDFs (Word → PDF with a WinAnsi Cambria subset) draw
# ÀÁÂ / àáâã using punctuation code points. Display looks fine; extraction
# returns [, \, ], {, |, }, ~. Remap only when Vietnamese + this pattern appear.
_WINANSI_VI_GLYPH_MAP = str.maketrans(
    {
        "[": "À",
        "\\": "Á",
        "]": "Â",
        "{": "à",
        "|": "á",
        "}": "â",
        "~": "ã",
    }
)
_VI_MARKERS = re.compile(
    r"[ăâêôơưđĂÂÊÔƠƯĐáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]",
    re.IGNORECASE,
)
_WINANSI_VI_MOJIBAKE = re.compile(
    r"[A-Za-zĂÂÊÔƠƯĐăâêôơưđ][\[\\\]{|}~]|[\[\\\]{|}~][A-Za-zĂÂÊÔƠƯĐăâêôơưđ]"
)

# Running footer like: "4.of.119.| unity .com© 2022 Unity Technologies"
_FOOTER_DOTTED = re.compile(
    r"(?im)^\s*\d+\.of\.\d+\.\|\s*unity\s*\.?\s*com©?[^\n]*$"
)
_FOOTER_SPACED = re.compile(
    r"(?im)^\s*\d+\s+of\s+\d+\s*\|?\s*unity\s*\.?com©?[^\n]*$"
)
_HEADER_FOOTER_LINE = re.compile(
    r"(?i)^(?:"
    r"\d+\s*of\s*\d+\b.*|"
    r".*\bunity\s*\.?com\b.*|"
    r"©\s*\d{4}.*|"
    r"copyright\b.*|"
    r"page\s+\d+(?:\s+of\s+\d+)?|"
    r"\d{1,4}"
    r")$"
)
_TOC_LEADERS = re.compile(r"(?:\.\s*){3,}|\.{3,}")
_DOTTED_TOKEN = re.compile(r"([A-Za-z0-9]+)\.([A-Za-z][A-Za-z0-9]*)")
_MENU_DOT_GT = re.compile(r"\s*\.?\s*>\s*\.?\s*")
_MULTI_SPACE = re.compile(r"[ \t]+")
_TOC_TITLE = re.compile(
    r"(?i)^(contents|table of contents|mục lục|muc luc|index|nội dung|noi dung)\s*$"
)
_TOC_ENTRY = re.compile(r"^.+?\s+\d{1,4}$")
_ABBREV_LEFT = {"e", "i", "u", "v", "a"}
_ABBREV_RIGHT = {"g", "e", "s", "a"}


def _replace_dotted_spaces(text: str) -> str:
    """Turn Project.setup / 2D.rendering into spaced words; keep e.g. / U.S."""

    def repl(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if len(left) == 1 and len(right) == 1:
            return match.group(0)
        if left.lower() in _ABBREV_LEFT and right.lower() in _ABBREV_RIGHT:
            return match.group(0)
        return f"{left} {right}"

    prev = None
    while prev != text:
        prev = text
        text = _DOTTED_TOKEN.sub(repl, text)
    return text


def _drop_comparison_table_blocks(lines: list[str]) -> list[str]:
    """
    Remove Pros/Cons comparison tables and multi-column cell wraps
    BEFORE soft-wrapping, so table fragments are not glued into sentences.
    """
    out: list[str] = []
    in_table = False
    i = 0
    n = len(lines)

    def _ahead_has_pros_cons(idx: int) -> bool:
        for j in range(idx + 1, min(idx + 6, n)):
            t = lines[j].strip()
            if not t:
                continue
            if _PROS_CONS_HEADER.match(t) or _PROS_OR_CONS.match(t):
                return True
            # Still in tip/prose section — keep scanning a bit further
            if t.startswith(("—", "–", "-")):
                continue
            # Unrelated prose — stop looking
            if len(t) >= 50 and t.endswith((".", "?", "!", "…")):
                return False
        return False

    while i < n:
        s = lines[i].strip()
        if not s:
            if not in_table and out and out[-1] != "":
                out.append("")
            i += 1
            continue

        if not in_table:
            if _PROS_CONS_HEADER.match(s) or _PROS_OR_CONS.match(s):
                in_table = True
                i += 1
                continue
            # Column headers / labels immediately above a Pros/Cons grid
            # (do not treat dashed tips "— …" as table headers)
            if (
                _ahead_has_pros_cons(i)
                and len(s) <= 90
                and not s.endswith((".", "?", "!", "…"))
                and not s.startswith(("—", "–", "•", "●", "▪", "◦"))
            ):
                in_table = True
                i += 1
                continue
            out.append(s)
            i += 1
            continue

        # in_table: skip until a clear prose sentence (not a bullet fragment)
        if (
            len(s) >= 60
            and s.endswith((".", "?", "!", "…"))
            and not s.startswith(("•", "●", "▪", "◦"))
            and not is_comparison_table_fragment(s)
        ):
            in_table = False
            out.append(s)
            i += 1
            continue
        i += 1

    return out


def fix_winansi_vietnamese_glyphs(text: str) -> str:
    """
    Repair Vietnamese letters stored as WinAnsi punctuation code points.

    Example: H[NH → HÀNH, c|c → các, l{ → là, đ}y → đây, v~ → vã.
    """
    if not text or not _VI_MARKERS.search(text):
        return text
    if not _WINANSI_VI_MOJIBAKE.search(text):
        return text
    return text.translate(_WINANSI_VI_GLYPH_MAP)


def clean_pdf_text(
    raw: str,
    *,
    for_speech: bool = False,
    bilingual_column: bool = False,
) -> str:
    """
    Normalize extracted PDF text for display, or for speech when for_speech=True.

    bilingual_column=True: text is already one language column from an EN|VI
    side-by-side page — do not strip it as a Pros/Cons comparison table.
    """
    if not raw:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = fix_winansi_vietnamese_glyphs(text)
    text = _FOOTER_DOTTED.sub("", text)
    text = _FOOTER_SPACED.sub("", text)
    text = _TOC_LEADERS.sub(" ", text)
    text = _replace_dotted_spaces(text)
    text = re.sub(r":\s*\.(?=\S)", ": ", text)
    text = re.sub(r":\s*\.(\s|$)", r":\1", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"\s+([.?!…,;:])", r"\1", text)
    text = _MENU_DOT_GT.sub(" > ", text)

    lines: list[str] = []
    prev_blank = False
    for line in text.split("\n"):
        line = _MULTI_SPACE.sub(" ", line).strip()
        if not line:
            if lines and not prev_blank:
                lines.append("")
            prev_blank = True
            continue
        # Drop obvious header/footer lines from cleaned page text too
        if _HEADER_FOOTER_LINE.match(line):
            continue
        lines.append(line)
        prev_blank = False

    if for_speech and not bilingual_column:
        # Must run before soft-wrap merge — table cells are short lines
        lines = _drop_comparison_table_blocks(lines)

    merged = _merge_soft_wraps(lines)
    merged = _merge_all_caps_runs(merged)
    return "\n".join(merged).strip()


def looks_like_toc_entry(line: str) -> bool:
    """Title … page-number rows used in tables of contents."""
    s = line.strip()
    if not s or len(s) > 120:
        return False
    if s.endswith((".", "?", "!", "…")):
        return False
    if not _TOC_ENTRY.match(s):
        return False
    # Avoid matching normal sentences that happen to end in a year-like number
    # unless the line is short/title-like (few commas, no lowercase prose run).
    if s.count(",") >= 2:
        return False
    words = s.split()
    if len(words) < 2:
        return False
    # Last token is the page number
    if not words[-1].isdigit():
        return False
    return True


def is_toc_page(text: str) -> bool:
    """True when a page is (or continues) a table of contents."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return False

    titled = bool(_TOC_TITLE.match(lines[0]))
    body = lines[1:] if titled else lines
    if not body and titled:
        return True

    entries = sum(1 for ln in body if looks_like_toc_entry(ln))
    if titled and (entries >= 2 or (body and entries / len(body) >= 0.45)):
        return True
    # Continuation TOC pages often have no "Contents" heading
    if len(body) >= 5 and entries / len(body) >= 0.65:
        return True
    if len(body) >= 8 and entries >= 6:
        return True
    return False


_VISUAL_CAPTION = re.compile(
    r"(?i)^(?:"
    r"(?:figure|fig\.?|table|chart|diagram|illustration|photo|photograph|"
    r"screenshot|drawing|plate|exhibit|schema|graph)\s*[\dIVXivx]*\s*[:.)\-]|"
    r"(?:figure|fig\.?|table|chart|diagram|illustration)\s+\d|"
    r"image\s+from\b|"
    r"(?:source|credit|courtesy|photo\s+credit)\s*:|"
    r"(?:hình|bảng|biểu đồ|ảnh|sơ đồ|đồ thị)\s*[\d.:)]"
    r")"
)
# Standalone short credits / labels under visuals
_VISUAL_CREDIT = re.compile(
    r"(?i)^(?:"
    r"image\s+from\b.*|"
    r"illustration\s+of\b.*|"
    r"photo\s+by\b.*|"
    r"diagram\s+(?:of|showing|illustrates)\b.*"
    r")$"
)


def is_visual_caption(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if _VISUAL_CAPTION.match(s) or _VISUAL_CREDIT.match(s):
        return True
    # Short lines that are only a visual noun + optional number
    if re.match(
        r"(?i)^(figure|fig\.?|table|chart|diagram|illustration|photo|image)\s*\d*$",
        s,
    ):
        return True
    return False


_PROS_CONS_HEADER = re.compile(
    r"(?i)^(?:•\s*)?(?:pros|cons)(?:\s+(?:pros|cons))+$"
)
_PROS_OR_CONS = re.compile(r"(?i)^(?:•\s*)?(?:pros|cons)$")
_BULLET_FRAG = re.compile(r"^[•●▪◦\-–—]\s*")


def is_table_or_data_line(line: str) -> bool:
    """Detect spreadsheet-like / chart-label rows that should not be spoken."""
    s = line.strip()
    if not s:
        return False
    # Table pipes sit on boundaries/spaces — not glued inside words (PDF mojibake).
    if len(re.findall(r"(?:^|\s)\|(?:\s|$)", s)) >= 2:
        return True
    if "\t" in s and len(s.split("\t")) >= 3:
        return True
    if _PROS_CONS_HEADER.match(s) or _PROS_OR_CONS.match(s):
        return True
    # Many numeric cells, little prose
    nums = re.findall(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w.])", s)
    words = re.findall(r"[A-Za-zÀ-ỹĐđ]{2,}", s)
    if len(nums) >= 4 and len(words) <= 3:
        return True
    if len(nums) >= 6:
        return True
    # Dense short token rows (axis tick labels, legend chips)
    tokens = s.split()
    if 3 <= len(tokens) <= 12 and all(len(t) <= 8 for t in tokens):
        if sum(ch.isdigit() for ch in s) >= max(3, len(s) // 4):
            return True
    return False


def is_table_column_header_row(line: str) -> bool:
    """
    Multi-column headers like:
    'Frame by frame 2D skeletal' / 'Shaders Animation clips Particle System'
    'Tilemaps Sprites Sprite Shape'
    """
    s = line.strip()
    if not s or len(s) > 90:
        return False
    if s.endswith((".", "?", "!", "…")):
        return False
    words = s.split()
    if not (2 <= len(words) <= 8):
        return False
    # Mostly capitalized tokens, no real sentence verbs
    caps = sum(1 for w in words if w[:1].isupper())
    if caps < max(2, len(words) - 1):
        return False
    if any(w.lower() in {"the", "and", "with", "from", "that", "this", "are", "is"} for w in words):
        return False
    return True


def is_diagram_label_line(line: str) -> bool:
    """Very short non-sentence fragments typical of diagram callouts."""
    s = line.strip()
    if not s or len(s) > 28:
        return False
    if s.endswith((".", "?", "!", "…", ":")):
        return False
    words = s.split()
    if len(words) > 4:
        return False
    # Avoid dropping real short headings like "Introduction" / "Author"
    if len(words) <= 2 and s[:1].isupper() and not any(ch.isdigit() for ch in s):
        return False
    # Label-like: mostly lowercase fragments, arrows, units
    if re.search(r"[→←↔▶►▪●•]|->|<-", s):
        return True
    if re.fullmatch(r"[\w%°+\-/]+(?:\s+[\w%°+\-/]+){0,3}", s) and len(s) <= 18:
        if any(ch.isdigit() for ch in s):
            return True
    return False


def is_comparison_table_fragment(line: str) -> bool:
    """
    Wrapped Pros/Cons cell text from comparison tables, e.g.
    '• Artistic look' / '• Can animate' / 'everything (easy'
    """
    s = line.strip()
    if not s:
        return False
    body = _BULLET_FRAG.sub("", s).strip()
    if not body:
        return True
    # Short wrapped fragments without sentence ending
    if len(body) <= 42 and not body.endswith((".", "?", "!", "…")):
        # Typical table cell wrap: starts lowercase mid-phrase, or short bullet
        if body[:1].islower():
            return True
        if s.startswith(("•", "●", "▪", "◦")) and len(body.split()) <= 8:
            return True
        if len(body.split()) <= 5 and "(" in body and not body.endswith(")"):
            return True
    return False


def is_mostly_comparison_table_page(text: str) -> bool:
    """Whole page dominated by Pros/Cons comparison table fragments."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 12:
        return False
    markers = sum(
        1
        for ln in lines
        if _PROS_CONS_HEADER.match(ln)
        or _PROS_OR_CONS.match(ln)
        or is_comparison_table_fragment(ln)
    )
    short = sum(1 for ln in lines if len(ln) <= 32)
    if markers >= 8 and short / len(lines) >= 0.55:
        return True
    if short / len(lines) >= 0.75 and len(lines) >= 25:
        return True
    return False


def speech_text_from_page(
    text: str,
    *,
    image_count: int = 0,
    bilingual_column: bool = False,
) -> str:
    """
    Text that should be read aloud: no TOC, headers/footers, captions,
    data/comparison tables, diagram labels, or image-only scraps.

    bilingual_column=True skips Pros/Cons / multi-column table filters —
    the text is already a single language column from a translation layout.
    """
    text = (text or "").strip()
    if not text or is_toc_page(text):
        return ""

    if bilingual_column:
        # Keep prose; only drop headers/footers and TOC-style rows
        kept_bi: list[str] = []
        prev_blank_bi = False
        for raw_line in text.splitlines():
            s = raw_line.strip()
            if not s:
                if kept_bi and not prev_blank_bi:
                    kept_bi.append("")
                prev_blank_bi = True
                continue
            if _HEADER_FOOTER_LINE.match(s) or looks_like_toc_entry(s):
                continue
            if is_visual_caption(s):
                continue
            kept_bi.append(s)
            prev_blank_bi = False
        speech = "\n".join(kept_bi).strip()
        if image_count > 0 and len(speech) < 90:
            return ""
        return speech

    lines = [ln.rstrip() for ln in text.splitlines()]
    kept: list[str] = []
    prev_blank = False
    skip_visual_block = False
    skip_table_block = False
    short_run = 0

    for raw_line in lines:
        s = raw_line.strip()
        if not s:
            if skip_visual_block:
                skip_visual_block = False
            # Do not end table mode on blank — cell groups often have blanks
            if kept and not prev_blank:
                kept.append("")
            prev_blank = True
            short_run = 0
            continue

        if _HEADER_FOOTER_LINE.match(s) or looks_like_toc_entry(s):
            continue

        # Enter comparison / multi-column table mode
        if (
            _PROS_CONS_HEADER.match(s)
            or _PROS_OR_CONS.match(s)
            or (is_table_column_header_row(s) and short_run >= 0)
        ):
            # Column header alone isn't enough unless nearby pros/cons or
            # we already see a short-line run starting.
            if _PROS_CONS_HEADER.match(s) or _PROS_OR_CONS.match(s):
                skip_table_block = True
                continue
            if is_table_column_header_row(s):
                # Peek: treat as table start when followed by Pros/Cons style
                # content — handled by short_run latch below as well.
                pass

        if is_visual_caption(s):
            skip_visual_block = True
            continue

        if skip_visual_block:
            if is_table_or_data_line(s) or is_diagram_label_line(s) or len(s) < 45:
                continue
            skip_visual_block = False

        # Latch onto dense short-line runs (extracted table cells)
        if len(s) <= 32 and (
            is_comparison_table_fragment(s)
            or s.startswith(("•", "●", "▪", "◦"))
            or (not s.endswith((".", "?", "!", "…")) and len(s.split()) <= 6)
        ):
            short_run += 1
        else:
            if short_run >= 5 and not s.endswith((".", "?", "!", "…")):
                # still inside fragmented table
                short_run += 1
            else:
                short_run = 0

        if short_run >= 5:
            skip_table_block = True

        if skip_table_block:
            # Leave table when a real prose sentence appears
            if (
                len(s) >= 55
                and s.endswith((".", "?", "!", "…"))
                and not is_comparison_table_fragment(s)
                and not s.startswith(("•", "●", "▪", "◦"))
            ):
                skip_table_block = False
                short_run = 0
            elif _PROS_CONS_HEADER.match(s) or _PROS_OR_CONS.match(s) or is_comparison_table_fragment(s):
                continue
            elif len(s) <= 45 and not s.endswith((".", "?", "!", "…")):
                continue
            elif is_table_column_header_row(s) or is_table_or_data_line(s):
                continue
            else:
                # ambiguous short heading inside/after table — skip
                if len(s) < 55 and not s.endswith((".", "?", "!", "…")):
                    continue
                skip_table_block = False
                short_run = 0

        if is_table_or_data_line(s) or is_table_column_header_row(s):
            # Start skipping from column headers when page is table-heavy
            if is_mostly_comparison_table_page(text) or _PROS_CONS_HEADER.match(s):
                skip_table_block = True
            continue
        if is_diagram_label_line(s) or is_comparison_table_fragment(s):
            continue

        kept.append(s)
        prev_blank = False

    speech = "\n".join(kept).strip()

    # If the page is almost entirely a comparison table, keep only a short
    # title/intro (first 1–2 non-table lines) or skip entirely when empty.
    if is_mostly_comparison_table_page(text):
        intro: list[str] = []
        for ln in text.splitlines():
            s = ln.strip()
            if not s:
                if intro:
                    break
                continue
            if (
                _PROS_CONS_HEADER.match(s)
                or _PROS_OR_CONS.match(s)
                or is_comparison_table_fragment(s)
                or is_table_column_header_row(s)
                or s.startswith(("•", "●", "▪", "◦"))
            ):
                break
            if len(s) <= 80 and not s.endswith((".", "?", "!", "…")):
                intro.append(s)
                if len(intro) >= 2:
                    break
                continue
            if s.endswith((".", "?", "!", "…")) and len(s) >= 40:
                intro.append(s)
                break
            break
        speech = "\n".join(intro).strip()

    # Image-heavy page with almost no remaining prose → skip for audio
    if image_count > 0 and len(speech) < 90:
        return ""
    if image_count >= 2 and len(speech) < 140 and speech.count("\n") <= 2:
        return ""
    return speech


def _is_all_caps_line(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    if len(letters) < 3:
        return False
    return sum(1 for c in letters if c.isupper()) / len(letters) >= 0.85


def _merge_all_caps_runs(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if (
            out
            and out[-1]
            and _is_all_caps_line(out[-1])
            and _is_all_caps_line(line)
            and not re.search(r"\d{1,4}$", out[-1])
        ):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return out


def _is_toc_or_heading(line: str) -> bool:
    if looks_like_toc_entry(line):
        return True
    if len(line) <= 48 and not line.endswith((",", ";", ":")):
        letters = [c for c in line if c.isalpha()]
        if letters and sum(1 for c in letters if c.isupper()) / len(letters) > 0.35:
            return True
    return False


def _merge_soft_wraps(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue
        if not out or out[-1] == "":
            out.append(line)
            continue
        prev = out[-1]
        if _should_join(prev, line):
            out[-1] = f"{prev} {line}"
        else:
            out.append(line)
    return out


def _should_join(prev: str, nxt: str) -> bool:
    if prev.endswith((".", "?", "!", "…")):
        return False
    if prev.endswith((":", ",", ";", "-")):
        return True
    if _is_toc_or_heading(prev) and (nxt[:1].isupper() or _is_toc_or_heading(nxt)):
        return False
    if nxt[:1].islower() or nxt[:1] in "'\"“‘’)":
        return True
    if re.match(r"^\d", nxt) and prev.endswith(":"):
        return True
    if len(prev) >= 45 and len(nxt) >= 35:
        return True
    return False
