"""Local, transactional storage for completed OCR pages and proofreading edits."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from lexo.domain.events import Event, PageCompleted, PageFailed
from lexo.domain.models import PageText, TextKind

if TYPE_CHECKING:
    from collections.abc import Iterator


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
        with self._connect() as db:
            if text is None:
                db.execute("DELETE FROM ocr_edits WHERE run = ? AND page = ?", (self.key, index))
            else:
                db.execute(
                    "INSERT INTO ocr_edits VALUES (?, ?, ?) "
                    "ON CONFLICT (run, page) DO UPDATE SET text = excluded.text",
                    (self.key, index, text),
                )
