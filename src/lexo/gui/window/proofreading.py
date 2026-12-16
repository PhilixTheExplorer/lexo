"""Page review and document-wide find and replace in the text pane."""

from __future__ import annotations

import re
import sqlite3
from bisect import bisect_left
from dataclasses import dataclass
from unicodedata import name

from lexo.gui.icons import material_icon
from lexo.gui.qt import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFont,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSize,
    QSplitter,
    Qt,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    Signal,
)
from lexo.gui.resources import myanmar_font_family

_EXPECTED_SCRIPTS = {"my": "Myanmar", "en": "Latin", "th": "Thai"}


def ocr_issue(text: str, language: str) -> str:
    if not text.strip():
        return "Empty OCR output"
    script = _EXPECTED_SCRIPTS.get(language.lower().replace("_", "-").split("-", 1)[0])
    if script:
        prefix = script.upper() + " "
        has_letters = False
        for char in text:
            if char.isalpha():
                has_letters = True
                if name(char, "").startswith(prefix):
                    return ""
        if has_letters:
            return f"No {script} text detected"
    return ""


def _text_view(font: QFont, label: str) -> QPlainTextEdit:
    view = QPlainTextEdit()
    view.setObjectName("ProofreadComparisonText")
    view.setFont(font)
    view.setAccessibleName(label)
    view.setReadOnly(True)
    return view


def _enable_window_controls(dialog: QDialog) -> None:
    dialog.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
    dialog.setWindowFlag(Qt.WindowMinMaxButtonsHint)


def _comparison_pane(heading: QWidget, view: QPlainTextEdit) -> QWidget:
    pane = QWidget()
    layout = QVBoxLayout(pane)
    layout.setContentsMargins(0, 0, 0, 0)
    row = QWidget()
    row.setFixedHeight(34)
    header = QHBoxLayout(row)
    header.setContentsMargins(4, 0, 4, 0)
    header.addWidget(heading, 0, Qt.AlignVCenter)
    header.addStretch(1)
    layout.addWidget(row)
    layout.addWidget(view, 1)
    return pane


def _select_span(view: QPlainTextEdit, text: str, start: int, length: int) -> None:
    # Qt's cursor positions count UTF-16 units, unlike Python string indexes.
    position = len(text[:start].replace("\r\n", "\n").encode("utf-16-le")) // 2
    width = len(text[start : start + length].replace("\r\n", "\n").encode("utf-16-le")) // 2
    cursor = view.textCursor()
    cursor.setPosition(position)
    cursor.setPosition(position + width, cursor.MoveMode.KeepAnchor)
    view.setTextCursor(cursor)
    view.ensureCursorVisible()


@dataclass(frozen=True)
class PageMatch:
    before: str
    after: str
    starts: list[int]
    first_number: int

    @property
    def count(self) -> int:
        return len(self.starts)


@dataclass(frozen=True)
class ReplacementChange:
    before: dict[int, str]
    after: dict[int, str]
    reviews: dict[int, str]


class FindReplaceDialog(QDialog):
    match_replaced = Signal(int, str)

    def __init__(self, parent: QWidget, texts: dict[int, str], font: QFont) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find and Replace")
        _enable_window_controls(self)
        self.resize(740, 530)
        self._texts = texts.copy()
        self.matches: dict[int, PageMatch] = {}
        self.replacements: dict[int, str] = {}
        self.target: int | None = None
        self.target_start = 0
        self._match_index = 0
        self._total_matches = 0
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.query = QLineEdit()
        self.replacement = QLineEdit()
        input_font = QFont(font)
        if myanmar := myanmar_font_family():
            # Qt sizes a single-line field from its primary font's line metrics.
            fallbacks = [family for family in font.families() if family != myanmar]
            input_font.setFamilies([myanmar, *fallbacks])
        self.query.setFont(input_font)
        self.replacement.setFont(input_font)
        self.replacement.setPlaceholderText("Leave empty to delete matches")
        form.addRow("&Find (case-sensitive)", self.query)
        form.addRow("Replace &with", self.replacement)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.preview_button = QPushButton("Find and Preview")
        self.preview_button.setDefault(True)
        self.preview_button.clicked.connect(lambda: self._preview())
        actions.addWidget(self.preview_button)
        self.summary = QLabel()
        actions.addWidget(self.summary, 1)
        layout.addLayout(actions)

        self.results = QTreeWidget()
        self.results.setAccessibleName("Matching pages")
        self.results.setHeaderLabels(["Page", "Matches"])
        self.results.setRootIsDecorated(False)
        self.results.setUniformRowHeights(True)
        self.results.setMaximumHeight(136)
        self.results.header().setMinimumSectionSize(72)
        self.results.currentItemChanged.connect(self._show_page)
        self.results.itemActivated.connect(lambda *_: self._go_to_match())
        layout.addWidget(self.results)

        navigation = QHBoxLayout()
        self.previous_match = QPushButton("Previous match")
        self.next_match = QPushButton("Next match")
        for button, step, shortcut in (
            (self.previous_match, -1, "Shift+F3"),
            (self.next_match, 1, "F3"),
        ):
            button.setShortcut(shortcut)
            button.setToolTip(f"{button.text()} ({shortcut})")
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, step=step: self._move_match(step))
            navigation.addWidget(button)
        self.match_position = QLabel()
        navigation.addWidget(self.match_position)
        navigation.addStretch(1)
        layout.addLayout(navigation)

        comparison = QSplitter()
        self.before = _text_view(font, "Before")
        self.after = _text_view(font, "After Replace All")
        for label, view in (("Before", self.before), ("After Replace All", self.after)):
            comparison.addWidget(_comparison_pane(QLabel(label), view))
        comparison.setSizes([370, 370])
        layout.addWidget(comparison, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.go_button = buttons.addButton("Go to Match", QDialogButtonBox.ActionRole)
        self.replace_match_button = buttons.addButton("Replace Match", QDialogButtonBox.ActionRole)
        self.replace_button = buttons.addButton("Replace All", QDialogButtonBox.ActionRole)
        for button in (
            self.go_button,
            self.replace_match_button,
            self.replace_button,
            buttons.button(QDialogButtonBox.Close),
        ):
            button.setAutoDefault(False)
        self.replace_match_button.clicked.connect(self._replace_match)
        self.replace_button.clicked.connect(self._replace_all)
        self.go_button.clicked.connect(self._go_to_match)
        buttons.rejected.connect(self.reject)
        self.undo_button = QPushButton("Undo Replace")
        self.undo_button.setAutoDefault(False)
        self.undo_button.setEnabled(False)
        footer = QHBoxLayout()
        footer.addWidget(self.undo_button)
        footer.addWidget(buttons, 1)
        layout.addLayout(footer)
        self.query.textChanged.connect(self._clear_preview)
        self.replacement.textChanged.connect(self._clear_preview)
        self._clear_preview()
        self.query.setFocus()

    def _clear_preview(self) -> None:
        self.matches.clear()
        self.results.clear()
        self._match_index = 0
        self._total_matches = 0
        self.match_position.clear()
        self.before.clear()
        self.after.clear()
        self.preview_button.setEnabled(bool(self.query.text()))
        self.replace_match_button.setEnabled(False)
        self.replace_button.setEnabled(False)
        self.go_button.setEnabled(False)
        self.previous_match.setEnabled(False)
        self.next_match.setEnabled(False)
        self.summary.setText("Enter text to find." if not self.query.text() else "")

    def _preview(self, *, resume_at: tuple[int, int] | None = None) -> None:
        query = self.query.text()
        if not query:
            return
        self._clear_preview()
        replacement = self.replacement.text()
        pattern = re.compile(re.escape(query))
        total = 0
        for index, before in self._texts.items():
            starts = [match.start() for match in pattern.finditer(before)]
            if starts:
                self.matches[index] = PageMatch(
                    before, before.replace(query, replacement), starts, total + 1
                )
                total += len(starts)
                item = QTreeWidgetItem([str(index + 1), str(len(starts))])
                item.setSizeHint(0, QSize(0, 26))
                self.results.addTopLevelItem(item)
        self.summary.setText(
            f"{total} match{'es' if total != 1 else ''} on "
            f"{len(self.matches)} page{'s' if len(self.matches) != 1 else ''}"
            if self.matches
            else "No matches"
        )
        self._total_matches = total
        self.results.resizeColumnToContents(0)
        row, match_index = self._resume_match(resume_at)
        self.results.setCurrentItem(self.results.topLevelItem(row))
        if match_index:
            match = self.matches[int(self.results.currentItem().text(0)) - 1]
            self._focus_match(match, match_index)
        self.previous_match.setEnabled(total > 1)
        self.next_match.setEnabled(total > 1)
        can_replace = bool(self.matches) and query != replacement
        self.replace_match_button.setEnabled(can_replace)
        self.replace_button.setEnabled(can_replace)

    def _resume_match(self, resume_at: tuple[int, int] | None) -> tuple[int, int]:
        if resume_at is not None:
            page, position = resume_at
            for row, (index, match) in enumerate(self.matches.items()):
                if index >= page:
                    match_index = bisect_left(match.starts, position) if index == page else 0
                    if match_index < match.count:
                        return row, match_index
        return 0, 0

    def _show_page(self, item: QTreeWidgetItem | None) -> None:
        self.go_button.setEnabled(item is not None)
        if item is not None:
            match = self.matches[int(item.text(0)) - 1]
            self.before.setPlainText(match.before)
            self.after.setPlainText(match.after)
            self._focus_match(match, 0)

    def _focus_match(self, match: PageMatch, index: int) -> None:
        self._match_index = index
        start = match.starts[index]
        query_length = len(self.query.text())
        replacement_length = len(self.replacement.text())
        after_start = start + index * (replacement_length - query_length)
        _select_span(self.before, match.before, start, query_length)
        _select_span(self.after, match.after, after_start, replacement_length)
        self.match_position.setText(f"Match {match.first_number + index} of {self._total_matches}")

    def _move_match(self, step: int) -> None:
        item = self.results.currentItem()
        if item is None:
            return
        match = self.matches[int(item.text(0)) - 1]
        index = self._match_index + step
        if 0 <= index < match.count:
            self._focus_match(match, index)
            return
        row = self.results.indexOfTopLevelItem(item)
        target = self.results.topLevelItem((row + step) % self.results.topLevelItemCount())
        if target is not item:
            self.results.setCurrentItem(target)
        match = self.matches[int(target.text(0)) - 1]
        self._focus_match(match, 0 if step > 0 else match.count - 1)

    def _go_to_match(self) -> None:
        if item := self.results.currentItem():
            self.target = int(item.text(0)) - 1
            self.target_start = self.matches[self.target].starts[self._match_index]
            self.accept()

    def _replace_match(self) -> None:
        if item := self.results.currentItem():
            index = int(item.text(0)) - 1
            match = self.matches[index]
            start = match.starts[self._match_index]
            end = start + len(self.query.text())
            replacement = self.replacement.text()
            changed = match.before[:start] + replacement + match.before[end:]
            self._texts[index] = changed
            self.match_replaced.emit(index, changed)
            self._preview(resume_at=(index, start + len(replacement)))

    def _replace_all(self) -> None:
        self.replacements = {index: match.after for index, match in self.matches.items()}
        self.accept()

    def restore_texts(self, texts: dict[int, str]) -> None:
        if texts:
            self._texts.update(texts)
            self._preview(resume_at=(min(texts), 0))


class ProofreadingMixin:
    def toggle_proofreading_pane(self) -> None:
        preview = self.work_surface.widget(0)
        state = self._split_before_expansion
        if state is None:
            self._split_before_expansion = self.work_surface.saveState()
            preview.hide()
            label, icon = "Restore side-by-side view", "fullscreen_exit"
        else:
            preview.show()
            self.work_surface.restoreState(state)
            self._split_before_expansion = None
            label, icon = "Expand proofreading pane", "fullscreen"
        self.expand_proofreading_act.setText(label)
        self.expand_proofreading_act.setToolTip(label)
        self.expand_proofreading_act.setIcon(material_icon(icon))
        self.expand_proofreading_button.setAccessibleName(label)

    def _refresh_review(self, editable: bool) -> None:
        index = self.current
        available = self.page_texts.keys() | self.edits.keys()
        unreviewed = available - self.reviewed.keys()
        reviewable = index in available
        reviewed = index in self.reviewed
        if reviewable:
            status = "Reviewed" if reviewed else "Unreviewed"
            tone = "reviewed" if reviewed else "unreviewed"
        elif self.page_status.get(index) == "failed":
            status, tone = "OCR failed", "failed"
        else:
            status, tone = "Awaiting OCR", "pending"
        self.review_status.setText(status)
        if self.review_status.property("tone") != tone:
            self.review_status.setProperty("tone", tone)
            self.review_status.style().unpolish(self.review_status)
            self.review_status.style().polish(self.review_status)
        issue = ""
        if index in self.original_ocr and index in self.page_texts:
            issue = ocr_issue(self.page_texts[index], self.service.settings.ocr_language)
        self.review_issue.setText(issue)
        self.review_issue.setVisible(bool(issue))

        count = len(available) - len(unreviewed)
        self.review_progress_label.setText(f"{count} / {self.page_count} reviewed")
        self.review_progress_bar.setRange(0, max(1, self.page_count))
        self.review_progress_bar.setValue(count)

        can_mark = reviewable and not reviewed
        self.next_unreviewed_act.setEnabled(editable and bool(unreviewed))
        self.mark_reviewed_act.setEnabled(editable and can_mark)
        if can_mark:
            label = "Review && next" if len(unreviewed) > 1 else "Mark reviewed"
        elif self.page_count and count == self.page_count:
            label = "Review complete"
        else:
            label = "Next unreviewed"
        self.review_next_button.setText(label)
        self.review_next_button.setIcon(
            material_icon("check" if can_mark or count == self.page_count else "chevron_right")
        )
        self.review_next_button.setEnabled(editable and bool(unreviewed))
        self.original_ocr_act.setEnabled(editable and index in self.original_ocr)
        self.find_replace_act.setEnabled(editable and bool(available))
        self.undo_replace_act.setEnabled(editable and self._can_undo_replace())

    def review_and_next(self) -> None:
        if self.mark_reviewed_act.isEnabled():
            self.mark_reviewed()
        if self.next_unreviewed_act.isEnabled():
            self.next_unreviewed()

    def next_unreviewed(self) -> None:
        available = (self.page_texts.keys() | self.edits.keys()) - self.reviewed.keys()
        if available:
            target = min(available, key=lambda index: (index <= self.current, index))
            self.pages.setCurrentRow(target)
            self.text.setFocus()

    def mark_reviewed(self) -> None:
        index = self.current
        review = {index: self.effective_text(index)}
        if self._ensure_project() and self.ocr_checkpoint is not None:
            try:
                self.ocr_checkpoint.save_reviews(review)
            except (OSError, sqlite3.Error) as exc:
                self._checkpoint_error(exc)
        self.reviewed.update(review)
        self._refresh()

    def show_original_ocr(self) -> None:
        index = self.current
        first = self.original_ocr[index]
        latest = self.page_texts.get(index, first)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Compare OCR · Page {index + 1}")
        _enable_window_controls(dialog)
        dialog.resize(780, 480)
        layout = QVBoxLayout(dialog)
        comparison = QSplitter()
        source = _text_view(self.text.font(), "Original OCR")
        source.setPlaceholderText("Empty OCR output")
        source.setPlainText(first)
        source_heading: QWidget = QLabel("Original OCR")
        if first != latest:
            selector = QComboBox()
            selector.setAccessibleName("OCR result to compare")
            selector.addItems(["Original OCR", "Latest OCR"])

            def show_source(selected: int) -> None:
                source.setPlainText((first, latest)[selected])
                source.setAccessibleName(selector.itemText(selected))

            selector.currentIndexChanged.connect(show_source)
            source_heading = selector
        working = _text_view(self.text.font(), "Working text")
        working.setPlainText(self.effective_text(index))
        comparison.addWidget(_comparison_pane(source_heading, source))
        comparison.addWidget(_comparison_pane(QLabel("Working text"), working))
        comparison.setSizes([390, 390])
        layout.addWidget(comparison, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def find_replace(self) -> None:
        available = self.page_texts.keys() | self.edits.keys()
        texts = {index: self.effective_text(index) for index in sorted(available)}
        dialog = FindReplaceDialog(self, texts, self.text.font())

        def replace_match(index: int, text: str) -> None:
            self._apply_find_replacements({index: text}, 1)
            dialog.undo_button.setEnabled(self.undo_replace_act.isEnabled())

        def undo_match() -> None:
            dialog.restore_texts(self.undo_find_replace())
            dialog.undo_button.setEnabled(self.undo_replace_act.isEnabled())

        dialog.match_replaced.connect(replace_match)
        dialog.undo_button.clicked.connect(undo_match)
        dialog.undo_button.setEnabled(self.undo_replace_act.isEnabled())
        accepted = dialog.exec()
        if accepted and dialog.target is not None:
            self.pages.setCurrentRow(dialog.target)
            self.text.setFocus()
            _select_span(
                self.text,
                self.effective_text(dialog.target),
                dialog.target_start,
                len(dialog.query.text()),
            )
        elif accepted and dialog.replacements:
            count = sum(match.count for match in dialog.matches.values())
            self._apply_find_replacements(dialog.replacements, count)
        dialog.deleteLater()

    def _apply_find_replacements(self, replacements: dict[int, str], count: int) -> None:
        self.find_undo.append(
            ReplacementChange(
                before={index: self.effective_text(index) for index in replacements},
                after=replacements.copy(),
                reviews={
                    index: self.reviewed[index] for index in replacements if index in self.reviewed
                },
            )
        )
        self._apply_corrections(replacements)
        if self.current in replacements:
            self._show_working_text()
        self.notify(f"Replaced {count} match{'es' if count != 1 else ''}")

    def _can_undo_replace(self) -> bool:
        return bool(self.find_undo) and all(
            self.effective_text(index) == text for index, text in self.find_undo[-1].after.items()
        )

    def undo_find_replace(self) -> dict[int, str]:
        if not self._can_undo_replace():
            return {}
        change = self.find_undo.pop()
        self._apply_corrections(change.before, restored_reviews=change.reviews)
        if self.current in change.before:
            self._show_working_text()
        self.notify("Replacement undone")
        return change.before
