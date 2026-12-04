import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest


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


def test_reopen_restores_ocr_and_corrections(
    make_pdf: Callable[[Path, int], Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from lexo.gui.qt import QT_AVAILABLE, QApplication, QScrollArea, Qt

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is unavailable in this environment")

    from lexo.domain.models import PageText, TextKind
    from lexo.gui.window.shell import MainWindow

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
        window.load_document([source], "pdf")
        window.ocr_checkpoint.save_pages(
            [PageText(index, f"Raw OCR {index}", TextKind.SCANNED) for index in range(5)]
        )
        window._restore_ocr_checkpoint()
        window.show_page(0)
        window.text.setPlainText("Proofread text")
        window.close_document()
        window.load_document([source], "pdf")

        assert window.ocr_mode_btn.isChecked()
        assert window.text.toPlainText() == "Proofread text"
        assert window.assembled_doc().pages[0].text == "Proofread text"
        assert window.ocr_checkpoint.pages()[0].text == "Raw OCR 0"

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
        assert window.document.dirty
        window.load_document([reordered], "pdf")
        window.show_page(1)
        assert window.text.toPlainText() == "Proofread text"
        assert window.assembled_doc().pages[1].text == "Proofread text"

        window.save_act.trigger()
        assert window.project is not None
        project_directory = window.project.directory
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
        assert projects.project_list.topLevelItem(0).text(1) == "6"
        opened_folders = []
        monkeypatch.setattr(
            "lexo.gui.window.projects.QDesktopServices",
            SimpleNamespace(openUrl=lambda url: opened_folders.append(url.toLocalFile()) or True),
        )
        projects.open_folder_button.click()
        assert [Path(folder) for folder in opened_folders] == [project_directory]
        projects.open_project_button.click()
        assert window.current == 1
        assert window.text.toPlainText() == "Proofread text"
        assert window.ocr_checkpoint.path == window.project.database
        assert len(window.assembled_doc().pages) == 5
        assert window.assembled_doc().pages[1].text == "Proofread text"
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
    finally:
        window.close()
    assert app is not None
