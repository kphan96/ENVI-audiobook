"""Persist last-play position so users can resume after stop/restart."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .page_align import chunk_pages_aligned, retag_chunk_pages


class ProgressStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._aligned_books: set[str] = set()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS books (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        source_name TEXT NOT NULL,
                        language TEXT NOT NULL DEFAULT 'en',
                        voice TEXT NOT NULL,
                        speed REAL NOT NULL DEFAULT 1.0,
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        page_count INTEGER NOT NULL DEFAULT 1,
                        status TEXT NOT NULL DEFAULT 'ready',
                        error TEXT,
                        created_at TEXT NOT NULL DEFAULT (datetime('now')),
                        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                    );

                    CREATE TABLE IF NOT EXISTS progress (
                        book_id TEXT PRIMARY KEY,
                        chunk_index INTEGER NOT NULL DEFAULT 0,
                        offset_seconds REAL NOT NULL DEFAULT 0,
                        voice TEXT,
                        speed REAL,
                        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                        FOREIGN KEY(book_id) REFERENCES books(id)
                    );

                    CREATE TABLE IF NOT EXISTS chunks (
                        book_id TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        page INTEGER,
                        PRIMARY KEY (book_id, chunk_index),
                        FOREIGN KEY(book_id) REFERENCES books(id)
                    );

                    CREATE TABLE IF NOT EXISTS pages (
                        book_id TEXT NOT NULL,
                        page INTEGER NOT NULL,
                        text TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (book_id, page),
                        FOREIGN KEY(book_id) REFERENCES books(id)
                    );
                    """
                )
                # Migrate older DBs that predate newer columns
                cols = {r[1] for r in conn.execute("PRAGMA table_info(books)").fetchall()}
                if "page_count" not in cols:
                    conn.execute(
                        "ALTER TABLE books ADD COLUMN page_count INTEGER NOT NULL DEFAULT 1"
                    )
                if "status" not in cols:
                    conn.execute(
                        "ALTER TABLE books ADD COLUMN status TEXT NOT NULL DEFAULT 'ready'"
                    )
                if "error" not in cols:
                    conn.execute("ALTER TABLE books ADD COLUMN error TEXT")
                conn.commit()
            finally:
                conn.close()

    def create_pending_book(
        self,
        book_id: str,
        title: str,
        source_name: str,
        language: str,
        voice: str,
        speed: float,
    ) -> dict[str, Any]:
        """Create a stub book row while extraction runs in the background."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO books
                    (id, title, source_name, language, voice, speed, chunk_count, page_count,
                     status, error, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, 1, 'processing', NULL, datetime('now'))
                    """,
                    (book_id, title, source_name, language, voice, speed),
                )
                conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM pages WHERE book_id = ?", (book_id,))
                existing = conn.execute(
                    "SELECT chunk_index FROM progress WHERE book_id = ?", (book_id,)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO progress (book_id, chunk_index, offset_seconds, voice, speed)
                        VALUES (?, 0, 0, ?, ?)
                        """,
                        (book_id, voice, speed),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE progress
                        SET chunk_index = 0, offset_seconds = 0, voice = ?, speed = ?,
                            updated_at = datetime('now')
                        WHERE book_id = ?
                        """,
                        (voice, speed, book_id),
                    )
                conn.commit()
            finally:
                conn.close()
        return self.get_book(book_id)  # type: ignore[return-value]

    def finalize_book(
        self,
        book_id: str,
        language: str,
        voice: str,
        speed: float,
        chunks: list[dict[str, Any]],
        page_count: int = 1,
        pages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE books
                    SET language = ?, voice = ?, speed = ?, chunk_count = ?, page_count = ?,
                        status = 'ready', error = NULL, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        language,
                        voice,
                        speed,
                        len(chunks),
                        max(1, int(page_count)),
                        book_id,
                    ),
                )
                conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM pages WHERE book_id = ?", (book_id,))
                conn.executemany(
                    """
                    INSERT INTO chunks (book_id, chunk_index, text, page)
                    VALUES (?, ?, ?, ?)
                    """,
                    [
                        (book_id, c["index"], c["text"], c.get("page"))
                        for c in chunks
                    ],
                )
                if pages:
                    conn.executemany(
                        """
                        INSERT INTO pages (book_id, page, text)
                        VALUES (?, ?, ?)
                        """,
                        [
                            (book_id, int(p["page"]), p.get("text") or "")
                            for p in pages
                        ],
                    )
                conn.execute(
                    """
                    UPDATE progress
                    SET voice = ?, speed = ?, updated_at = datetime('now')
                    WHERE book_id = ?
                    """,
                    (voice, speed, book_id),
                )
                conn.commit()
            finally:
                conn.close()
        self._aligned_books.discard(book_id)
        return self.get_book(book_id)  # type: ignore[return-value]

    def mark_book_error(self, book_id: str, message: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE books
                    SET status = 'error', error = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (message[:500], book_id),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_book(book_id)

    def set_processing_message(self, book_id: str, message: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE books
                    SET error = ?, updated_at = datetime('now')
                    WHERE id = ? AND status = 'processing'
                    """,
                    (message[:500], book_id),
                )
                conn.commit()
            finally:
                conn.close()

    def create_book(
        self,
        book_id: str,
        title: str,
        source_name: str,
        language: str,
        voice: str,
        speed: float,
        chunks: list[dict[str, Any]],
        page_count: int = 1,
        pages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.create_pending_book(
            book_id=book_id,
            title=title,
            source_name=source_name,
            language=language,
            voice=voice,
            speed=speed,
        )
        return self.finalize_book(
            book_id=book_id,
            language=language,
            voice=voice,
            speed=speed,
            chunks=chunks,
            page_count=page_count,
            pages=pages,
        )

    def list_books(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT b.*, p.chunk_index, p.offset_seconds, p.updated_at AS progress_updated_at
                    FROM books b
                    LEFT JOIN progress p ON p.book_id = b.id
                    ORDER BY COALESCE(p.updated_at, b.updated_at) DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def ensure_chunk_page_alignment(self, book_id: str) -> None:
        """Repair chunk page tags that drifted away from the displayed page text."""
        with self._lock:
            if book_id in self._aligned_books:
                return
            conn = self._connect()
            try:
                page_rows = conn.execute(
                    """
                    SELECT page, text FROM pages
                    WHERE book_id = ?
                    ORDER BY page
                    """,
                    (book_id,),
                ).fetchall()
                chunk_rows = conn.execute(
                    """
                    SELECT chunk_index, text, page FROM chunks
                    WHERE book_id = ?
                    ORDER BY chunk_index
                    """,
                    (book_id,),
                ).fetchall()
                pages = [{"page": int(row["page"]), "text": row["text"] or ""} for row in page_rows]
                chunks = [
                    {
                        "index": int(row["chunk_index"]),
                        "text": row["text"],
                        "page": row["page"],
                    }
                    for row in chunk_rows
                ]
                if not pages or not chunks or chunk_pages_aligned(pages, chunks):
                    self._aligned_books.add(book_id)
                    return
                retagged = retag_chunk_pages(pages, chunks)
                updates = [
                    (item.get("page"), book_id, item["index"])
                    for item, original in zip(retagged, chunks)
                    if item.get("page") != original.get("page")
                ]
                if updates:
                    conn.executemany(
                        """
                        UPDATE chunks SET page = ?
                        WHERE book_id = ? AND chunk_index = ?
                        """,
                        updates,
                    )
                    conn.commit()
                self._aligned_books.add(book_id)
            finally:
                conn.close()

    def get_book(self, book_id: str) -> dict[str, Any] | None:
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
                if not row:
                    return None
                book = dict(row)
                book["status"] = book.get("status") or "ready"
                book["error"] = book.get("error")
                prog = conn.execute(
                    "SELECT * FROM progress WHERE book_id = ?", (book_id,)
                ).fetchone()
                book["progress"] = dict(prog) if prog else {
                    "chunk_index": 0,
                    "offset_seconds": 0,
                    "voice": book["voice"],
                    "speed": book["speed"],
                }
                if not book.get("page_count"):
                    book["page_count"] = 1
                # Resolve current page from the active chunk
                chunk_index = book["progress"].get("chunk_index") or 0
                row_page = conn.execute(
                    """
                    SELECT page FROM chunks
                    WHERE book_id = ? AND chunk_index = ?
                    """,
                    (book_id, chunk_index),
                ).fetchone()
                book["progress"]["page"] = (
                    row_page["page"] if row_page and row_page["page"] is not None else 1
                )
                return book
            finally:
                conn.close()

    def get_page_index(self, book_id: str) -> list[dict[str, Any]]:
        """Map each page to its first/last chunk indexes and preview."""
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                book = conn.execute(
                    "SELECT page_count FROM books WHERE id = ?", (book_id,)
                ).fetchone()
                if not book:
                    return []
                page_count = int(book["page_count"] or 1)
                rows = conn.execute(
                    """
                    SELECT page, MIN(chunk_index) AS first_chunk, MAX(chunk_index) AS last_chunk,
                           COUNT(*) AS chunk_count
                    FROM chunks
                    WHERE book_id = ? AND page IS NOT NULL
                    GROUP BY page
                    ORDER BY page
                    """,
                    (book_id,),
                ).fetchall()
                by_page = {int(r["page"]): dict(r) for r in rows}
                result: list[dict[str, Any]] = []
                for page in range(1, page_count + 1):
                    info = by_page.get(page)
                    preview_row = None
                    if info:
                        preview_row = conn.execute(
                            """
                            SELECT text FROM chunks
                            WHERE book_id = ? AND chunk_index = ?
                            """,
                            (book_id, info["first_chunk"]),
                        ).fetchone()
                    page_row = conn.execute(
                        "SELECT text FROM pages WHERE book_id = ? AND page = ?",
                        (book_id, page),
                    ).fetchone()
                    display_preview = ""
                    display_text = ""
                    if page_row and page_row["text"]:
                        display_text = page_row["text"]
                        display_preview = " ".join(display_text.split())[:140]
                    elif preview_row:
                        display_preview = preview_row["text"][:140]
                    has_display = bool(display_text.strip())
                    result.append(
                        {
                            "page": page,
                            "first_chunk": info["first_chunk"] if info else None,
                            "last_chunk": info["last_chunk"] if info else None,
                            "chunk_count": info["chunk_count"] if info else 0,
                            "preview": display_preview,
                            "has_text": bool(info) or has_display,
                            "skip_audio": not bool(info) and not has_display,
                        }
                    )
                return result
            finally:
                conn.close()

    def get_page_chunks(self, book_id: str, page: int) -> list[dict[str, Any]]:
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT chunk_index, text, page FROM chunks
                    WHERE book_id = ? AND page = ?
                    ORDER BY chunk_index
                    """,
                    (book_id, page),
                ).fetchall()
                return [
                    {
                        "index": r["chunk_index"],
                        "text": r["text"],
                        "page": r["page"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def get_page_text(self, book_id: str, page: int) -> str | None:
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT text FROM pages
                    WHERE book_id = ? AND page = ?
                    """,
                    (book_id, page),
                ).fetchone()
                if not row:
                    return None
                return row["text"]
            finally:
                conn.close()

    def get_all_pages(self, book_id: str) -> list[dict[str, Any]]:
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT page, text FROM pages
                    WHERE book_id = ?
                    ORDER BY page
                    """,
                    (book_id,),
                ).fetchall()
                return [{"page": int(r["page"]), "text": r["text"] or ""} for r in rows]
            finally:
                conn.close()

    def first_chunk_for_page(self, book_id: str, page: int) -> int | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT MIN(chunk_index) AS first_chunk FROM chunks
                    WHERE book_id = ? AND page = ?
                    """,
                    (book_id, page),
                ).fetchone()
                if not row or row["first_chunk"] is None:
                    return None
                return int(row["first_chunk"])
            finally:
                conn.close()

    def get_chunks(self, book_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT chunk_index, text, page
                    FROM chunks WHERE book_id = ?
                    ORDER BY chunk_index
                    """,
                    (book_id,),
                ).fetchall()
                return [
                    {
                        "index": r["chunk_index"],
                        "text": r["text"],
                        "page": r["page"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def get_chunk(self, book_id: str, chunk_index: int) -> dict[str, Any] | None:
        self.ensure_chunk_page_alignment(book_id)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT chunk_index, text, page FROM chunks
                    WHERE book_id = ? AND chunk_index = ?
                    """,
                    (book_id, chunk_index),
                ).fetchone()
                if not row:
                    return None
                return {
                    "index": row["chunk_index"],
                    "text": row["text"],
                    "page": row["page"],
                }
            finally:
                conn.close()

    def save_progress(
        self,
        book_id: str,
        chunk_index: int,
        offset_seconds: float = 0.0,
        voice: str | None = None,
        speed: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
                if not book:
                    raise KeyError(f"Unknown book: {book_id}")
                voice = voice or book["voice"]
                speed = speed if speed is not None else book["speed"]
                conn.execute(
                    """
                    INSERT INTO progress (book_id, chunk_index, offset_seconds, voice, speed, updated_at)
                    VALUES (?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(book_id) DO UPDATE SET
                        chunk_index = excluded.chunk_index,
                        offset_seconds = excluded.offset_seconds,
                        voice = excluded.voice,
                        speed = excluded.speed,
                        updated_at = datetime('now')
                    """,
                    (book_id, chunk_index, offset_seconds, voice, speed),
                )
                conn.execute(
                    """
                    UPDATE books SET voice = ?, speed = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (voice, speed, book_id),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM progress WHERE book_id = ?", (book_id,)
                ).fetchone()
                return dict(row)
            finally:
                conn.close()

    def delete_book(self, book_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
                if not row:
                    return False
                conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM pages WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM progress WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
                conn.commit()
                self._aligned_books.discard(book_id)
                return True
            finally:
                conn.close()

    def clear_library(self) -> list[str]:
        """Remove all books; returns deleted book ids."""
        with self._lock:
            conn = self._connect()
            try:
                ids = [r["id"] for r in conn.execute("SELECT id FROM books").fetchall()]
                conn.execute("DELETE FROM chunks")
                conn.execute("DELETE FROM pages")
                conn.execute("DELETE FROM progress")
                conn.execute("DELETE FROM books")
                conn.commit()
                self._aligned_books.clear()
                return ids
            finally:
                conn.close()

    def export_snapshot(self, path: Path) -> None:
        """Optional JSON backup of progress for debugging."""
        books = self.list_books()
        path.write_text(json.dumps(books, indent=2, ensure_ascii=False), encoding="utf-8")
