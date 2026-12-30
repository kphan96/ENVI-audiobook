"""Free text-to-speech via Microsoft Edge neural voices (edge-tts)."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from pathlib import Path

import edge_tts

from .speech_numbers import (
    format_numbers_for_speech,
    repair_split_thousands,
    separator_inside_number,
)
from .voices import rate_for_speed, voices_for_segments

logger = logging.getLogger("envi-audiobook")

# Two Edge TTS calls can run together. A third concurrent call is more likely
# to be throttled, and a single lock makes the next clip slower than playback.
_TTS_CONCURRENCY = 2
_TTS_ATTEMPTS = 5
_TTS_ATTEMPT_TIMEOUT = 50
_SERIAL_COOLDOWN_SEC = 25
_CONNECTION_MARKERS = (
    "1006",
    "no audio was received",
    "closed the connection",
    "connection closed",
    "cannot connect",
    "timed out",
    "timeout",
)
_serial_until = 0.0


class TtsPriority:
    """Shared priority for one synthesis job.

    Prefetch may start a clip in the background. If playback later waits on
    that same clip, the job is promoted so it is not stuck behind newer work.
    """

    def __init__(self, foreground: bool = False) -> None:
        self.foreground = bool(foreground)
        self.queued = False
        self._gate: _TtsGate | None = None

    async def promote(self) -> None:
        if self.foreground:
            return
        self.foreground = True
        gate = self._gate or _tts_gate
        if self.queued:
            await gate.notify()


def _priority_is_foreground(foreground: bool | TtsPriority) -> bool:
    if isinstance(foreground, TtsPriority):
        return foreground.foreground
    return bool(foreground)


class _TtsGate:
    """Limit TTS concurrency and let playback jump ahead of prefetch."""

    def __init__(self, limit: int) -> None:
        self._max_limit = max(1, int(limit))
        self._limit = self._max_limit
        self._used = 0
        self._foreground_waiting = 0
        self._cond = asyncio.Condition()

    async def notify(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def acquire(self, foreground: bool | TtsPriority) -> None:
        priority = foreground if isinstance(foreground, TtsPriority) else None
        counted = False
        async with self._cond:
            if priority is not None:
                priority.queued = True
                priority._gate = self
            if _priority_is_foreground(foreground):
                self._foreground_waiting += 1
                counted = True
            try:
                while True:
                    self._restore_limit_if_ready()
                    if (
                        priority is not None
                        and priority.foreground
                        and not counted
                    ):
                        self._foreground_waiting += 1
                        counted = True
                    now_foreground = _priority_is_foreground(foreground)
                    if self._used < self._limit and (
                        now_foreground or self._foreground_waiting == 0
                    ):
                        break
                    await self._cond.wait()
                self._used += 1
            finally:
                if priority is not None:
                    priority.queued = False
                if counted:
                    self._foreground_waiting = max(0, self._foreground_waiting - 1)
                    self._cond.notify_all()

    async def release(self) -> None:
        async with self._cond:
            self._used = max(0, self._used - 1)
            self._cond.notify_all()

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, min(self._max_limit, int(limit)))

    def _restore_limit_if_ready(self) -> None:
        if self._limit < self._max_limit and time.monotonic() >= _serial_until:
            self._limit = self._max_limit
            self._cond.notify_all()


_tts_gate = _TtsGate(_TTS_CONCURRENCY)


def is_tts_connection_drop(exc: BaseException | str) -> bool:
    text = str(exc or "").lower()
    return any(marker in text for marker in _CONNECTION_MARKERS)


def public_tts_error(exc: BaseException | str) -> str:
    """Short message for the player. Full Edge TTS detail stays in the server log."""
    if is_tts_connection_drop(exc):
        return "Speech service closed the connection. Press Play to try again."
    return "Speech synthesis failed. Press Play to try again."


def note_tts_connection_drop() -> None:
    """After a dropped Edge connection, synthesize one clip at a time for a while."""
    global _serial_until
    _serial_until = time.monotonic() + _SERIAL_COOLDOWN_SEC
    _tts_gate.set_limit(1)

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
    out = repair_split_thousands(text.strip())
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
                and not separator_inside_number(out, i)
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
    for attempt in range(_TTS_ATTEMPTS):
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            communicate = edge_tts.Communicate(
                speech,
                voice=voice,
                rate=rate_for_speed(speed),
            )
            await asyncio.wait_for(
                communicate.save(str(tmp_path)),
                timeout=_TTS_ATTEMPT_TIMEOUT,
            )
            if tmp_path.exists() and tmp_path.stat().st_size > 0:
                tmp_path.replace(out_path)
                return out_path
            last_exc = RuntimeError("TTS wrote an empty file")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if is_tts_connection_drop(exc):
                note_tts_connection_drop()
            logger.warning(
                "Edge TTS attempt %s/%s failed: %s",
                attempt + 1,
                _TTS_ATTEMPTS,
                exc,
            )
        if attempt + 1 < _TTS_ATTEMPTS:
            await asyncio.sleep(min(6.0, 1.0 * (2 ** attempt)))
    logger.warning("Edge TTS failed after retries: %s", last_exc)
    raise RuntimeError(public_tts_error(last_exc or "TTS failed")) from last_exc


async def synthesize_to_file(
    text: str,
    out_path: Path,
    *,
    voice: str,
    speed: float = 1.0,
    foreground: bool | TtsPriority = True,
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
            lang, seg_voice, seg_text = segments[0]
            await _synthesize_one(
                format_numbers_for_speech(prepare_speech_text(seg_text), lang),
                out_path,
                voice=seg_voice,
                speed=speed,
            )
            return out_path, lang_label

        with tempfile.TemporaryDirectory(prefix="tts_mix_") as tmp:
            tmp_dir = Path(tmp)
            parts: list[Path] = []
            for i, (lang, seg_voice, seg_text) in enumerate(segments):
                part = tmp_dir / f"part_{i:02d}.mp3"
                await _synthesize_one(
                    format_numbers_for_speech(prepare_speech_text(seg_text), lang),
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
