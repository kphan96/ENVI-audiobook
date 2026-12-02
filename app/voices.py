"""Free Edge TTS voices for English and Vietnamese."""

from __future__ import annotations

import re

VOICES = {
    "en": [
        {"id": "en-US-AriaNeural", "name": "Aria (US Female)", "gender": "Female"},
        {"id": "en-US-GuyNeural", "name": "Guy (US Male)", "gender": "Male"},
        {"id": "en-US-JennyNeural", "name": "Jenny (US Female)", "gender": "Female"},
        {"id": "en-GB-SoniaNeural", "name": "Sonia (UK Female)", "gender": "Female"},
        {"id": "en-GB-RyanNeural", "name": "Ryan (UK Male)", "gender": "Male"},
        {"id": "en-AU-NatashaNeural", "name": "Natasha (AU Female)", "gender": "Female"},
    ],
    "vi": [
        {"id": "vi-VN-HoaiMyNeural", "name": "Hoài My (Nữ)", "gender": "Female"},
        {"id": "vi-VN-NamMinhNeural", "name": "Nam Minh (Nam)", "gender": "Male"},
    ],
}

DEFAULT_VOICE = {
    "en": "en-US-AriaNeural",
    "vi": "vi-VN-HoaiMyNeural",
}

# Speed presets map UI values to edge-tts rate strings
SPEED_PRESETS = {
    "0.75": "-25%",
    "0.9": "-10%",
    "1.0": "+0%",
    "1.1": "+10%",
    "1.25": "+25%",
    "1.5": "+50%",
}


def rate_for_speed(speed: float | str) -> str:
    key = f"{float(speed):.2g}" if isinstance(speed, float) else str(speed)
    # Normalize common forms
    mapping = {
        "0.75": "-25%",
        "0.9": "-10%",
        "0.90": "-10%",
        "1": "+0%",
        "1.0": "+0%",
        "1.00": "+0%",
        "1.1": "+10%",
        "1.10": "+10%",
        "1.25": "+25%",
        "1.5": "+50%",
        "1.50": "+50%",
    }
    if key in mapping:
        return mapping[key]
    # Approximate percentage from multiplier
    pct = int(round((float(speed) - 1.0) * 100))
    return f"{pct:+d}%"


VI_CHARS = set(
    "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
    "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴĐ"
)


def detect_language_hint(text: str = "") -> str:
    """Rough language hint from Vietnamese diacritics (works on short chunks too)."""
    sample = (text or "")[:2000]
    hits = sum(1 for ch in sample if ch in VI_CHARS)
    letters = sum(1 for ch in sample if ch.isalpha())
    if letters == 0:
        return "en"
    # Short mixed-language sentences: even one diacritic → Vietnamese
    if len(sample) < 120:
        return "vi" if hits >= 1 else "en"
    if len(sample) < 400:
        return "vi" if hits >= 2 else "en"
    return "vi" if hits >= 8 else "en"


def resolve_voice_for_text(text: str, preferred_voice: str | None = None) -> tuple[str, str]:
    """
    Pick a voice for this text segment.
    Keeps the user's preferred voice when it matches the segment language;
    otherwise falls back to that language's default (EN↔VI switching).
    """
    lang = detect_language_hint(text)
    preferred = (preferred_voice or "").strip()
    if lang == "vi":
        if preferred.lower().startswith("vi-"):
            return preferred, lang
        return DEFAULT_VOICE["vi"], lang
    if preferred.lower().startswith("en-"):
        return preferred, lang
    return DEFAULT_VOICE["en"], lang


# English clause starters used to detect VI→EN switches mid-paragraph
# (e.g. Vietnamese title then English body with no period between).
_EN_CLAUSE_START = re.compile(
    r"(?<=[\s\"“‘(:\-\u2013\u2014])"
    r"("
    r"(?:If|The|This|That|These|Those|There|Here|When|While|Although|However|"
    r"After|Before|Once|Since|Until|Unless|Because|Meanwhile|Moreover|"
    r"Furthermore|Indeed|Actually|Perhaps|Maybe|You|We|They|He|She|It|"
    r"Have|Has|Had|Are|Was|Were|Be|Been|Being|Can|Could|Would|Should|"
    r"May|Might|Will|Do|Does|Did|In|On|At|For|With|From|As|But|So|And|"
    r"A|An|Not|No|Yes|Please|Thank|Thanks|Hello|Hi|Dear|Chapter|Part|"
    r"Section|Introduction|Conclusion|Note|Warning|Important)"
    r"\b"
    r"(?:\s+[A-Za-z][A-Za-z'\-]*){2,}"  # need a real English run, not one word
    r")",
    re.UNICODE,
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.?!…])\s+")


def _has_vi(text: str) -> bool:
    return any(ch in VI_CHARS for ch in text)


def _split_mixed_unit(text: str) -> list[tuple[str, str]]:
    """Split one sentence/paragraph that may contain VI then EN (or vice versa)."""
    text = text.strip()
    if not text:
        return []
    if not _has_vi(text):
        return [("en", text)]
    # Pure Vietnamese (no long ASCII letter runs) — keep as vi
    ascii_words = re.findall(r"\b[A-Za-z]{4,}\b", text)
    vi_hits = sum(1 for ch in text if ch in VI_CHARS)
    if vi_hits >= 1 and len(ascii_words) < 4:
        return [("vi", text)]

    parts: list[tuple[str, str]] = []
    remaining = text
    safety = 0
    while remaining and safety < 20:
        safety += 1
        if not _has_vi(remaining):
            parts.append(("en", remaining.strip()))
            break

        match = None
        for candidate in _EN_CLAUSE_START.finditer(remaining):
            prefix = remaining[: candidate.start()]
            # English clause must appear after some Vietnamese content
            if _has_vi(prefix) and not _has_vi(candidate.group(1)[:50]):
                match = candidate
                break

        if not match:
            parts.append(("vi", remaining.strip()))
            break

        left = remaining[: match.start()].strip()
        right = remaining[match.start() :].strip()
        if left:
            parts.append(("vi", left))
        remaining = right
        # If the remainder is mostly English, take it; else keep looping
        if not _has_vi(remaining):
            parts.append(("en", remaining))
            break

    return [(lang, seg) for lang, seg in parts if seg]


def split_text_by_language(text: str) -> list[tuple[str, str]]:
    """
    Split text into (lang, segment) runs for mixed EN/VI content.
    Consecutive same-language segments are merged.
    """
    text = (text or "").strip()
    if not text:
        return []

    units: list[tuple[str, str]] = []
    for piece in _SENTENCE_SPLIT.split(text):
        piece = piece.strip()
        if piece:
            units.extend(_split_mixed_unit(piece))

    if not units:
        return [(detect_language_hint(text), text)]

    merged: list[tuple[str, str]] = []
    for lang, seg in units:
        if merged and merged[-1][0] == lang:
            merged[-1] = (lang, f"{merged[-1][1]} {seg}")
        else:
            merged.append((lang, seg))
    return merged


def voices_for_segments(
    text: str, preferred_voice: str | None = None
) -> list[tuple[str, str, str]]:
    """Return [(lang, voice_id, segment_text), ...] for TTS."""
    preferred = (preferred_voice or "").strip()
    out: list[tuple[str, str, str]] = []
    for lang, seg in split_text_by_language(text):
        if lang == "vi":
            voice = preferred if preferred.lower().startswith("vi-") else DEFAULT_VOICE["vi"]
        else:
            voice = preferred if preferred.lower().startswith("en-") else DEFAULT_VOICE["en"]
        out.append((lang, voice, seg))
    return out
