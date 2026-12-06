"""Local, transactional storage for completed OCR pages and proofreading edits."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from lexo.domain.events import Event, PageCompleted, PageFailed
from lexo.domain.models import PageText, TextKind

if TYPE_CHECKING:
    from collections.abc import Iterator


def checkpoint_key(
    kind: str, doc_id: str, provider: str, language: str, dpi: int, force_ocr: bool
) -> str:
    return json.dumps([1, kind, doc_id, provider, language, dpi, force_ocr])


@dataclass(frozen=True)
class OcrCheckpoint:
    path: Path
    key: str
    doc_id: str
    page_count: int

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS ocr_pages ("
                "run TEXT, page INTEGER, kind TEXT, text TEXT, error TEXT, "
                "PRIMARY KEY (run, page))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS ocr_edits ("
                "run TEXT, page INTEGER, text TEXT, PRIMARY KEY (run, page))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS ocr_originals ("
                "run TEXT, page INTEGER, text TEXT, PRIMARY KEY (run, page))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS ocr_reviews ("
                "run TEXT, page INTEGER, text TEXT, PRIMARY KEY (run, page))"
            )
            db.execute(
                "INSERT OR IGNORE INTO ocr_originals "
                "SELECT run, page, text FROM ocr_pages WHERE run = ? AND kind = 'scanned'",
                (self.key,),
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def pages(self) -> list[PageText]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT page, kind, text, error FROM ocr_pages WHERE run = ? ORDER BY page",
                (self.key,),
            )
            return [
                PageText(index, text, TextKind(kind), error) for index, kind, text, error in rows
            ]

    def record_event(self, event: Event) -> None:
        if isinstance(event, PageCompleted):
            self.save_pages([PageText(event.page_index, event.text, TextKind.SCANNED)])
        elif isinstance(event, PageFailed):
            self.save_pages([PageText(event.page_index, "", TextKind.FAILED, event.error)])

    def save_pages(self, pages: list[PageText]) -> None:
        with self._connect() as db:
            db.executemany(
                "INSERT OR IGNORE INTO ocr_originals VALUES (?, ?, ?)",
                [
                    (self.key, page.index, page.text)
                    for page in pages
                    if page.kind == TextKind.SCANNED
                ],
            )
            db.executemany(
                "INSERT INTO ocr_pages VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (run, page) DO UPDATE SET "
                "kind = excluded.kind, text = excluded.text, error = excluded.error "
                "WHERE ocr_pages.kind = 'failed' OR excluded.kind != 'failed'",
                [(self.key, page.index, page.kind.value, page.text, page.error) for page in pages],
            )

    def edits(self) -> dict[int, str]:
        with self._connect() as db:
            rows = db.execute("SELECT page, text FROM ocr_edits WHERE run = ?", (self.key,))
            return dict(rows)

    def save_edit(self, index: int, text: str | None) -> None:
        self.save_edits({index: text})

    def save_edits(
        self, edits: dict[int, str | None], *, restored_reviews: dict[int, str] | None = None
    ) -> None:
        with self._connect() as db:
            db.executemany(
                "DELETE FROM ocr_reviews WHERE run = ? AND page = ?",
                [(self.key, index) for index in edits],
            )
            db.executemany(
                "DELETE FROM ocr_edits WHERE run = ? AND page = ?",
                [(self.key, index) for index, text in edits.items() if text is None],
            )
            db.executemany(
                "INSERT INTO ocr_edits VALUES (?, ?, ?) "
                "ON CONFLICT (run, page) DO UPDATE SET text = excluded.text",
                [(self.key, index, text) for index, text in edits.items() if text is not None],
            )
            if restored_reviews:
                self._write_reviews(db, restored_reviews)

    def originals(self) -> dict[int, str]:
        with self._connect() as db:
            return dict(
                db.execute("SELECT page, text FROM ocr_originals WHERE run = ?", (self.key,))
            )

    def save_originals(self, originals: dict[int, str]) -> None:
        with self._connect() as db:
            db.executemany(
                "INSERT OR IGNORE INTO ocr_originals VALUES (?, ?, ?)",
                [(self.key, index, text) for index, text in originals.items()],
            )

    def reviews(self) -> dict[int, str]:
        with self._connect() as db:
            return dict(db.execute("SELECT page, text FROM ocr_reviews WHERE run = ?", (self.key,)))

    def save_reviews(self, reviews: dict[int, str]) -> None:
        with self._connect() as db:
            self._write_reviews(db, reviews)

    def _write_reviews(self, db: sqlite3.Connection, reviews: dict[int, str]) -> None:
        db.executemany(
            "INSERT INTO ocr_reviews VALUES (?, ?, ?) "
            "ON CONFLICT (run, page) DO UPDATE SET text = excluded.text",
            [(self.key, index, text) for index, text in reviews.items()],
        )

    def clear_review(self, index: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM ocr_reviews WHERE run = ? AND page = ?", (self.key, index))
