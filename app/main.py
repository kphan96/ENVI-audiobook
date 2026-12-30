"""Audiobook Converter web server."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

logger = logging.getLogger("envi-audiobook")

from .page_align import tokenize
from .pdf_clean import speech_text_from_page
from .pdf_extract import extract_document, extract_pdf_batch, pages_full_text
from .progress import ProgressStore
from .text_chunk import chunk_pages, split_into_chunks
from .tts import TtsPriority, public_tts_error, synthesize_to_file
from .voices import (
    DEFAULT_VOICE,
    SPEED_PRESETS,
    VOICES,
    detect_language_hint,
    split_text_by_language,
)

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
UPLOADS = DATA / "uploads"
AUDIO = DATA / "audio"
STATIC = ROOT / "static"
DB_PATH = DATA / "library.db"

for d in (UPLOADS, AUDIO, STATIC):
    d.mkdir(parents=True, exist_ok=True)

store = ProgressStore(DB_PATH)

APP_VERSION = "1.0.20"
LOOKAHEAD_CHUNKS = 8
PROCESS_BATCH_PAGES = 10
MAX_UPLOAD_BYTES = 80 * 1024 * 1024  # 80 MB

app = FastAPI(title="EN-VI Audiobook", version=APP_VERSION)


class ProgressUpdate(BaseModel):
    chunk_index: int = Field(ge=0)
    offset_seconds: float = Field(default=0, ge=0)
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)


class GenerateRequest(BaseModel):
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)
    force: bool = False


class PrepareRequest(BaseModel):
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)
    start: int = Field(default=0, ge=0)
    limit: int = Field(default=8, ge=1, le=40)
    force: bool = False


class PrefetchRequest(BaseModel):
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)
    start: int = Field(default=0, ge=0)
    count: int = Field(default=LOOKAHEAD_CHUNKS, ge=1, le=16)


class PageSpeechRequest(BaseModel):
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)
    part: int = Field(default=0, ge=0)
    force: bool = False


class ImportChunk(BaseModel):
    index: int = Field(ge=0)
    text: str
    page: int | None = None


class ImportPage(BaseModel):
    page: int = Field(ge=1)
    text: str = ""


class ImportProgress(BaseModel):
    chunk_index: int = Field(default=0, ge=0)
    offset_seconds: float = Field(default=0, ge=0)
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.4, lt=2.5)


class ImportBookRequest(BaseModel):
    """Restore a book previously saved in the browser (IndexedDB)."""

    id: str | None = None
    title: str
    source_name: str
    language: str = "en"
    voice: str
    speed: float = 1.0
    page_count: int = Field(default=1, ge=1)
    chunks: list[ImportChunk]
    pages: list[ImportPage] = Field(default_factory=list)
    progress: ImportProgress | None = None


def _safe_title(name: str) -> str:
    base = Path(name).name
    # Strip common stacked suffixes like ".docx.pdf"
    while True:
        lower = base.lower()
        stripped = False
        for suffix in (".pdf", ".docx", ".doc", ".txt", ".md", ".text"):
            if lower.endswith(suffix):
                base = base[: -len(suffix)]
                stripped = True
                break
        if not stripped:
            break
    base = re.sub(r"[_\-]+", " ", base).strip(" .")
    return base or "Untitled"


def _normalize_speed(speed: float | str | None, default: float = 1.0) -> float:
    """Coerce UI/query speed values; reject NaN/Inf/blank."""
    if speed is None or speed == "":
        return default
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return default
    if value != value or value in (float("inf"), float("-inf")):  # NaN/Inf
        return default
    if value < 0.5 or value > 2.0:
        return default
    # Snap to common presets when close
    presets = (0.75, 0.9, 1.0, 1.1, 1.25, 1.5)
    nearest = min(presets, key=lambda p: abs(p - value))
    if abs(nearest - value) < 0.05:
        return nearest
    return round(value, 2)


def _book_audio_dir(book_id: str, voice: str, speed: float) -> Path:
    speed = _normalize_speed(speed)
    speed_key = f"{speed}".replace(".", "_")
    voice_key = re.sub(r"[^A-Za-z0-9_-]", "_", voice)
    path = AUDIO / book_id / f"{voice_key}_{speed_key}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _audio_path(book_id: str, chunk_index: int, voice: str, speed: float) -> Path:
    # v5 = grouped thousands stay one spoken number
    return (
        _book_audio_dir(book_id, voice, _normalize_speed(speed))
        / f"chunk_{chunk_index:05d}_v5.mp3"
    )


def _page_audio_path(
    book_id: str, page: int, part: int, voice: str, speed: float
) -> Path:
    """Page-level clips for pages that have text but no stored chunk indexes."""
    return (
        _book_audio_dir(book_id, voice, _normalize_speed(speed))
        / f"page_{page:05d}_part_{part:02d}_v2.mp3"
    )


def _speech_parts_for_page(page_text: str) -> list[str]:
    speech = speech_text_from_page(page_text or "").strip()
    if not speech:
        return []
    return [chunk.text for chunk in split_into_chunks(speech) if chunk.text.strip()]


def _tts_http_error(exc: Exception) -> HTTPException:
    logger.warning("TTS request failed: %s", exc)
    return HTTPException(502, public_tts_error(exc))


def _audio_file_ready(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


# One synthesis task per output file, shared by playback, download, and prefetch.
_audio_jobs: dict[str, asyncio.Task] = {}
_audio_job_priority: dict[str, TtsPriority] = {}


async def _job_priority(key: str, foreground: bool) -> TtsPriority:
    priority = _audio_job_priority.get(key)
    if priority is None:
        priority = TtsPriority(foreground)
        _audio_job_priority[key] = priority
    elif foreground:
        await priority.promote()
    return priority


def _forget_audio_job(job_key: str) -> None:
    _audio_jobs.pop(job_key, None)
    _audio_job_priority.pop(job_key, None)


_lookahead_targets: dict[str, tuple[int, int, str, float]] = {}
_lookahead_runners: dict[str, asyncio.Task] = {}


async def ensure_chunk_audio(
    book_id: str,
    chunk_index: int,
    voice: str,
    speed: float,
    *,
    foreground: bool = True,
    force: bool = False,
) -> tuple[Path, str]:
    """Return a ready MP3, joining an in-flight synthesis when one exists."""
    chunk = store.get_chunk(book_id, chunk_index)
    if not chunk:
        raise HTTPException(404, "Chunk not found")

    speed = _normalize_speed(speed)
    path = _audio_path(book_id, chunk_index, voice, speed)
    langs = {lang for lang, _seg in split_text_by_language(chunk["text"])}
    segment_lang = "mixed" if len(langs) > 1 else (next(iter(langs)) if langs else "en")

    if _audio_file_ready(path) and not force:
        return path, segment_lang

    key = str(path)
    job = _audio_jobs.get(key)
    if job is None or job.done():
        _audio_job_priority.pop(key, None)
        priority = await _job_priority(key, foreground)

        async def _run() -> tuple[Path, str]:
            if _audio_file_ready(path) and not force:
                return path, segment_lang
            try:
                _path, lang_label = await synthesize_to_file(
                    chunk["text"],
                    path,
                    voice=voice,
                    speed=speed,
                    foreground=priority,
                )
            except Exception as exc:
                raise _tts_http_error(exc) from exc
            return _path, lang_label

        job = asyncio.create_task(_run())
        _audio_jobs[key] = job

        def _clear(done: asyncio.Task, job_key: str = key) -> None:
            if _audio_jobs.get(job_key) is done:
                _forget_audio_job(job_key)

        job.add_done_callback(_clear)
    elif foreground:
        await _job_priority(key, True)

    return await asyncio.shield(job)


def schedule_lookahead(
    book_id: str,
    start: int,
    voice: str,
    speed: float,
    count: int = LOOKAHEAD_CHUNKS,
) -> None:
    """Generate upcoming chunks in the background while the current clip plays."""
    book = store.get_book(book_id)
    if not book:
        return
    total = int(book.get("chunk_count") or 0)
    if total <= 0:
        return
    start = max(0, min(int(start), total))
    end = min(total, start + max(1, int(count)))
    speed = _normalize_speed(speed)
    _lookahead_targets[book_id] = (start, end, voice, speed)
    runner = _lookahead_runners.get(book_id)
    if runner is None or runner.done():
        _lookahead_runners[book_id] = asyncio.create_task(_run_lookahead(book_id))


async def _run_lookahead(book_id: str) -> None:
    in_flight: dict[int, asyncio.Task] = {}
    try:
        while True:
            target = _lookahead_targets.get(book_id)
            if not target:
                return
            start, end, voice, speed = target

            finished = [index for index, task in in_flight.items() if task.done()]
            for index in finished:
                task = in_flight.pop(index)
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc:
                    logger.warning("Lookahead failed for %s chunk %s: %s", book_id, index, exc)
                    await asyncio.sleep(0.4)

            # Keep two upcoming clips moving, matching TTS concurrency.
            while len(in_flight) < 2:
                next_index = None
                for index in range(start, end):
                    if index in in_flight:
                        continue
                    path = _audio_path(book_id, index, voice, speed)
                    if _audio_file_ready(path):
                        continue
                    next_index = index
                    break
                if next_index is None:
                    break
                in_flight[next_index] = asyncio.create_task(
                    ensure_chunk_audio(
                        book_id,
                        next_index,
                        voice,
                        speed,
                        foreground=False,
                    )
                )

            if not in_flight:
                latest = _lookahead_targets.get(book_id)
                if latest == target:
                    return
                continue

            await asyncio.wait(
                in_flight.values(),
                timeout=0.25,
                return_when=asyncio.FIRST_COMPLETED,
            )
    finally:
        current = _lookahead_runners.get(book_id)
        if current is asyncio.current_task():
            _lookahead_runners.pop(book_id, None)
        target = _lookahead_targets.get(book_id)
        if target and book_id not in _lookahead_runners:
            start, end, voice, speed = target
            missing = any(
                not _audio_file_ready(_audio_path(book_id, index, voice, speed))
                for index in range(start, end)
            )
            if missing:
                _lookahead_runners[book_id] = asyncio.create_task(_run_lookahead(book_id))


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": APP_VERSION}


@app.get("/api/voices")
def list_voices() -> dict:
    return {
        "voices": VOICES,
        "defaults": DEFAULT_VOICE,
        "speeds": SPEED_PRESETS,
    }


def _purge_book_files(book_id: str) -> None:
    audio_dir = AUDIO / book_id
    if audio_dir.exists():
        shutil.rmtree(audio_dir, ignore_errors=True)
    for path in UPLOADS.glob(f"{book_id}.*"):
        path.unlink(missing_ok=True)
    _extract_state_path(book_id).unlink(missing_ok=True)


@app.get("/api/books")
def list_books() -> dict:
    books = store.list_books()
    return {"books": books}


@app.get("/api/books/{book_id}/export")
def export_book(book_id: str) -> dict:
    """Full book payload for browser-side IndexedDB backup."""
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if (book.get("status") or "ready") != "ready":
        raise HTTPException(409, "Book is not ready to export yet")
    chunks = store.get_chunks(book_id)
    pages = store.get_all_pages(book_id)
    return {
        "book": book,
        "chunks": chunks,
        "pages": pages,
        "progress": book.get("progress") or {},
    }


@app.post("/api/books/import")
def import_book(body: ImportBookRequest) -> dict:
    """
    Restore extracted book text/chunks from the browser without re-uploading
    or re-extracting the PDF (used after Render ephemeral disk wipes).
    """
    if not body.chunks:
        raise HTTPException(400, "Import requires at least one chunk")
    lang = body.language if body.language in {"en", "vi"} else "en"
    voice = (body.voice or "").strip() or DEFAULT_VOICE[lang]
    speed = _normalize_speed(body.speed)
    book_id = (body.id or "").strip() or f"local-{uuid.uuid4().hex[:12]}"
    # Keep IDs filesystem-safe
    book_id = re.sub(r"[^A-Za-z0-9_-]", "-", book_id)[:80]

    store.create_pending_book(
        book_id=book_id,
        title=(body.title or "Untitled").strip() or "Untitled",
        source_name=(body.source_name or "local-import").strip() or "local-import",
        language=lang,
        voice=voice,
        speed=speed,
    )
    chunks = [
        {
            "index": int(c.index),
            "text": c.text,
            "page": c.page,
        }
        for c in body.chunks
    ]
    chunks.sort(key=lambda c: c["index"])
    # Reindex densely if needed
    for i, c in enumerate(chunks):
        c["index"] = i
    pages = [{"page": int(p.page), "text": p.text or ""} for p in body.pages]
    page_count = max(
        int(body.page_count or 1),
        max((p["page"] for p in pages), default=1),
        max((c["page"] or 1 for c in chunks), default=1),
    )
    book = store.finalize_book(
        book_id=book_id,
        language=lang,
        voice=voice,
        speed=speed,
        chunks=chunks,
        page_count=page_count,
        pages=pages,
    )
    if body.progress is not None:
        chunk_index = min(
            max(0, int(body.progress.chunk_index)),
            max(0, len(chunks) - 1),
        )
        store.save_progress(
            book_id,
            chunk_index=chunk_index,
            offset_seconds=float(body.progress.offset_seconds or 0),
            voice=body.progress.voice or voice,
            speed=_normalize_speed(body.progress.speed, default=speed),
        )
        book = store.get_book(book_id)
    return {
        "book": book,
        "status": "ready",
        "message": "Book restored from browser storage",
    }


@app.delete("/api/books")
def clear_library() -> dict:
    ids = store.clear_library()
    for book_id in ids:
        _purge_book_files(book_id)
    # Also sweep orphaned audio folders
    if AUDIO.exists():
        for child in AUDIO.iterdir():
            if child.is_dir() and child.name != "_smoke":
                shutil.rmtree(child, ignore_errors=True)
    return {"ok": True, "deleted": len(ids)}


@app.get("/api/books/{book_id}")
def get_book(book_id: str) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    return book


@app.delete("/api/books/{book_id}")
def delete_book(book_id: str) -> dict:
    if not store.delete_book(book_id):
        raise HTTPException(404, "Book not found")
    _purge_book_files(book_id)
    return {"ok": True, "book_id": book_id}


@app.get("/api/books/{book_id}/chunks")
def get_chunks(book_id: str) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    chunks = store.get_chunks(book_id)
    # Omit full text dump for huge books in listing — return previews + counts
    slim = [
        {
            "index": c["index"],
            "page": c["page"],
            "preview": c["text"][:140],
            "chars": len(c["text"]),
        }
        for c in chunks
    ]
    return {"book_id": book_id, "chunks": slim, "count": len(slim)}


@app.get("/api/books/{book_id}/chunks/{chunk_index}")
def get_chunk(book_id: str, chunk_index: int) -> dict:
    chunk = store.get_chunk(book_id, chunk_index)
    if not chunk:
        raise HTTPException(404, "Chunk not found")
    return chunk


def _upload_path_for_book(book_id: str) -> Path | None:
    matches = sorted(UPLOADS.glob(f"{book_id}.*"))
    for path in matches:
        if path.suffix.lower() == ".json":
            continue
        return path
    return None


def _extract_state_path(book_id: str) -> Path:
    return UPLOADS / f"{book_id}.extract.json"


def _load_extract_state(book_id: str) -> dict:
    path = _extract_state_path(book_id)
    if not path.exists():
        return {
            "next_page": 1,
            "pages": [],
            "total_pages": None,
            "bilingual_mode": None,
            "language_pref": "auto",
            "voice": "",
            "speed": 1.0,
        }
    return json.loads(path.read_text(encoding="utf-8"))


def _save_extract_state(book_id: str, state: dict) -> None:
    path = _extract_state_path(book_id)
    path.write_text(json.dumps(state), encoding="utf-8")


def _finalize_from_pages(
    book_id: str,
    pages: list[dict],
    language_pref: str,
    voice: str,
    speed: float,
) -> dict:
    text = pages_full_text(pages)
    if not text.strip():
        raise ValueError("No extractable text found in this file")

    lang = language_pref if language_pref in {"en", "vi"} else detect_language_hint(text)
    chosen_voice = (voice or "").strip()
    prefix = "vi-" if lang == "vi" else "en-"
    if not chosen_voice.lower().startswith(prefix):
        chosen_voice = DEFAULT_VOICE[lang]
    chunks, page_count = chunk_pages(pages, language=lang)
    if not chunks:
        raise ValueError("Could not split text into readable chunks")

    return store.finalize_book(
        book_id=book_id,
        language=lang,
        voice=chosen_voice,
        speed=_normalize_speed(speed),
        chunks=[{"index": c.index, "text": c.text, "page": c.page} for c in chunks],
        page_count=page_count,
        pages=[{"page": p["page"], "text": p.get("text") or ""} for p in pages],
    )


@app.post("/api/books/upload")
async def upload_book(
    file: UploadFile = File(...),
    language: str = Form("auto"),
    voice: str = Form(""),
    speed: float = Form(1.0),
) -> dict:
    if not file.filename:
        raise HTTPException(400, "Missing filename")

    suffix = Path(file.filename).suffix.lower()
    if suffix not in {".pdf", ".txt", ".md", ".text", ".docx", ".doc"}:
        raise HTTPException(400, "Only PDF, Word (.docx), or TXT files are supported")
    if suffix == ".doc":
        raise HTTPException(
            400,
            "Legacy .doc is not supported. Open the file in Word and save as .docx, then upload.",
        )

    hasher = hashlib.sha256()
    tmp_name = f"tmp-{uuid.uuid4().hex}{suffix}"
    tmp_path = UPLOADS / tmp_name
    total = 0
    try:
        with tmp_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        400,
                        f"File too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB).",
                    )
                hasher.update(chunk)
                out.write(chunk)
    except HTTPException:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, f"Failed to save upload: {exc}") from exc

    if total <= 0:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, "Empty file")

    digest = hasher.hexdigest()[:16]
    book_id = f"{digest}-{uuid.uuid4().hex[:6]}"
    dest = UPLOADS / f"{book_id}{suffix}"
    tmp_path.replace(dest)

    chosen_voice = (voice or "").strip() or DEFAULT_VOICE["en"]
    norm_speed = _normalize_speed(speed)
    book = store.create_pending_book(
        book_id=book_id,
        title=_safe_title(file.filename),
        source_name=file.filename,
        language=language if language in {"en", "vi"} else "en",
        voice=chosen_voice,
        speed=norm_speed,
    )
    _save_extract_state(
        book_id,
        {
            "next_page": 1,
            "pages": [],
            "total_pages": None,
            "bilingual_mode": None,
            "language_pref": language,
            "voice": voice,
            "speed": norm_speed,
        },
    )
    store.set_processing_message(book_id, "Queued for extraction")
    return {
        "book": store.get_book(book_id),
        "status": "processing",
        "message": "Upload received. Extracting text in small batches…",
    }


@app.post("/api/books/{book_id}/process")
def process_book(book_id: str, limit: int = PROCESS_BATCH_PAGES) -> dict:
    """
    Advance text extraction for a pending upload.
    Call repeatedly until status is ready/error. Batched for Render timeouts.
    """
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if book.get("status") == "ready" and int(book.get("chunk_count") or 0) > 0:
        return {
            "book": book,
            "status": "ready",
            "done": True,
            "done_pages": int(book.get("page_count") or 0),
            "total_pages": int(book.get("page_count") or 0),
        }
    if book.get("status") == "error":
        return {
            "book": book,
            "status": "error",
            "done": True,
            "message": book.get("error") or "Processing failed",
        }

    dest = _upload_path_for_book(book_id)
    if not dest or not dest.exists():
        store.mark_book_error(book_id, "Uploaded file is missing on server")
        raise HTTPException(400, "Uploaded file is missing on server")

    state = _load_extract_state(book_id)
    batch_limit = max(1, min(int(limit or PROCESS_BATCH_PAGES), 40))

    try:
        suffix = dest.suffix.lower()
        if suffix == ".pdf":
            batch = extract_pdf_batch(
                dest,
                start_page=int(state.get("next_page") or 1),
                limit=batch_limit,
                bilingual_mode=state.get("bilingual_mode"),
            )
            state["pages"].extend(batch["pages"])
            state["total_pages"] = batch["total_pages"]
            state["bilingual_mode"] = batch["bilingual_mode"]
            state["next_page"] = batch["next_page"] or (batch["total_pages"] + 1)
            done_pages = len(state["pages"])
            total_pages = int(batch["total_pages"] or done_pages)
            store.set_processing_message(
                book_id, f"Extracted {done_pages}/{total_pages} pages"
            )
            if not batch["done"]:
                _save_extract_state(book_id, state)
                return {
                    "book": store.get_book(book_id),
                    "status": "processing",
                    "done": False,
                    "done_pages": done_pages,
                    "total_pages": total_pages,
                    "message": f"Extracted {done_pages}/{total_pages} pages",
                }
            pages = state["pages"]
        else:
            # TXT/DOCX are usually small enough for one shot.
            store.set_processing_message(book_id, "Extracting document…")
            pages, _meta = extract_document(dest)
            done_pages = len(pages)
            total_pages = done_pages

        ready = _finalize_from_pages(
            book_id,
            pages,
            language_pref=str(state.get("language_pref") or "auto"),
            voice=str(state.get("voice") or ""),
            speed=float(state.get("speed") or 1.0),
        )
        _extract_state_path(book_id).unlink(missing_ok=True)
        return {
            "book": ready,
            "status": "ready",
            "done": True,
            "done_pages": done_pages,
            "total_pages": total_pages,
            "message": "Extraction complete",
        }
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed processing book %s", book_id)
        store.mark_book_error(book_id, str(exc) or exc.__class__.__name__)
        _extract_state_path(book_id).unlink(missing_ok=True)
        return {
            "book": store.get_book(book_id),
            "status": "error",
            "done": True,
            "message": str(exc) or exc.__class__.__name__,
        }


@app.get("/api/books/{book_id}/pages")
def list_pages(book_id: str) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    pages = store.get_page_index(book_id)
    # Legacy books without page tags: synthesize one soft page per chunk
    if not pages or all(not p.get("has_text") for p in pages):
        chunks = store.get_chunks(book_id)
        if chunks and all(c.get("page") is None for c in chunks):
            pages = [
                {
                    "page": i + 1,
                    "first_chunk": c["index"],
                    "last_chunk": c["index"],
                    "chunk_count": 1,
                    "preview": c["text"][:140],
                    "has_text": True,
                }
                for i, c in enumerate(chunks)
            ]
            return {
                "book_id": book_id,
                "page_count": len(pages),
                "pages": pages,
                "legacy": True,
            }
    return {
        "book_id": book_id,
        "page_count": book.get("page_count") or len(pages) or 1,
        "pages": pages,
        "legacy": False,
    }


@app.get("/api/books/{book_id}/pages/{page}")
def get_page(book_id: str, page: int) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if page < 1:
        raise HTTPException(400, "page must be >= 1")

    page_text = store.get_page_text(book_id, page)
    chunks = store.get_page_chunks(book_id, page)
    if not chunks:
        # Legacy fallback: treat page number as 1-based chunk index
        legacy = store.get_chunk(book_id, page - 1)
        if legacy and legacy.get("page") is None:
            chunks = [legacy]
            page_text = legacy["text"]
        elif page_text is None or not str(page_text).strip():
            return {
                "book_id": book_id,
                "page": page,
                "text": "",
                "chunks": [],
                "first_chunk": None,
                "empty": True,
            }
        else:
            # Page text is visible, but no chunk is tagged to this page.
            # Recover the spoken chunks from the words on the page.
            chunks = _chunks_matching_page_text(book_id, str(page_text))

    if page_text is None:
        page_text = "\n\n".join(c["text"] for c in chunks)

    speech_parts = [] if chunks else _speech_parts_for_page(str(page_text or ""))
    return {
        "book_id": book_id,
        "page": page,
        "text": page_text,
        "chunks": [
            {"index": c["index"], "text": c["text"], "preview": c["text"][:120]}
            for c in chunks
        ],
        "first_chunk": chunks[0]["index"] if chunks else None,
        "empty": not bool(str(page_text).strip()),
        "page_speech": bool(speech_parts),
        "speech_parts": [
            {"part": index, "text": text, "preview": text[:120]}
            for index, text in enumerate(speech_parts)
        ],
    }


def _chunks_matching_page_text(book_id: str, page_text: str) -> list[dict]:
    """Find spoken chunks whose opening words appear on this display page."""
    page_tokens = tokenize(page_text or "")
    if len(page_tokens) < 4:
        return []
    matched: list[dict] = []
    for chunk in store.get_chunks(book_id):
        tokens = tokenize(chunk.get("text") or "")
        needle = tokens[:6] if len(tokens) >= 6 else tokens
        if len(needle) < 4:
            continue
        if _token_sequence_in(page_tokens, needle):
            matched.append(chunk)
    return matched


def _token_sequence_in(haystack: list[str], needle: list[str]) -> bool:
    size = len(needle)
    if size == 0 or size > len(haystack):
        return False
    for index in range(0, len(haystack) - size + 1):
        if haystack[index : index + size] == needle:
            return True
    return False


def _preferred_voice(book: dict, requested: str | None) -> str:
    return (requested or book["progress"].get("voice") or book["voice"] or "").strip()


@app.post("/api/books/{book_id}/prepare")
async def prepare_book_audio(book_id: str, body: PrepareRequest) -> dict:
    """Generate MP3s for a batch of chunks so playback does not wait on TTS."""
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")

    preferred = _preferred_voice(book, body.voice) or DEFAULT_VOICE["en"]
    raw_speed = body.speed if body.speed is not None else book["progress"].get("speed") or book["speed"]
    speed = _normalize_speed(raw_speed)
    total = int(book.get("chunk_count") or 0)
    start = min(body.start, total)
    end = min(start + body.limit, total)

    prepared = 0
    cached = 0
    failed: list[dict] = []

    for index in range(start, end):
        chunk = store.get_chunk(book_id, index)
        if not chunk:
            failed.append({"index": index, "error": "missing chunk"})
            continue
        path = _audio_path(book_id, index, preferred, speed)
        if _audio_file_ready(path) and not body.force:
            cached += 1
            prepared += 1
            continue
        try:
            await ensure_chunk_audio(
                book_id,
                index,
                preferred,
                speed,
                foreground=False,
                force=body.force,
            )
            prepared += 1
        except Exception as exc:  # noqa: BLE001
            failed.append({"index": index, "error": str(exc)})

    next_index = end
    return {
        "book_id": book_id,
        "voice": preferred,
        "speed": speed,
        "start": start,
        "end": end,
        "next_index": next_index,
        "total": total,
        "prepared": prepared,
        "cached": cached,
        "failed": failed,
        "done": next_index >= total,
    }


@app.post("/api/books/{book_id}/chunks/{chunk_index}/audio")
async def generate_chunk_audio(book_id: str, chunk_index: int, body: GenerateRequest) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    chunk = store.get_chunk(book_id, chunk_index)
    if not chunk:
        raise HTTPException(404, "Chunk not found")

    preferred = _preferred_voice(book, body.voice) or DEFAULT_VOICE["en"]
    raw_speed = body.speed if body.speed is not None else book["progress"].get("speed") or book["speed"]
    speed = _normalize_speed(raw_speed)
    # Cache by preferred voice; file may contain mixed EN/VI audio runs
    path = _audio_path(book_id, chunk_index, preferred, speed)

    cached = _audio_file_ready(path) and not body.force
    try:
        _path, segment_lang = await ensure_chunk_audio(
            book_id,
            chunk_index,
            preferred,
            speed,
            foreground=True,
            force=body.force,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _tts_http_error(exc) from exc

    schedule_lookahead(book_id, chunk_index + 1, preferred, speed)
    return {
        "book_id": book_id,
        "chunk_index": chunk_index,
        "url": f"/api/books/{book_id}/chunks/{chunk_index}/audio?voice={preferred}&speed={speed}",
        "cached": cached,
        "voice": preferred,
        "speed": speed,
        "lang": segment_lang,
    }


@app.post("/api/books/{book_id}/prefetch")
async def prefetch_book_audio(book_id: str, body: PrefetchRequest) -> dict:
    """Start generating upcoming clips and return immediately."""
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")

    preferred = _preferred_voice(book, body.voice) or DEFAULT_VOICE["en"]
    raw_speed = body.speed if body.speed is not None else book["progress"].get("speed") or book["speed"]
    speed = _normalize_speed(raw_speed)
    total = int(book.get("chunk_count") or 0)
    start = min(body.start, total)
    end = min(start + body.count, total)
    ready = []
    for index in range(start, end):
        if _audio_file_ready(_audio_path(book_id, index, preferred, speed)):
            ready.append(index)
    schedule_lookahead(book_id, start, preferred, speed, count=body.count)
    return {
        "book_id": book_id,
        "voice": preferred,
        "speed": speed,
        "start": start,
        "end": end,
        "ready": ready,
        "scheduled": True,
    }


@app.get("/api/books/{book_id}/chunks/{chunk_index}/audio")
async def get_chunk_audio(
    book_id: str,
    chunk_index: int,
    voice: str | None = None,
    speed: float | None = None,
) -> FileResponse:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")

    chunk = store.get_chunk(book_id, chunk_index)
    if not chunk:
        raise HTTPException(404, "Chunk not found")

    preferred = _preferred_voice(book, voice) or DEFAULT_VOICE["en"]
    raw_speed = speed if speed is not None else book["progress"].get("speed") or book["speed"]
    speed = _normalize_speed(raw_speed)
    path = _audio_path(book_id, chunk_index, preferred, speed)

    if not _audio_file_ready(path):
        try:
            await ensure_chunk_audio(
                book_id,
                chunk_index,
                preferred,
                speed,
                foreground=True,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _tts_http_error(exc) from exc

    schedule_lookahead(book_id, chunk_index + 1, preferred, speed)
    return FileResponse(
        path,
        media_type="audio/mpeg",
        filename=f"{book_id}_{chunk_index}.mp3",
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _page_speech_parts_or_404(book_id: str, page: int) -> list[str]:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if page < 1:
        raise HTTPException(400, "page must be >= 1")
    if store.get_page_chunks(book_id, page):
        raise HTTPException(409, "This page already has linked audio chunks")
    page_text = store.get_page_text(book_id, page) or ""
    parts = _speech_parts_for_page(page_text)
    if not parts:
        raise HTTPException(404, "Page has no speech text")
    return parts


async def ensure_page_audio(
    book_id: str,
    page: int,
    part: int,
    voice: str,
    speed: float,
    *,
    foreground: bool = True,
    force: bool = False,
) -> Path:
    parts = _page_speech_parts_or_404(book_id, page)
    if part < 0 or part >= len(parts):
        raise HTTPException(404, "Speech part not found")
    speed = _normalize_speed(speed)
    path = _page_audio_path(book_id, page, part, voice, speed)
    if _audio_file_ready(path) and not force:
        return path

    key = str(path)
    job = _audio_jobs.get(key)
    if job is None or job.done():
        _audio_job_priority.pop(key, None)
        priority = await _job_priority(key, foreground)

        async def _run() -> Path:
            if _audio_file_ready(path) and not force:
                return path
            try:
                await synthesize_to_file(
                    parts[part],
                    path,
                    voice=voice,
                    speed=speed,
                    foreground=priority,
                )
            except Exception as exc:
                raise _tts_http_error(exc) from exc
            return path

        job = asyncio.create_task(_run())
        _audio_jobs[key] = job

        def _clear(done: asyncio.Task, job_key: str = key) -> None:
            if _audio_jobs.get(job_key) is done:
                _forget_audio_job(job_key)

        job.add_done_callback(_clear)
    elif foreground:
        await _job_priority(key, True)

    return await asyncio.shield(job)


def schedule_page_speech_lookahead(
    book_id: str,
    page: int,
    start_part: int,
    voice: str,
    speed: float,
) -> None:
    parts = _speech_parts_for_page(store.get_page_text(book_id, page) or "")
    for part in range(start_part, len(parts)):
        path = _page_audio_path(book_id, page, part, voice, speed)
        if _audio_file_ready(path):
            continue
        task = asyncio.create_task(
            ensure_page_audio(
                book_id,
                page,
                part,
                voice,
                speed,
                foreground=False,
            )
        )

        def _log_page_speech_failure(done: asyncio.Task, speech_part: int = part) -> None:
            if done.cancelled():
                return
            exc = done.exception()
            if exc:
                logger.warning(
                    "Page speech lookahead failed for %s page %s part %s: %s",
                    book_id,
                    page,
                    speech_part,
                    exc,
                )

        task.add_done_callback(_log_page_speech_failure)


@app.post("/api/books/{book_id}/pages/{page}/audio")
async def generate_page_audio(book_id: str, page: int, body: PageSpeechRequest) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    parts = _page_speech_parts_or_404(book_id, page)
    preferred = _preferred_voice(book, body.voice) or DEFAULT_VOICE["en"]
    raw_speed = body.speed if body.speed is not None else book["progress"].get("speed") or book["speed"]
    speed = _normalize_speed(raw_speed)
    if body.part >= len(parts):
        raise HTTPException(404, "Speech part not found")
    path = _page_audio_path(book_id, page, body.part, preferred, speed)
    cached = _audio_file_ready(path) and not body.force
    try:
        await ensure_page_audio(
            book_id,
            page,
            body.part,
            preferred,
            speed,
            foreground=True,
            force=body.force,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _tts_http_error(exc) from exc
    schedule_page_speech_lookahead(book_id, page, body.part + 1, preferred, speed)
    return {
        "book_id": book_id,
        "page": page,
        "part": body.part,
        "parts": len(parts),
        "url": (
            f"/api/books/{book_id}/pages/{page}/audio"
            f"?part={body.part}&voice={preferred}&speed={speed}"
        ),
        "cached": cached,
        "voice": preferred,
        "speed": speed,
    }


@app.get("/api/books/{book_id}/pages/{page}/audio")
async def get_page_audio(
    book_id: str,
    page: int,
    part: int = 0,
    voice: str | None = None,
    speed: float | None = None,
) -> FileResponse:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    preferred = _preferred_voice(book, voice) or DEFAULT_VOICE["en"]
    raw_speed = speed if speed is not None else book["progress"].get("speed") or book["speed"]
    speed_value = _normalize_speed(raw_speed)
    path = _page_audio_path(book_id, page, part, preferred, speed_value)
    if not _audio_file_ready(path):
        try:
            path = await ensure_page_audio(
                book_id,
                page,
                part,
                preferred,
                speed_value,
                foreground=True,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _tts_http_error(exc) from exc
    schedule_page_speech_lookahead(book_id, page, part + 1, preferred, speed_value)
    return FileResponse(
        path,
        media_type="audio/mpeg",
        filename=f"{book_id}_page_{page}_{part}.mp3",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/books/{book_id}/progress")
def get_progress(book_id: str) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    return {"book_id": book_id, "progress": book["progress"], "chunk_count": book["chunk_count"]}


def _update_progress(book_id: str, body: ProgressUpdate) -> dict:
    book = store.get_book(book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if body.chunk_index >= book["chunk_count"]:
        raise HTTPException(400, "chunk_index out of range")
    progress = store.save_progress(
        book_id,
        chunk_index=body.chunk_index,
        offset_seconds=body.offset_seconds,
        voice=body.voice,
        speed=_normalize_speed(body.speed) if body.speed is not None else None,
    )
    return {"book_id": book_id, "progress": progress}


@app.put("/api/books/{book_id}/progress")
def put_progress(book_id: str, body: ProgressUpdate) -> dict:
    return _update_progress(book_id, body)


@app.post("/api/books/{book_id}/progress")
def post_progress(book_id: str, body: ProgressUpdate) -> dict:
    """POST alias so browsers can use sendBeacon on unload."""
    return _update_progress(book_id, body)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(
        STATIC / "index.html",
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
        },
    )


@app.get("/static/app.js")
def static_app_js() -> FileResponse:
    return FileResponse(
        STATIC / "app.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
    )


@app.get("/static/highlight.js")
def static_highlight_js() -> FileResponse:
    return FileResponse(
        STATIC / "highlight.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
    )


@app.get("/static/localStore.js")
def static_local_store_js() -> FileResponse:
    return FileResponse(
        STATIC / "localStore.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
    )


@app.get("/static/styles.css")
def static_styles_css() -> FileResponse:
    return FileResponse(
        STATIC / "styles.css",
        media_type="text/css",
        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
    )


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
