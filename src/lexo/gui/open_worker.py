"""Background thread for opening a document.

Copying the file, scanning its text layer, and fingerprinting it for its OCR
checkpoint take seconds on a large PDF; on the UI thread that froze whichever
screen the user opened it from. PyMuPDF is not thread-safe, so the window renders
no page while this worker runs.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from lexo.domain.models import PageText
from lexo.gui.document import WorkingDocument
from lexo.gui.qt import QThread, Signal
from lexo.infra.ocr_checkpoint import OcrCheckpoint
from lexo.infra.projects import Project, list_projects
from lexo.services import LexoService


@dataclass(frozen=True)
class OpenResult:
    document: WorkingDocument
    scan: list[PageText]
    project: Project | None
    checkpoint: OcrCheckpoint | None
    checkpoint_error: Exception | None


class OpenWorker(QThread):
    finished_ok = Signal(object)  # OpenResult
    failed = Signal(object)  # Exception

    def __init__(
        self,
        service: LexoService,
        workdir: Path,
        paths: list[Path],
        kind: str,
        project: Project | None,
    ) -> None:
        super().__init__()
        self.service = service
        self.workdir = workdir
        self.paths = paths
        self.kind = kind
        self.project = project

    def run(self) -> None:
        document = None
        try:
            document = WorkingDocument.open(
                self.service.toolkit, self.workdir, self.paths, self.kind
            )
            scan = document.scan_pages()
        except Exception as exc:  # pragma: no cover - surfaced through the UI
            if document is not None:
                document.cleanup()
            self.failed.emit(exc)
            return
        ocr_input = document.work_images if document.is_image_set else document.ocr_path(0)
        project = self.project or self._matching_project(ocr_input)
        checkpoint = error = None
        if project is not None:
            try:
                checkpoint = self.service.ocr_checkpoint(
                    ocr_input, project.database, provider="google", force_ocr=True
                )
            except (OSError, sqlite3.Error) as exc:
                error = exc
        self.finished_ok.emit(OpenResult(document, scan, project, checkpoint, error))

    def _matching_project(self, ocr_input: Path | list[Path]) -> Project | None:
        try:
            key = self.service.ocr_checkpoint_key(ocr_input, provider="google", force_ocr=True)
        except OSError:
            return None
        return next((project for project in list_projects() if project.ocr_key == key), None)
