"""Free text-to-speech via Microsoft Edge neural voices (edge-tts)."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import edge_tts

from .voices import rate_for_speed, voices_for_segments

# Two Edge TTS calls can run together. A third concurrent call is more likely
# to be throttled, and a single lock makes the next clip slower than playback.
_TTS_CONCURRENCY = 2


class _TtsGate:
    """Limit TTS concurrency and let playback jump ahead of prefetch."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._used = 0
        self._foreground_waiting = 0
        self._cond = asyncio.Condition()

    async def acquire(self, foreground: bool) -> None:
        async with self._cond:
            if foreground:
                self._foreground_waiting += 1
            try:
                while self._used >= self._limit or (
                    not foreground and self._foreground_waiting > 0
                ):
                    await self._cond.wait()
                self._used += 1
            finally:
                if foreground:
                    self._foreground_waiting -= 1
                    self._cond.notify_all()

    async def release(self) -> None:
        async with self._cond:
            self._used = max(0, self._used - 1)
            self._cond.notify_all()


_tts_gate = _TtsGate(_TTS_CONCURRENCY)

_PAUSE_AFTER = {
    ",": " ",
    ";": " ",
    ":": " ",
    ".": " ",
    "?": " ",
    "!": " ",
    "…": " ",
}


def prepare_speech_text(text: str) -> str:
    """
    Keep punctuation intact and add light spacing so Edge TTS
    inserts natural pauses at , . ? ! and around quotes.
    """
    out = text.strip()
    for mark in (",", ".", "?", "!", "…", ";", ":"):
        out = out.replace(f" {mark}", mark)
    for mark, gap in _PAUSE_AFTER.items():
        parts = []
        i = 0
        while i < len(out):
            ch = out[i]
            parts.append(ch)
            if (
                ch == mark
                and i + 1 < len(out)
                and out[i + 1] not in " \n\"”’')]" + "".join(_PAUSE_AFTER)
            ):
                parts.append(gap)
            i += 1
        out = "".join(parts)
    return out


def _concat_mp3(parts: list[Path], out_path: Path) -> None:
    """Concatenate MP3 parts (works for Edge TTS output)."""
    with out_path.open("wb") as dest:
        for part in parts:
            dest.write(part.read_bytes())


async def _synthesize_one(
    speech: str,
    out_path: Path,
    *,
    voice: str,
    speed: float,
) -> Path:
    tmp_path = out_path.with_suffix(out_path.suffix + ".partial")
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            communicate = edge_tts.Communicate(
                speech,
                voice=voice,
                rate=rate_for_speed(speed),
            )
            await communicate.save(str(tmp_path))
            if tmp_path.exists() and tmp_path.stat().st_size > 0:
                tmp_path.replace(out_path)
                return out_path
            last_exc = RuntimeError("TTS wrote an empty file")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        await asyncio.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"TTS failed after retries: {last_exc}") from last_exc


async def synthesize_to_file(
    text: str,
    out_path: Path,
    *,
    voice: str,
    speed: float = 1.0,
    foreground: bool = True,
) -> tuple[Path, str]:
    """
    Synthesize text to MP3. For mixed EN/VI text, splits by language and
    speaks each run with the matching voice, then concatenates audio.

    `voice` is the user's preferred voice; the other language uses its default.
    `foreground` playback requests run before background prefetch.
    Returns (path, lang_label) where lang_label is 'en', 'vi', or 'mixed'.
    """
    speech = prepare_speech_text(text)
    if not speech:
        raise ValueError("Empty text for TTS")

    segments = voices_for_segments(speech, voice)
    if not segments:
        raise ValueError("Empty text for TTS")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    langs = {lang for lang, _vid, _seg in segments}
    lang_label = "mixed" if len(langs) > 1 else next(iter(langs))

    await _tts_gate.acquire(foreground)
    try:
        if len(segments) == 1:
            _lang, seg_voice, seg_text = segments[0]
            await _synthesize_one(
                prepare_speech_text(seg_text),
                out_path,
                voice=seg_voice,
                speed=speed,
            )
            return out_path, lang_label

        with tempfile.TemporaryDirectory(prefix="tts_mix_") as tmp:
            tmp_dir = Path(tmp)
            parts: list[Path] = []
            for i, (_lang, seg_voice, seg_text) in enumerate(segments):
                part = tmp_dir / f"part_{i:02d}.mp3"
                await _synthesize_one(
                    prepare_speech_text(seg_text),
                    part,
                    voice=seg_voice,
                    speed=speed,
                )
                parts.append(part)
            final_tmp = out_path.with_suffix(out_path.suffix + ".partial")
            _concat_mp3(parts, final_tmp)
            final_tmp.replace(out_path)
    finally:
        await _tts_gate.release()

    return out_path, lang_label


def synthesize_sync(
    text: str,
    out_path: Path,
    *,
    voice: str,
    speed: float = 1.0,
) -> tuple[Path, str]:
    return asyncio.run(
        synthesize_to_file(text, out_path, voice=voice, speed=speed)
    )
