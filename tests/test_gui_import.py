import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp
from threading import get_ident
from types import SimpleNamespace

import pytest


def load_and_wait(window: object, paths: list[Path], kind: str) -> None:
    window.load_document(paths, kind)
    wait_for_open(window)


def wait_for_open(window: object) -> None:
    from lexo.gui.qt import QApplication

    worker = window.open_worker
    assert worker is not None and worker.wait(10000)
    QApplication.processEvents()
    assert window.open_worker is None


def test_gui_module_imports() -> None:
    # The GUI cannot be rendered headless, but importing it catches syntax,
    # import, and wiring errors at module load time.
    from lexo.gui.app import run

    assert callable(run)


def test_bundled_myanmar_font_registers() -> None:
    # Burmese must render even with no Myanmar font on the OS, so the bundled
    # Noto Sans Myanmar has to load. Needs a QApplication; run it offscreen and
    # skip if this environment cannot start Qt at all.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from lexo.gui.qt import QApplication
    except Exception as exc:  # pragma: no cover - Qt not importable
        pytest.skip(f"Qt unavailable: {exc}")

    try:
        app = QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - no display backend
        pytest.skip(f"Qt cannot start: {exc}")
    assert app is not None

    from lexo.gui.resources import myanmar_font_family

    assert myanmar_font_family() == "Noto Sans Myanmar"


def test_batch_ocr_dialog_constructs() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo.gui.batch_dialog import BatchOcrDialog

    app = QApplication.instance() or QApplication([])
    dialog = BatchOcrDialog()
    assert dialog.windowTitle() == "Batch OCR PDFs"
    dialog.close()
    assert app is not None


def test_startup_update_notice_and_opt_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication, QSettings

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo import __version__
    from lexo.gui.window import updates
    from lexo.gui.window.shell import MainWindow
    from lexo.update import UpdateStatus

    settings = QSettings(str(tmp_path / "lexo.ini"), QSettings.IniFormat)
    monkeypatch.setattr(MainWindow, "_settings", lambda self: settings)
    monkeypatch.setattr(MainWindow, "_refresh_account", lambda self: None)
    monkeypatch.setattr("lexo.infra.paths.new_session_tmpdir", lambda: Path(mkdtemp(dir=tmp_path)))
    now = 100_000
    latest = "900.1"
    calls: list[int] = []
    urls: list[str] = []
    manual_results: list[str] = []

    def check() -> UpdateStatus:
        calls.append(get_ident())
        return UpdateStatus(__version__, latest, True, "https://pypi.org/project/lexo/")

    monkeypatch.setattr(updates, "time", lambda: now)
    monkeypatch.setattr(updates, "check_update_available", check)
    monkeypatch.setattr(
        updates,
        "QDesktopServices",
        SimpleNamespace(openUrl=lambda url: urls.append(url.toString())),
    )
    monkeypatch.setattr(
        MainWindow,
        "_show_update_result",
        lambda self, result: manual_results.append(result.latest_version),
    )
    app = QApplication.instance() or QApplication([])

    def finish(window: MainWindow) -> None:
        worker = window._update_worker
        assert worker is not None and worker.wait(5000)
        app.processEvents()
        assert window._update_worker is None

    first = MainWindow()
    try:
        app.processEvents()
        assert first.auto_update_act.isChecked()
        finish(first)
        assert len(calls) == 1 and calls[0] != get_ident()
        home = first.empty_import_panel
        assert not home.update_notice.isHidden()
        home.view_update_button.click()
        assert urls == ["https://pypi.org/project/lexo/900.1/"]
        home.dismiss_update_button.click()
        assert home.update_notice.isHidden()
        assert not manual_results
    finally:
        first.close()

    second = MainWindow()
    try:
        app.processEvents()
        assert second.auto_update_act.isChecked()
        assert second._update_worker is None
        assert len(calls) == 1
        assert second.empty_import_panel.update_notice.isHidden()
        second.check_update_act.trigger()
        assert second._toast.text() == "Checking PyPI for updates…"
        finish(second)
        assert len(calls) == 2
        assert manual_results == ["900.1"]
        assert second.empty_import_panel.update_notice.isHidden()
    finally:
        second.close()

    now += 24 * 60 * 60
    latest = "900.2"
    third = MainWindow()
    try:
        app.processEvents()
        finish(third)
        assert len(calls) == 3
        assert not third.empty_import_panel.update_notice.isHidden()
        assert third.empty_import_panel.update_text.text() == "LEXO 900.2 is available"
        third.auto_update_act.setChecked(False)
        assert third._toast.text() == "Automatic update checks are off"
        assert third.empty_import_panel.update_notice.isHidden()
    finally:
        third.close()

    now += 24 * 60 * 60
    fourth = MainWindow()
    try:
        app.processEvents()
        assert not fourth.auto_update_act.isChecked()
        assert fourth._update_worker is None
        assert len(calls) == 3
        assert fourth.empty_import_panel.update_notice.isHidden()
    finally:
        fourth.close()


def test_find_replace_moves_between_occurrences(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication, Qt, QWidget

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo.gui.window.proofreading import FindReplaceDialog

    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    dialog = FindReplaceDialog(
        parent, {0: "😀 alpha / alpha", 2: "alpha at the start"}, parent.font()
    )
    for field in (dialog.query, dialog.replacement):
        assert field.font().families()[0] == "Noto Sans Myanmar"
        assert field.sizeHint().height() > field.fontMetrics().height()
    assert dialog.windowFlags() & Qt.WindowMinMaxButtonsHint == Qt.WindowMinMaxButtonsHint
    dialog.showMaximized()
    assert dialog.isMaximized()
    dialog.showNormal()
    assert not dialog.isMaximized()
    dialog.query.setText("alpha")
    dialog.replacement.setText("A")
    assert not dialog.next_match.isEnabled()
    dialog.preview_button.click()
    assert dialog.match_position.text() == "Match 1 of 3"
    assert dialog.before.textCursor().selectionStart() == 3
    dialog.next_match.click()
    assert dialog.match_position.text() == "Match 2 of 3"
    assert dialog.before.textCursor().selectionStart() == 11
    assert dialog.after.textCursor().selectionStart() == 7
    assert dialog.after.textCursor().selectedText() == "A"
    dialog.next_match.click()
    assert dialog.match_position.text() == "Match 3 of 3"
    assert dialog.results.currentItem().text(0) == "3"
    dialog.next_match.click()
    assert dialog.match_position.text() == "Match 1 of 3"
    dialog.previous_match.click()
    assert dialog.match_position.text() == "Match 3 of 3"
    dialog.previous_match.click()
    assert dialog.match_position.text() == "Match 2 of 3"
    applied = []
    dialog.match_replaced.connect(lambda page, text: applied.append((page, text)))
    dialog.replace_match_button.click()
    assert applied == [(0, "😀 alpha / A")]
    assert dialog.match_position.text() == "Match 2 of 2"
    assert dialog.results.currentItem().text(0) == "3"
    dialog.previous_match.click()
    dialog.go_button.click()
    assert dialog.target == 0
    assert dialog.target_start == 2
    assert app is not None


def test_projects_shows_review_progress_on_first_open(
    make_pdf: Callable[[Path, int], Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo.domain.models import PageText, TextKind
    from lexo.gui.window.shell import MainWindow
    from lexo.infra.projects import Project
    from lexo.infra.settings import Settings
    from lexo.pdf.pymupdf_toolkit import PyMuPdfToolkit
    from lexo.services import LexoService

    monkeypatch.setattr("lexo.infra.paths.data_dir", lambda: tmp_path)
    work = tmp_path / "working"
    work.mkdir()
    monkeypatch.setattr("lexo.infra.paths.new_session_tmpdir", lambda: work)
    monkeypatch.setattr(MainWindow, "_refresh_account", lambda self: None)
    monkeypatch.setattr(MainWindow, "_restore_window_state", lambda self: False)
    monkeypatch.setattr(MainWindow, "_save_window_state", lambda self: None)
    service = LexoService(Settings(ocr_language="my"), PyMuPdfToolkit())
    monkeypatch.setattr(LexoService, "create", lambda: service)
    source = make_pdf(tmp_path / "book.pdf", 3)
    project = Project.create(source.name, "pdf")
    checkpoint = service.ocr_checkpoint(
        source, project.database, provider="google", lang="en", force_ocr=True
    )
    project.save([(source, source.name)], 3, 0, ocr_key=checkpoint.key, saved=True)
    active = service.ocr_checkpoint(source, project.database, provider="google", force_ocr=True)
    active.save_pages([PageText(index, f"Page {index}", TextKind.SCANNED) for index in range(2)])
    active.save_reviews({0: "Page 0", 1: "Page 1"})

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        window.empty_import_panel.projects_button.click()
        projects = window.projects_panel
        assert window.document is None
        assert projects.project_list.topLevelItem(0).text(2) == "2 of 3"
        assert projects.project_list.topLevelItem(0).text(3) == "2 of 3"
        projects.open_project_button.click()
        wait_for_open(window)
        assert window.review_progress_label.text() == "2 / 3 reviewed"
    finally:
        window.close()
    assert app is not None


def test_reopen_restores_ocr_and_corrections(
    make_pdf: Callable[[Path, int], Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication, QPushButton, QScrollArea, Qt, QTimer

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo.domain.models import OcrResult, PageText, TextKind
    from lexo.gui.window.proofreading import FindReplaceDialog
    from lexo.gui.window.shell import MainWindow
    from lexo.infra.projects import ProjectProgress

    monkeypatch.setattr("lexo.infra.paths.data_dir", lambda: tmp_path)
    monkeypatch.setattr("lexo.infra.paths.new_session_tmpdir", lambda: tmp_path / "working")
    monkeypatch.setattr(MainWindow, "_refresh_account", lambda self: None)
    monkeypatch.setattr(MainWindow, "_restore_window_state", lambda self: False)
    monkeypatch.setattr(MainWindow, "_save_window_state", lambda self: None)
    app = QApplication.instance() or QApplication([])
    (tmp_path / "working").mkdir()
    source = make_pdf(tmp_path / "book.pdf", 6)
    window = MainWindow()
    try:
        load_and_wait(window, [source], "pdf")
        run_tab = window.tune.tabs.currentWidget()
        assert window.tune.tabs.tabText(window.tune.tabs.currentIndex()) == "Run"
        assert run_tab.layout().itemAt(0).widget() is window.run_pages_group
        odd = next(
            btn for btn in window.run_pages_group.findChildren(QPushButton) if btn.text() == "Odd"
        )
        odd.click()
        assert sorted(item.row() for item in window.pages.selectedIndexes()) == [0, 2, 4]
        window.pages_field.setText("2-3,5")
        assert sorted(item.row() for item in window.pages.selectedIndexes()) == [1, 2, 4]
        window.pages_field.clear()
        assert window.project is None and window.ocr_checkpoint is None
        assert window._ensure_project()
        assert not window.project.saved
        window.ocr_checkpoint.save_pages(
            [PageText(index, f"Raw OCR {index}", TextKind.SCANNED) for index in range(5)]
        )
        window._restore_ocr_checkpoint()
        window.show_page(0)
        assert window.review_progress_label.text() == "0 / 6 reviewed"
        preview_pane = window.work_surface.widget(0)
        normal_split = window.work_surface.saveState()
        window.expand_proofreading_button.click()
        assert preview_pane.isHidden()
        assert window.expand_proofreading_button.accessibleName() == "Restore side-by-side view"
        assert window.text.toPlainText() == "Raw OCR 0"
        window.expand_proofreading_button.click()
        assert not preview_pane.isHidden()
        assert window.work_surface.saveState() == normal_split
        window.text.setPlainText("Proofread text")
        assert window.review_next_button.text() == "Review && next"
        window.review_next_button.click()
        assert window.current == 1
        assert window.review_progress_bar.value() == 1
        window.pages.setCurrentRow(0)
        assert window.review_status.text() == "Reviewed"
        assert window.review_status.property("tone") == "reviewed"
        assert window.review_next_button.text() == "Next unreviewed"
        window.close_document()
        load_and_wait(window, [source], "pdf")

        assert window.ocr_mode_btn.isChecked()
        assert window.text.toPlainText() == "Proofread text"
        assert window.assembled_doc().pages[0].text == "Proofread text"
        assert window.ocr_checkpoint.pages()[0].text == "Raw OCR 0"
        assert 0 in window.reviewed

        reordered = tmp_path / "reordered.pdf"
        order = [1, 0, 2, 3, 4, 5]
        window.document.reorder(order)
        window._remap_page_state(order)
        window._advance_ocr_checkpoint(order)
        monkeypatch.setattr(
            "lexo.gui.window.io.QFileDialog",
            SimpleNamespace(getSaveFileName=lambda *args: (str(reordered), "")),
        )
        window.save_as_act.trigger()
        assert window.document.source == source
        assert not window.document.dirty
        load_and_wait(window, [reordered], "pdf")
        window.show_page(1)
        assert window.text.toPlainText() == "Proofread text"
        assert window.assembled_doc().pages[1].text == "Proofread text"

        assert window.project is not None and not window.project.saved
        window.save_act.trigger()
        assert window.project.saved
        project_directory = window.project.directory
        assert replace(window.project, ocr_key=None).progress(window.service.settings) == (
            ProjectProgress(5, 1)
        )
        window.close_document()
        reordered.unlink()
        home = window.empty_import_panel
        assert home.findChild(QScrollArea, "ImportScroll").verticalScrollBarPolicy() == (
            Qt.ScrollBarAlwaysOff
        )
        home.projects_button.click()
        projects = window.projects_panel
        assert window.central_stack.currentWidget() is projects
        assert projects.project_list.topLevelItemCount() == 1
        assert projects.project_list.topLevelItem(0).text(2) == "5 of 6"
        assert projects.project_list.topLevelItem(0).text(3) == "1 of 6"
        opened_folders = []
        monkeypatch.setattr(
            "lexo.gui.window.projects.QDesktopServices",
            SimpleNamespace(openUrl=lambda url: opened_folders.append(url.toLocalFile()) or True),
        )
        projects.open_folder_button.click()
        assert [Path(folder) for folder in opened_folders] == [project_directory]
        projects.open_project_button.click()
        wait_for_open(window)
        assert window.current == 1
        assert window.text.toPlainText() == "Proofread text"
        assert window.ocr_checkpoint.path == window.project.database
        assert len(window.assembled_doc().pages) == 5
        assert window.assembled_doc().pages[1].text == "Proofread text"
        assert window.reviewed == {1: "Proofread text"}
        assert window.original_ocr[1] == "Raw OCR 0"
        document = window.document
        assert window.projects_menu.menuAction() in window.menuBar().actions()
        assert window.projects_act in window.projects_menu.actions()
        window.projects_act.trigger()
        assert window.central_stack.currentWidget() is projects
        assert projects.back_button.text() == "Back to Document"
        assert window.pages_dock.isHidden() and window.tune_dock.isHidden()
        projects.back_button.click()
        assert window.central_stack.currentWidget() is window.work_surface
        assert window.document is document
        assert window.current == 1

        for index in (0, 2):
            window.pages.setCurrentRow(index)
            window.mark_reviewed_act.trigger()
        window.show_projects()
        assert projects.project_list.topLevelItem(0).text(3) == "3 of 6"
        projects.back_button.click()
        preview = []
        preview_errors = []

        def replace_from_preview() -> None:
            dialog = window.findChild(FindReplaceDialog)
            try:
                dialog.query.setText("Raw OCR")
                dialog.replacement.setText("Corrected")
                assert not dialog.replace_match_button.isEnabled()
                assert not dialog.replace_button.isEnabled()
                dialog.preview_button.click()
                preview.append((dialog.summary.text(), dialog.after.toPlainText()))
                dialog.replace_match_button.click()
                assert dialog.isVisible()
                assert dialog.summary.text() == "3 matches on 3 pages"
                assert dialog.match_position.text() == "Match 1 of 3"
                assert dialog.results.currentItem().text(0) == "3"
                assert window.edits[0] == "Corrected 1"
                assert window.effective_text(2) == "Raw OCR 2"
                assert window.reviewed == {1: "Proofread text", 2: "Raw OCR 2"}
                dialog.undo_button.click()
                assert dialog.isVisible()
                assert dialog.summary.text() == "4 matches on 4 pages"
                assert window.effective_text(0) == "Raw OCR 1"
                assert window.reviewed[0] == "Raw OCR 1"
                assert not dialog.undo_button.isEnabled()
                dialog.replace_match_button.click()
                dialog.replace_button.click()
            except Exception as exc:
                preview_errors.append(exc)
                dialog.reject()

        QTimer.singleShot(0, replace_from_preview)
        window.find_replace_act.trigger()
        assert not preview_errors
        assert preview == [("4 matches on 4 pages", "Corrected 1")]
        assert window.edits[0] == "Corrected 1"
        assert window.edits[2] == "Corrected 2"
        assert window.reviewed == {1: "Proofread text"}
        window.show_projects()
        assert projects.project_list.topLevelItem(0).text(3) == "1 of 6"
        projects.back_button.click()
        assert window.undo_replace_act.isEnabled()
        window.undo_replace_act.trigger()
        assert window.effective_text(0) == "Corrected 1"
        assert window.effective_text(2) == "Raw OCR 2"
        reviews = {1: "Proofread text", 2: "Raw OCR 2"}
        assert window.reviewed == reviews
        assert window.ocr_checkpoint.reviews() == reviews
        window.show_projects()
        assert projects.project_list.topLevelItem(0).text(3) == "2 of 6"
        projects.back_button.click()

        async def rerun_page(*_args, **_kwargs) -> OcrResult:
            return OcrResult("Latest OCR")

        monkeypatch.setattr("lexo.infra.auth_google.get_credentials", lambda: None)
        monkeypatch.setattr(
            "lexo.providers.get_provider",
            lambda *_: SimpleNamespace(name="google", ocr_page=rerun_page),
        )
        window.pages_field.setText("1-2")
        window.reprocess_ocr.setChecked(True)
        window.run_act.trigger()
        assert window.worker.wait(5000)
        app.processEvents()
        assert window.worker is None
        assert window.original_ocr[0] == "Raw OCR 1"
        assert window.page_texts[0] == "Latest OCR"
        assert window.page_texts[2] == "Raw OCR 2"
        assert window.effective_text(0) == "Corrected 1"
        assert window.reviewed == reviews
        saved_project = window.project
        window.close_document()
        window.open_project(saved_project)
        wait_for_open(window)
        assert window.effective_text(0) == "Corrected 1"
        assert window.page_texts[0] == "Latest OCR"
        assert window.original_ocr[0] == "Raw OCR 1"
        assert window.reviewed == reviews
        assert not window.undo_replace_act.isEnabled()
    finally:
        window.close()
    assert app is not None


def test_unsaved_project_reopens_and_deletes(
    make_pdf: Callable[[Path, int], Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication, QMessageBox

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    import shutil

    from lexo.domain.models import PageText, TextKind
    from lexo.gui.window.shell import MainWindow
    from lexo.infra.projects import list_projects

    monkeypatch.setattr("lexo.infra.paths.data_dir", lambda: tmp_path)
    work = tmp_path / "working"
    work.mkdir()
    monkeypatch.setattr("lexo.infra.paths.new_session_tmpdir", lambda: work)
    monkeypatch.setattr(MainWindow, "_refresh_account", lambda self: None)
    monkeypatch.setattr(MainWindow, "_restore_window_state", lambda self: False)
    monkeypatch.setattr(MainWindow, "_save_window_state", lambda self: None)
    monkeypatch.setattr(MainWindow, "_confirm_delete_project", lambda self, project: True)
    notices: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: notices.append(args[2]))
    trashed: list[Path] = []
    monkeypatch.setattr(
        "lexo.gui.window.io.QFile",
        SimpleNamespace(
            moveToTrash=lambda path: trashed.append(Path(path)) or shutil.rmtree(path) or True
        ),
    )
    source = make_pdf(tmp_path / "book.pdf", 2)

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        load_and_wait(window, [source], "pdf")
        assert window.project is None and window.ocr_checkpoint is None
        window.text.setPlainText("Typed text")
        window.mark_reviewed_act.trigger()
        assert window.project is not None and not window.project.saved
        directory = window.project.directory
        window.ocr_checkpoint.save_pages([PageText(1, "OCR text", TextKind.SCANNED)])
        window.close_document()

        load_and_wait(window, [source], "pdf")
        assert window.project is not None and window.project.directory == directory
        assert window.document.source == source
        window.show_page(1)
        assert window.text.toPlainText() == "OCR text"

        window.show_projects()
        projects = window.projects_panel
        assert projects.project_list.topLevelItemCount() == 1
        assert projects.project_list.topLevelItem(0).text(1) == "Unsaved"
        projects.delete_button.click()
        assert notices and trashed == []
        projects.back_button.click()
        window.close_document()

        window.show_projects()
        projects.delete_button.click()
        assert trashed == [directory]
        assert list_projects() == []
        assert projects.project_list.isHidden()
    finally:
        window.close()
    assert app is not None
