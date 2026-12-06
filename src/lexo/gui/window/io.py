"""Opening, the page model, rendering, proofread text, saving, and export.

A mixin of `MainWindow`. The document editing itself lives in `WorkingDocument`;
this layer is the bridge between that model and the Qt widgets.
"""

from __future__ import annotations

import base64
import sqlite3
from dataclasses import replace
from pathlib import Path

from lexo.domain.models import ExtractedDoc, PageText, TextKind
from lexo.domain.ranges import PageRanges
from lexo.export import EXTENSIONS
from lexo.gui.constants import IMAGE_FILTER
from lexo.gui.document import WorkingDocument
from lexo.gui.icons import material_icon
from lexo.gui.qt import (
    QApplication,
    QColor,
    QFileDialog,
    QIcon,
    QListWidgetItem,
    QMessageBox,
    QPainter,
    QPixmap,
    Qt,
)
from lexo.gui.rendering import render_page, render_pdf_page_from_doc
from lexo.infra import paths as app_paths
from lexo.infra.ocr_checkpoint import OcrCheckpoint
from lexo.infra.projects import Project, list_projects

# Per-page status -> (material icon, color) badge drawn on the thumbnail corner.
# Pages that still need OCR get no badge, to keep the strip quiet.
_STATUS_BADGES = {
    "text": ("check_circle", "#6fb0ff"),
    "done": ("check_circle", "#7bd88f"),
    "working": ("schedule", "#f0c674"),
    "failed": ("error", "#ff7b7b"),
}


class DocumentIOMixin:
    # opening

    def open_document(self) -> None:
        if not self.open_act.isEnabled() or not self._confirm_discard():
            return
        filters = "Documents (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp);;All files (*.*)"
        filename, _ = QFileDialog.getOpenFileName(self, "Open document", "", filters)
        if filename:
            path = Path(filename)
            self.load_document([path], "pdf" if path.suffix.lower() == ".pdf" else "images")

    def open_image_set(self) -> None:
        if not self.open_set_act.isEnabled() or not self._confirm_discard():
            return
        filenames, _ = QFileDialog.getOpenFileNames(self, "Open image set", "", IMAGE_FILTER)
        if filenames:
            self.load_document([Path(p) for p in filenames], "images")

    def close_document(self) -> None:
        if self.document is None or not self._confirm_discard():
            return
        self.document.cleanup()
        self.document = None
        self.project = None
        self.ocr_checkpoint = None
        self.doc = None
        self.current = 0
        self.page_count = 0
        self.page_kinds.clear()
        self.page_status.clear()
        self.page_texts.clear()
        self.edits.clear()
        self.original_ocr.clear()
        self.reviewed.clear()
        self.find_undo.clear()
        self._thumb_base.clear()
        self.tune.reset_crop()
        self.tune.reset_split()
        self.preview.set_crop_mode(False)
        self.preview.set_split_mode(False)
        self.pages.blockSignals(True)
        self.pages.clear()
        self.pages.blockSignals(False)
        self.preview.clear_image("Open a document to preview pages")
        self.text.blockSignals(True)
        self.text.clear()
        self.text.blockSignals(False)
        self.pages_field.clear()
        self._update_nav()
        self._update_page_count_label()
        self._update_title()
        self.status.showMessage("Closed document")
        self._refresh()

    def _refresh_projects(self) -> None:
        self.projects_panel.set_projects(
            [
                (project, project.reviewed_count(self.service.settings))
                for project in list_projects()
            ]
        )

    def open_project(self, project: Project) -> None:
        if not self.open_act.isEnabled() or not self._confirm_discard():
            return
        try:
            project = Project.open(project.directory)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.critical(self, "Open project failed", str(exc))
            self._refresh_projects()
            return
        self.load_document(list(project.files), project.kind, project=project)

    def load_document(
        self, paths: list[Path], kind: str, *, project: Project | None = None
    ) -> None:
        self.status.showMessage("Opening document...")
        self.progress.setRange(0, 0)
        self.progress.show()
        self._pump_ui()
        document = None
        try:
            document = WorkingDocument.open(self.service.toolkit, self._tmpdir, paths, kind)
            scan = document.scan_pages()
        except Exception as exc:
            if document is not None:
                document.cleanup()
            self.progress.hide()
            QMessageBox.critical(self, "Open failed", str(exc))
            return
        previous = self.document
        self._restore_project_docks()
        self.document = document
        self.project = project
        if project is not None:
            document.source = Path(project.name)
        self.current = 0
        self.doc = None
        self.edits.clear()
        self.page_texts.clear()
        self.original_ocr.clear()
        self.reviewed.clear()
        self.find_undo.clear()
        self.page_count = document.page_count
        self._apply_scan_to_model(scan)
        if previous is not None:
            previous.cleanup()
        self.reprocess_ocr.setChecked(False)
        self._bind_ocr_checkpoint()
        restored = self._restore_ocr_checkpoint()
        self.status.showMessage("Rendering page thumbnails...")
        self.progress.setRange(0, max(1, self.page_count))
        self.progress.setValue(0)
        self._pump_ui()
        start_page = min(project.current_page, self.page_count - 1) if project else 0
        self._reload_pages(select=start_page)
        self.show_page(start_page)
        self.progress.hide()
        message = f"Opened {self._title()} ({self.page_count} page(s))"
        if restored:
            message += f" · Restored OCR for {restored} page(s)"
        self.status.showMessage(message)
        self._update_title()
        self._refresh()
        # If the crop box is toggled on (e.g. the Edit tab is active), show it.
        self._toggle_crop(self.tune.crop_toggle.isChecked())

    # page model

    def _ocr_input(self) -> Path | list[Path]:
        assert self.document is not None
        if self.document.is_image_set:
            return self.document.work_images
        return self.document.ocr_path(0)

    def _bind_ocr_checkpoint(self) -> None:
        self.ocr_checkpoint = None
        try:
            database = (
                self.project.database
                if self.project
                else app_paths.data_dir() / "ocr-checkpoints.sqlite3"
            )
            self.ocr_checkpoint = self._new_ocr_checkpoint(database)
        except (OSError, sqlite3.Error) as exc:
            self._checkpoint_error(exc)

    def _new_ocr_checkpoint(self, database: Path) -> OcrCheckpoint:
        return self.service.ocr_checkpoint(
            self._ocr_input(), database, provider="google", force_ocr=True
        )

    def _checkpoint_error(self, exc: Exception) -> None:
        self.ocr_checkpoint = None
        QMessageBox.warning(self, "OCR recovery unavailable", str(exc))

    def _restore_ocr_checkpoint(self) -> int:
        checkpoint = self.ocr_checkpoint
        if checkpoint is None:
            return 0
        try:
            pages = checkpoint.pages()
            self.edits.update(checkpoint.edits())
            self.original_ocr.update(checkpoint.originals())
            reviews = checkpoint.reviews()
        except (OSError, sqlite3.Error) as exc:
            self._checkpoint_error(exc)
            return 0
        if pages:
            if any(page.kind != TextKind.DIGITAL for page in pages):
                self.ocr_mode_btn.setChecked(True)
            self.doc = self._merge_run_result(
                self.doc,
                ExtractedDoc(checkpoint.doc_id, self.document.source.name, self.page_count, pages),
            )
            for page in pages:
                if page.kind != TextKind.FAILED:
                    self.page_texts[page.index] = page.text
                status = {
                    TextKind.FAILED: "failed",
                    TextKind.DIGITAL: "text",
                }.get(page.kind, "done")
                self._set_page_status(page.index, status)
        self.reviewed.update(
            (index, text)
            for index, text in reviews.items()
            if index < self.page_count
            and (index in self.page_texts or index in self.edits)
            and text == self.effective_text(index)
        )
        return sum(page.kind != TextKind.FAILED for page in pages)

    def _advance_ocr_checkpoint(self, order: list[int] | None = None) -> None:
        self.find_undo.clear()
        previous = self.ocr_checkpoint
        self._bind_ocr_checkpoint()
        checkpoint = self.ocr_checkpoint
        if checkpoint is None or checkpoint == previous:
            return
        try:
            checkpoint.save_originals(self.original_ocr)
            if self.doc is not None:
                positions = {old: new for new, old in enumerate(order)} if order else None
                if previous is not None:
                    checkpoint.save_pages(
                        [
                            replace(page, index=positions[page.index]) if positions else page
                            for page in previous.pages()
                        ]
                    )
                self.doc = replace(self.doc, doc_id=checkpoint.doc_id)
            checkpoint.save_edits(dict(self.edits))
            checkpoint.save_reviews(self.reviewed)
        except (OSError, sqlite3.Error) as exc:
            self._checkpoint_error(exc)

    def _apply_scan_to_model(self, scan: list[PageText]) -> None:
        """Set the per-page kind/status/text dicts from a fresh page scan."""
        self.page_kinds.clear()
        self.page_status.clear()
        for page in scan:
            self.page_kinds[page.index] = page.kind
            if page.kind == TextKind.DIGITAL and page.text.strip():
                self.page_texts[page.index] = page.text
                self.page_status[page.index] = "text"
            else:
                self.page_status[page.index] = "needs OCR"

    def _reload_pages(
        self, select: int | None = 0, thumbs: dict[int, bytes | None] | None = None
    ) -> None:
        """Rebuild the page strip. When `thumbs` is given (pre-rendered off the UI
        thread by the edit worker), use those bytes instead of rendering here, so
        no PyMuPDF work happens on the UI thread."""
        self.pages.blockSignals(True)
        self.pages.clear()
        self._thumb_base.clear()
        pdf_doc = None
        try:
            if thumbs is None and self.document is not None and self.document.is_pdf:
                import pymupdf

                assert self.document.work_path is not None
                pdf_doc = pymupdf.open(self.document.work_path)
            for index in range(self.page_count):
                item = QListWidgetItem(self._page_item_text(index))
                if thumbs is not None:
                    pixmap = self._pixmap_from_bytes(thumbs.get(index))
                else:
                    pixmap = self._thumbnail_pixmap(index, pdf_doc)
                if pixmap is not None:
                    self._thumb_base[index] = pixmap
                    item.setIcon(self._decorate_thumb(pixmap, self.page_status.get(index, "")))
                self.pages.addItem(item)
                if self.progress.isVisible():
                    self.progress.setValue(index + 1)
                    if index % 8 == 0:
                        self._pump_ui()
        finally:
            if pdf_doc is not None:
                pdf_doc.close()
            self.pages.blockSignals(False)
        self._update_nav()
        self._update_page_count_label()
        if select is not None:
            self.pages.setCurrentRow(select if self.page_count else -1)

    @staticmethod
    def _pixmap_from_bytes(data: bytes | None) -> QPixmap | None:
        if not data:
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(data, "PNG"):
            return None
        return pixmap

    def _thumbnail_pixmap(self, index: int, pdf_doc: object | None = None) -> QPixmap | None:
        if self.document is None:
            return None
        path, kind, render_index = self.document.render_target(index)
        try:
            if kind == "pdf" and pdf_doc is not None:
                b64, _, _ = render_pdf_page_from_doc(pdf_doc, render_index, 120, 160)
            else:
                b64, _, _ = render_page(path, kind, 120, 160, render_index)
        except Exception:
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(base64.b64decode(b64), "PNG"):
            return None
        return pixmap

    def _decorate_thumb(self, base: QPixmap, status: str) -> QIcon:
        """Draw the per-page status icon in the thumbnail's bottom-right corner."""
        badge = _STATUS_BADGES.get(status)
        if badge is None:
            return QIcon(base)
        name, color = badge
        pm = QPixmap(base)
        d = max(18, pm.width() // 4)
        margin = 3
        x = pm.width() - d - margin
        y = pm.height() - d - margin
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 200))
        painter.drawEllipse(x, y, d, d)
        glyph = material_icon(name, color, d - 4).pixmap(d - 4, d - 4)
        painter.drawPixmap(x + 2, y + 2, glyph)
        painter.end()
        return QIcon(pm)

    def _pump_ui(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def _set_busy(self, message: str) -> None:
        """Show an immediate busy state before a blocking UI-thread operation.

        Page edits re-save the file, re-scan the text, and re-render every
        thumbnail; on a large document that takes a noticeable moment, so give
        the user feedback that something is happening rather than a frozen UI.
        """
        self.status.showMessage(message)
        self.progress.setRange(0, 0)  # indeterminate until the thumbnail reload
        self.progress.setValue(0)
        self.progress.show()
        self._pump_ui()

    def show_page(self, index: int) -> None:
        if index < 0 or self.page_count == 0 or self.document is None:
            return
        # Note: do NOT save the editor here. The text shown belongs to the
        # previous page/document, while `current` is about to change - saving now
        # would write stale text into the new page's edits. Edits are captured
        # live by `_capture_edit` on every keystroke, so nothing is lost.
        self.current = min(index, self.page_count - 1)
        path, kind, render_index = self.document.render_target(self.current)
        try:
            b64, _, _ = render_page(path, kind, 1100, 1100, render_index)
        except Exception as exc:
            self.preview.clear_image(f"Could not render page: {exc}")
        else:
            pixmap = QPixmap()
            pixmap.loadFromData(base64.b64decode(b64), "PNG")
            self.preview.set_image(pixmap)
            # set_image clears the crop box; redraw it so it survives navigation.
            self._sync_crop_to_preview()
        self._show_working_text()
        self.page_input.blockSignals(True)
        self.page_input.setText(str(self.current + 1))
        self.page_input.blockSignals(False)
        self.status.showMessage(f"{self._title()} - page {self.current + 1}/{self.page_count}")
        self._refresh()

    # navigation and pages-strip view

    def go_prev(self) -> None:
        if self.current > 0:
            self.pages.setCurrentRow(self.current - 1)

    def go_next(self) -> None:
        if self.page_count and self.current < self.page_count - 1:
            self.pages.setCurrentRow(self.current + 1)

    def _step_page(self, step: int) -> None:
        """Move `step` pages from the current one, clamped to the document."""
        if self.page_count == 0:
            return
        target = min(max(self.current + step, 0), self.page_count - 1)
        if target != self.current:
            self.pages.setCurrentRow(target)

    def _commit_page_input(self) -> None:
        if self.page_count == 0:
            return
        try:
            value = int(self.page_input.text().strip())
        except ValueError:
            self.page_input.setText(str(self.current + 1))
            return
        value = min(self.page_count, max(1, value))
        if value - 1 != self.current:
            self.pages.setCurrentRow(value - 1)
        else:
            self.page_input.setText(str(value))

    def _update_nav(self) -> None:
        n = self.page_count
        self.page_input.blockSignals(True)
        if n:
            self.page_input.setText(str(self.current + 1))
            self.page_total_label.setText(f"/ {n}")
            self.page_input.setEnabled(True)
        else:
            self.page_input.setText("")
            self.page_total_label.setText("/ 0")
            self.page_input.setEnabled(False)
        self.page_input.blockSignals(False)

    def _on_pages_selection(self) -> None:
        self._update_page_count_label()

    def _update_page_count_label(self) -> None:
        if self.page_count == 0:
            self.page_count_label.setText("No document")
            return
        selected = len({i.row() for i in self.pages.selectedIndexes()})
        plural = "s" if self.page_count != 1 else ""
        base = f"{self.page_count} page{plural}"
        self.page_count_label.setText(f"{base} · {selected} selected" if selected else base)

    def _sync_selection_from_field(self) -> None:
        """Highlight the pages a manually typed range covers, so the user sees them."""
        spec = self.pages_field.text().strip()
        rows: list[int] = []
        if spec:
            try:
                rows = PageRanges.parse(spec).resolve(self.page_count)
            except ValueError:
                return  # incomplete/invalid while typing: leave the selection as is
        self.pages.blockSignals(True)
        self.pages.clearSelection()
        for row in rows:
            item = self.pages.item(row)
            if item is not None:
                item.setSelected(True)
        self.pages.blockSignals(False)
        self._update_page_count_label()

    # proofread text

    def _capture_edit(self) -> None:
        if self.page_count:
            self._apply_corrections({self.current: self.text.toPlainText()})

    def _show_working_text(self) -> None:
        self.text.setPlaceholderText(
            "Type a correction here."
            if self.current in self.original_ocr or self.current in self.edits
            else self.text_intro
        )
        blocked = self.text.blockSignals(True)
        self.text.setPlainText(self.effective_text(self.current))
        self.text.blockSignals(blocked)

    def _apply_corrections(
        self, texts: dict[int, str], *, restored_reviews: dict[int, str] | None = None
    ) -> None:
        changes = {
            index: text if text != self.page_texts.get(index, "") else None
            for index, text in texts.items()
            if text != self.effective_text(index)
        }
        if not changes:
            return
        if self.ocr_checkpoint is not None:
            try:
                self.ocr_checkpoint.save_edits(changes, restored_reviews=restored_reviews)
            except (OSError, sqlite3.Error) as exc:
                self._checkpoint_error(exc)
        for index, text in changes.items():
            if text is not None:
                self.edits[index] = text
            else:
                self.edits.pop(index, None)
            self.reviewed.pop(index, None)
        if restored_reviews:
            self.reviewed.update(restored_reviews)
        self._refresh_review(not self.text.isReadOnly())

    def _accept_page_text(self, index: int, text: str) -> None:
        self.page_texts[index] = text
        if index in self.reviewed and self.reviewed[index] != self.effective_text(index):
            self.reviewed.pop(index)
            if self.ocr_checkpoint is not None:
                try:
                    self.ocr_checkpoint.clear_review(index)
                except (OSError, sqlite3.Error) as exc:
                    self._checkpoint_error(exc)

    def effective_text(self, index: int) -> str:
        return self.edits.get(index, self.page_texts.get(index, ""))

    def copy_text(self) -> None:
        text = self.text.toPlainText()
        if not text.strip():
            self.notify("No text to copy yet")
            return
        QApplication.clipboard().setText(text)
        self.notify("Copied to clipboard")

    # saving / export

    def save_project(self) -> bool:
        document = self.document
        if document is None or not self.save_act.isEnabled():
            return False
        try:
            project = self.project or Project.create(document.source.name, document.kind)
            checkpoint = self._new_ocr_checkpoint(project.database)
            previous = self.ocr_checkpoint
            if previous != checkpoint:
                checkpoint.save_originals(self.original_ocr)
                if previous is not None and previous.doc_id == checkpoint.doc_id:
                    checkpoint.save_pages(previous.pages())
                elif self.doc is not None and self.doc.doc_id == checkpoint.doc_id:
                    checkpoint.save_pages(
                        [
                            replace(
                                page,
                                text=self.page_texts[page.index],
                                kind=TextKind.SCANNED,
                                error=None,
                            )
                            if page.index in self.original_ocr and page.index in self.page_texts
                            else page
                            for page in self.doc.pages
                            if page.index in self.original_ocr
                            or page.kind in (TextKind.DIGITAL, TextKind.FAILED)
                        ]
                    )
                checkpoint.save_edits(dict(self.edits))
                checkpoint.save_reviews(self.reviewed)
            self.project = project.save(
                document.project_sources() if document.dirty or not project.files else None,
                self.page_count,
                self.current,
                ocr_key=checkpoint.key,
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            QMessageBox.critical(self, "Save project failed", str(exc))
            return False
        self.ocr_checkpoint = checkpoint
        document.dirty = False
        if self._project_dock_state is not None:
            self._refresh_projects()
        self._update_title()
        self._refresh()
        self.notify(f"Saved project · {project.name}")
        return True

    def save_document_copy(self) -> None:
        if self.document is None:
            return
        if self.document.is_image_set:
            folder = QFileDialog.getExistingDirectory(self, "Save images to folder")
            if not folder:
                return
            try:
                self.document.save_images(Path(folder))
            except Exception as exc:
                QMessageBox.critical(self, "Save failed", str(exc))
                return
            self.notify("Saved images")
            return
        suffix = (self.document.work_path or self.document.work_images[0]).suffix
        out, _ = QFileDialog.getSaveFileName(
            self, "Save Document Copy", f"{self._stem()}{suffix}", f"*{suffix}"
        )
        if not out:
            return
        try:
            self.document.save_copy(Path(out))
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return
        self.notify(f"Saved {Path(out).name}")

    def export_current(self) -> None:
        doc = self.assembled_doc()
        if doc is None:
            QMessageBox.information(self, "Export", "Run extraction or OCR first.")
            return
        fmt = self.format.currentData()
        try:
            content = self.service.export(doc, fmt)
        except Exception as exc:
            QMessageBox.critical(self, "Export failed", str(exc))
            return
        ext = EXTENSIONS[fmt]
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export text", f"{Path(doc.source_name).stem}{ext}", f"*{ext}"
        )
        if filename:
            Path(filename).write_text(content, encoding="utf-8")
            self.notify(f"Exported {Path(filename).name}")

    def assembled_doc(self) -> ExtractedDoc | None:
        if self.doc is None:
            return None
        pages = {page.index: page for page in self.doc.pages}
        for index, text in self.edits.items():
            if index not in pages:
                kind = self.page_kinds.get(index, TextKind.UNKNOWN)
                pages[index] = PageText(index, text, kind)
        return replace(
            self.doc,
            pages=[
                replace(page, text=self.edits.get(index, self.page_texts.get(index, page.text)))
                for index, page in sorted(pages.items())
            ],
        )
