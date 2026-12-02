"""Detect and split EN|VI side-by-side (bilingual table) PDF pages."""

from __future__ import annotations

import re
from statistics import median

from .voices import VI_CHARS, detect_language_hint

_MULTI_SPACE = re.compile(r"[ \t]{2,}")
_GAP = re.compile(r" {4,}")


def _vi_score(text: str) -> float:
    letters = sum(1 for ch in text if ch.isalpha())
    if letters == 0:
        return 0.0
    hits = sum(1 for ch in text if ch in VI_CHARS)
    return hits / letters


def _collapse_column(lines: list[str]) -> str:
    """Join column lines into readable prose (collapse layout padding)."""
    out: list[str] = []
    prev_blank = False
    for raw in lines:
        line = _MULTI_SPACE.sub(" ", (raw or "").strip())
        if not line:
            if out and not prev_blank:
                out.append("")
            prev_blank = True
            continue
        out.append(line)
        prev_blank = False
    # Soft-join wrapped lines within a column
    merged: list[str] = []
    for line in out:
        if not line:
            if merged and merged[-1] != "":
                merged.append("")
            continue
        if not merged or merged[-1] == "":
            merged.append(line)
            continue
        prev = merged[-1]
        if prev.endswith((".", "?", "!", "…", ":")):
            merged.append(line)
        elif line[:1].islower() or line[:1] in "'\"“‘’)":
            merged[-1] = f"{prev} {line}"
        elif len(prev) >= 35 and not prev.endswith((".", "?", "!", "…")):
            merged[-1] = f"{prev} {line}"
        else:
            merged.append(line)
    return "\n".join(merged).strip()


def _widest_gutter(line: str) -> tuple[int, int] | None:
    """
    Return (center, width) of the widest interior space gap with text on both sides.
    Ignores leading indentation.
    """
    best: tuple[int, int] | None = None  # (width, center)
    for m in _GAP.finditer(line):
        left = line[: m.start()].strip()
        right = line[m.end() :].strip()
        if not left or not right:
            continue
        width = m.end() - m.start()
        center = (m.start() + m.end()) // 2
        if best is None or width > best[0]:
            best = (width, center)
    if best is None:
        return None
    return best[1], best[0]


def _density_valley_split(lines: list[str]) -> int | None:
    """
    Find a mid-page column where few lines have non-space characters
    (the gutter between EN and VI columns).
    """
    widths = [len(ln) for ln in lines if ln.strip()]
    if not widths:
        return None
    max_w = max(widths)
    if max_w < 60:
        return None

    density = [0] * max_w
    content_lines = 0
    for ln in lines:
        if not ln.strip():
            continue
        content_lines += 1
        for i, ch in enumerate(ln):
            if not ch.isspace():
                density[i] += 1
    if content_lines < 4:
        return None

    lo = int(max_w * 0.32)
    hi = int(max_w * 0.72)
    if hi <= lo + 4:
        return None

    # Smooth density with a small window, then take the minimum valley
    window = 3
    best_pos = None
    best_score = None
    for i in range(lo, hi):
        a = max(0, i - window)
        b = min(max_w, i + window + 1)
        score = sum(density[a:b]) / (b - a)
        if best_score is None or score < best_score:
            best_score = score
            best_pos = i

    if best_pos is None or best_score is None:
        return None
    # Gutter should be clearly emptier than the page average
    avg = sum(density) / max_w
    if best_score > avg * 0.55:
        return None
    return best_pos


def find_column_split(layout_text: str) -> int | None:
    """
    Infer the character column where left/right bilingual text splits.
    Prefer density valley; fall back to median of widest per-line gutters.
    """
    lines = [ln.rstrip("\n") for ln in (layout_text or "").splitlines()]
    valley = _density_valley_split(lines)
    if valley is not None:
        return valley

    centers: list[int] = []
    for ln in lines:
        if not ln.strip():
            continue
        gut = _widest_gutter(ln)
        if gut and gut[1] >= 6:  # require a reasonably wide gutter
            centers.append(gut[0])

    if len(centers) < 3:
        return None

    split = int(median(centers))
    widths = [len(ln) for ln in lines if ln.strip()]
    max_w = max(widths) if widths else 0
    if max_w and (split < max_w * 0.28 or split > max_w * 0.78):
        return None
    return split


def split_layout_columns(layout_text: str) -> tuple[str, str] | None:
    """
    Split layout-mode PDF text into (left_column, right_column).
    Returns None when columns cannot be established.
    """
    split = find_column_split(layout_text)
    if split is None:
        return None

    left_lines: list[str] = []
    right_lines: list[str] = []
    for ln in (layout_text or "").splitlines():
        stripped = ln.strip()
        if not stripped:
            left_lines.append("")
            right_lines.append("")
            continue

        # Full-width / centered banner (single block spanning the gutter):
        # assign by language rather than slicing through the middle.
        gut = _widest_gutter(ln)
        if gut is None:
            # Only one text region on this line
            # If mostly in the left half → left; right half → right
            start = len(ln) - len(ln.lstrip(" "))
            if start >= split - 2:
                left_lines.append("")
                right_lines.append(ln)
            elif start + len(stripped) <= split + 2:
                left_lines.append(ln)
                right_lines.append("")
            else:
                # Centered title spanning both — skip from columns (cover noise)
                # unless clearly one language; keep on both lightly via skip.
                left_lines.append("")
                right_lines.append("")
            continue

        padded = ln if len(ln) >= split else ln.ljust(split)
        left_lines.append(padded[:split])
        right_lines.append(padded[split:])

    left = _collapse_column(left_lines)
    right = _collapse_column(right_lines)
    if len(left) < 40 or len(right) < 40:
        return None
    return left, right


def classify_bilingual_columns(
    left: str, right: str
) -> dict[str, str] | None:
    """
    If left/right are clearly EN vs VI (either orientation), return
    {"en": en_text, "vi": vi_text}. Otherwise None.
    """
    left_vi = _vi_score(left)
    right_vi = _vi_score(right)
    left_lang = detect_language_hint(left)
    right_lang = detect_language_hint(right)

    # Need opposite languages with a meaningful VI diacritic gap
    if left_lang == "en" and right_lang == "vi" and right_vi >= 0.02 and left_vi < right_vi:
        return {"en": left, "vi": right}
    if left_lang == "vi" and right_lang == "en" and left_vi >= 0.02 and right_vi < left_vi:
        return {"en": right, "vi": left}

    # Strong diacritic signal even if short-title heuristics disagree
    if right_vi >= 0.04 and left_vi < 0.015 and len(left) >= 60 and len(right) >= 60:
        return {"en": left, "vi": right}
    if left_vi >= 0.04 and right_vi < 0.015 and len(left) >= 60 and len(right) >= 60:
        return {"en": right, "vi": left}
    return None


def extract_bilingual_columns(layout_text: str) -> dict[str, str] | None:
    """Full pipeline: layout text → {en, vi} or None."""
    cols = split_layout_columns(layout_text)
    if not cols:
        return None
    return classify_bilingual_columns(cols[0], cols[1])
