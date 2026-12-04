"""Saved desktop projects, each with a prepared document and an OCR database."""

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


def _project_root() -> Path:
    return paths.data_dir() / "projects"


@dataclass(frozen=True)
class Project:
    directory: Path
    name: str
    kind: str
    files: tuple[Path, ...] = ()
    page_count: int = 0
    current_page: int = 0
    last_saved: float = 0

    @classmethod
    def create(cls, name: str, kind: str) -> Project:
        return cls(_project_root() / uuid4().hex, name, kind)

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
        return cls(
            directory,
            entry["name"],
            entry["kind"],
            files,
            entry["page_count"],
            entry["current_page"],
            manifest.stat().st_mtime,
        )

    @property
    def database(self) -> Path:
        return self.directory / "ocr.sqlite3"

    def save(
        self, sources: list[tuple[Path, str]] | None, page_count: int, current_page: int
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
        return replace(self, files=files, page_count=page_count, current_page=current_page)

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
