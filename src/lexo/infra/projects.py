"""Desktop projects, each with a prepared document and an OCR database.

A project is created unsaved as soon as a document's OCR or proofreading needs
storing, so resumable work always lives next to its document copy. Saving only
marks it as kept.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from lexo.infra import paths
from lexo.infra.hashing import ocr_document_id
from lexo.infra.ocr_checkpoint import checkpoint_key
from lexo.infra.settings import Settings


def _project_root() -> Path:
    return paths.data_dir() / "projects"


@dataclass(frozen=True)
class ProjectProgress:
    ocr_done: int
    reviewed: int


@dataclass(frozen=True)
class Project:
    directory: Path
    name: str
    kind: str
    files: tuple[Path, ...] = ()
    page_count: int = 0
    current_page: int = 0
    last_saved: float = 0
    ocr_key: str | None = None
    saved: bool = True

    @classmethod
    def create(cls, name: str, kind: str, *, saved: bool = True) -> Project:
        return cls(_project_root() / uuid4().hex, name, kind, saved=saved)

    @classmethod
    def open(cls, directory: Path) -> Project:
        manifest = directory / "project.json"
        entry = json.loads(manifest.read_text(encoding="utf-8"))
        files = tuple(directory / name for name in entry["files"])
        if not files or any(
            path.parent.parent.parent != directory
            or path.resolve().parent.parent.parent != directory.resolve()
            for path in files
        ):
            raise ValueError("Invalid project document paths")
        database = directory / "ocr.sqlite3"
        updated = max(
            manifest.stat().st_mtime, database.stat().st_mtime if database.is_file() else 0
        )
        return cls(
            directory,
            entry["name"],
            entry["kind"],
            files,
            entry["page_count"],
            entry["current_page"],
            updated,
            entry.get("ocr_key"),
            entry.get("saved", True),
        )

    @property
    def database(self) -> Path:
        return self.directory / "ocr.sqlite3"

    def progress(self, settings: Settings) -> ProjectProgress | None:
        if not self.database.is_file():
            return ProjectProgress(0, 0)
        try:
            uri = f"{self.database.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
                done: dict[str, int] = (
                    dict(
                        db.execute(
                            "SELECT run, count(*) FROM ocr_pages WHERE kind != 'failed' "
                            "AND page >= 0 AND page < ? GROUP BY run",
                            (self.page_count,),
                        )
                    )
                    if "ocr_pages" in tables
                    else {}
                )
                reviewed: dict[str, int] = (
                    dict(
                        db.execute(
                            "SELECT review.run, count(*) FROM ocr_reviews AS review "
                            "LEFT JOIN ocr_edits AS edit ON edit.run = review.run "
                            "AND edit.page = review.page "
                            "LEFT JOIN ocr_pages AS page ON page.run = review.run "
                            "AND page.page = review.page AND page.kind != 'failed' "
                            "WHERE review.page >= 0 AND review.page < ? "
                            "AND review.text = coalesce(edit.text, page.text, review.text) "
                            "GROUP BY review.run",
                            (self.page_count,),
                        )
                    )
                    if {"ocr_reviews", "ocr_edits", "ocr_pages"} <= tables
                    else {}
                )
            if not (done or reviewed):
                return ProjectProgress(0, 0)
            sources = self.files[0] if len(self.files) == 1 else self.files
            # A saved key identifies the revision even when the active OCR settings change.
            doc_id = json.loads(self.ocr_key)[2] if self.ocr_key else ocr_document_id(sources)
            kind = (
                self.kind
                if self.kind == "pdf"
                else ("image" if len(self.files) == 1 else "image set")
            )
            key = checkpoint_key(
                kind, doc_id, "google", settings.ocr_language, settings.render_dpi, True
            )
            return ProjectProgress(done.get(key, 0), reviewed.get(key, 0))
        except (OSError, sqlite3.Error, ValueError, TypeError, IndexError, KeyError):
            return None

    def save(
        self,
        sources: list[tuple[Path, str]] | None,
        page_count: int,
        current_page: int,
        *,
        ocr_key: str,
        saved: bool,
    ) -> Project:
        """Publish a new snapshot only after all prepared pages have been copied."""
        files = self.files
        with tempfile.NamedTemporaryFile(
            dir=self.directory, mode="w", encoding="utf-8", delete=False
        ) as stream:
            manifest = Path(stream.name)
        snapshot = None
        try:
            if sources is not None:
                snapshot = Path(tempfile.mkdtemp(prefix="pages-", dir=self.directory))
                files = tuple(
                    snapshot / f"{index:06d}" / name for index, (_, name) in enumerate(sources)
                )
                for (source, _), target in zip(sources, files, strict=True):
                    target.parent.mkdir()
                    shutil.copyfile(source, target)
            data = {
                "name": self.name,
                "kind": self.kind,
                "files": [path.relative_to(self.directory).as_posix() for path in files],
                "page_count": page_count,
                "current_page": current_page,
                "ocr_key": ocr_key,
                "saved": saved,
            }
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            published = self.directory / "project.json"
            with closing(sqlite3.connect(self.database)) as lock, lock:
                lock.execute("BEGIN IMMEDIATE")
                if published.exists() and self.open(self.directory).files != self.files:
                    raise OSError(
                        "This project has a newer saved revision. Reopen it before saving."
                    )
                manifest.replace(published)
        except Exception:
            if snapshot is not None:
                self._remove_snapshot(snapshot)
            raise
        finally:
            manifest.unlink(missing_ok=True)
        if snapshot is not None and self.files:
            self._remove_snapshot(self.files[0].parent.parent)
        return replace(
            self,
            files=files,
            page_count=page_count,
            current_page=current_page,
            ocr_key=ocr_key,
            saved=saved,
        )

    def _remove_snapshot(self, path: Path) -> None:
        if path.resolve().parent == self.directory.resolve() and path.name.startswith("pages-"):
            shutil.rmtree(path, ignore_errors=True)


def list_projects() -> list[Project]:
    projects = []
    for manifest in _project_root().glob("*/project.json"):
        try:
            projects.append(Project.open(manifest.parent))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return sorted(projects, key=lambda project: project.last_saved, reverse=True)
