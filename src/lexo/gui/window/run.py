"""Running extract/OCR in the background and reflecting progress.

A mixin of `MainWindow`. Owns the worker lifecycle and translates worker signals
into page-status and progress updates.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from lexo.domain.events import (
    Event,
    PageCompleted,
    PageFailed,
    PageStarted,
    RunCompleted,
    RunStarted,
)
from lexo.domain.models import ExtractedDoc, TextKind
from lexo.domain.ranges import PageRanges
from lexo.gui.dialogs import confirm, show_error
from lexo.gui.qt import QMessageBox
from lexo.gui.worker import ProcessWorker
from lexo.pipeline.engine import CancellationToken


class RunMixin:
    def run_process(self) -> None:
        if self.document is None or self.page_count == 0 or self.worker is not None:
            return
        if self.edit_worker is not None:
            return
        mode = self._selected_mode_value()
        if mode == "extract" and not self.document.is_pdf:
            QMessageBox.warning(
                self,
                "Can't read text from images",
                "Reading existing text only works for PDFs. Choose OCR to read text from images.",
            )
            return
        self._ensure_project()
        path = self._ocr_input()
        try:
            ranges = PageRanges.parse(self.pages_field.text()) if self.pages_field.text() else None
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Check the page numbers",
                f"{exc}\n\nUse page numbers and ranges like 1-5, 8, 10-12.",
            )
            return
        self.token = CancellationToken()
        self.worker = ProcessWorker(
            self.service,
            path,
            mode,
            ranges,
            self.token,
            force_ocr=True,
            checkpoint=self.ocr_checkpoint,
            reprocess=self.reprocess_ocr.isChecked(),
        )
        self.worker.event.connect(self._on_event)
        self.worker.done.connect(self._process_done)
        self.worker.failed.connect(self._process_failed)
        self.worker.auth_required.connect(self._process_auth_required)
        self.worker.cancelled.connect(self._process_cancelled)
        self.run_total = 0
        self.run_done = 0
        self.run_failed = 0
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.showMessage("Processing…")
        # Indeterminate until the first RunStarted (or until an extract run, which
        # emits no per-page events, finishes).
        self.run_progress.setRange(0, 0)
        self.run_progress_label.setText("Processing…")
        self.worker.start()
        self._refresh()

    def _on_event(self, event: Event) -> None:
        message: str | None = None
        if isinstance(event, RunStarted):
            self.run_total = event.pages_total
            self.run_done = 0
            self.run_failed = 0
            self.progress.setRange(0, max(1, self.run_total))
            self.progress.setValue(0)
            self.run_progress.setRange(0, max(1, self.run_total))
            self.run_progress.setValue(0)
            message = f"Processed 0/{self.run_total} page(s)"
        elif isinstance(event, PageStarted):
            self._set_page_status(event.page_index, "working")
            message = f"Processed {self.run_done + self.run_failed}/{self.run_total} page(s)"
        elif isinstance(event, PageCompleted):
            self.run_done += 1
            # Show results as they land while keeping any proofreading edits.
            self.original_ocr.setdefault(event.page_index, event.text)
            self._accept_page_text(event.page_index, event.text)
            if event.page_index == self.current:
                self._show_working_text()
            self._set_page_status(event.page_index, "done")
            message = f"Processed {self.run_done + self.run_failed}/{self.run_total} page(s)"
        elif isinstance(event, PageFailed):
            self.run_failed += 1
            self._set_page_status(event.page_index, "failed")
            message = (
                f"Processed {self.run_done + self.run_failed}/{self.run_total} page(s), "
                f"{self.run_failed} failed"
            )
        elif isinstance(event, RunCompleted):
            message = f"OCR complete: {self.run_done}/{self.run_total}"
            if self.run_failed:
                message += f", {self.run_failed} failed"
        done = self.run_done + self.run_failed
        self.progress.setValue(done)
        self.run_progress.setValue(done)
        if message is not None:
            self.status.showMessage(message)
            self.run_progress_label.setText(message)
        if isinstance(event, (PageCompleted, PageFailed)) and event.page_index == self.current:
            self._refresh_review(False)

    def _process_done(self, doc: ExtractedDoc) -> None:
        extracting = self.worker is not None and self.worker.mode == "extract"
        if extracting and self.ocr_checkpoint is not None:
            try:
                self.ocr_checkpoint.save_pages(
                    [
                        page
                        for page in doc.pages
                        if page.kind == TextKind.DIGITAL and page.index not in self.original_ocr
                    ]
                )
            except (OSError, sqlite3.Error) as exc:
                self._checkpoint_error(exc)
        self.doc = self._merge_run_result(self.doc, doc)
        for page in doc.pages:
            if page.kind == TextKind.FAILED:
                status = "failed"
            elif extracting and page.index in self.original_ocr:
                continue
            elif page.kind == TextKind.DIGITAL:
                status = "text"
                self._accept_page_text(page.index, page.text)
            elif extracting:
                continue
            else:
                status = "done"
                self.original_ocr.setdefault(page.index, page.text)
                self._accept_page_text(page.index, page.text)
            self._set_page_status(page.index, status)
        self._finish_worker()
        self.show_page(self.current)
        failed = len(doc.failed_pages)
        ok = len(doc.pages) - failed
        # Extract runs emit no per-page events, so settle the indeterminate bar here.
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(1)
        summary = f"Done: {ok} page(s)"
        if failed:
            summary += f", {failed} failed (use Retry Failed Pages)"
        self.run_progress_label.setText(summary)
        self.status.showMessage(f"Done: {len(doc.pages)} page(s)")

    @staticmethod
    def _merge_run_result(existing: ExtractedDoc | None, new: ExtractedDoc) -> ExtractedDoc:
        """Overlay a (possibly partial) run onto the previous result for the same
        document, so a partial re-run updates only its pages and leaves the rest
        intact for export. Falls back to the new doc when they don't match."""
        if (
            existing is None
            or existing.doc_id != new.doc_id
            or existing.page_count != new.page_count
        ):
            return new
        by_index = {page.index: page for page in existing.pages}
        for page in new.pages:
            by_index[page.index] = page
        pages = [by_index[index] for index in sorted(by_index)]
        return replace(new, pages=pages)

    def retry_failed_pages(self) -> None:
        if self.worker is not None or self.doc is None:
            return
        failed = self.doc.failed_pages
        if not failed:
            return
        spec = ",".join(str(page.index + 1) for page in failed)
        self.pages_field.setText(spec)
        self.ocr_mode_btn.setChecked(True)
        self.reprocess_ocr.setChecked(True)
        self.run_process()
        self.reprocess_ocr.setChecked(False)

    def _process_failed(self, message: str) -> None:
        self._finish_worker()
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.run_progress_label.setText("Run failed")
        show_error(
            self,
            "OCR stopped",
            "OCR stopped before it finished. Pages that were already done are kept, so "
            "you can run it again to continue.",
            message,
        )
        self.status.showMessage("Run failed")

    def _process_auth_required(self, message: str) -> None:
        self._finish_worker()
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.run_progress_label.setText("Sign in required")
        self.status.showMessage("Sign in required")
        # Offer in-app sign-in; retry the run only after a confirmed fresh sign-in.
        if (
            confirm(
                self,
                "Sign in required",
                "Sign in to Google to continue?",
                f"{message}\n\nLEXO uses your Google account to read scanned pages.",
                accept="Sign In with Google",
                reject="Not Now",
            )
            and self.login()
        ):
            self.run_process()

    def _process_cancelled(self) -> None:
        self._finish_worker()
        self._restore_ocr_checkpoint()
        self.show_page(self.current)
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        done = self.run_done + self.run_failed
        self.run_progress_label.setText(
            f"Cancelled: {done}/{self.run_total} page(s) done" if self.run_total else "Cancelled"
        )
        self.status.showMessage("Cancelled")

    def _reset_run_progress(self) -> None:
        self.run_total = 0
        self.run_done = 0
        self.run_failed = 0
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.run_progress_label.setText("Idle")

    def _finish_worker(self) -> None:
        worker = self.worker
        self.worker = None
        self.token = None
        self._cancelling = False
        self.cancel_act.setText("Cancel")
        self.progress.hide()
        # This runs from the worker's own done/failed/cancelled signal, so its
        # run() has just returned but the QThread may not be fully finished yet.
        # Wait for it before releasing, or Qt aborts with "QThread: Destroyed
        # while thread is still running" (most visible when cancelling mid-run).
        if worker is not None:
            worker.wait()
            worker.deleteLater()
        # A run never changes page count or order, and each page's status badge is
        # already redrawn live via _set_page_status, so there is nothing to rebuild
        # here. Re-rendering every thumbnail (hundreds, on the UI thread) was the
        # end-of-run freeze on large documents. Structural edits still rebuild via
        # their own _reload_pages.
        self.pages.setCurrentRow(self.current)
        self._refresh()

    def cancel_process(self) -> None:
        if self.token is None or self._cancelling:
            return
        self._cancelling = True
        self.token.cancel()
        # Show that the click registered and a stop is in progress: disable the
        # button, relabel it, and spin the bar until the worker actually stops.
        self.cancel_act.setText("Cancelling…")
        self.cancel_act.setEnabled(False)
        self.run_progress.setRange(0, 0)
        self.run_progress_label.setText("Cancelling…")
        self.status.showMessage("Cancelling…")
