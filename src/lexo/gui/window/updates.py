"""Desktop update checks and start-screen notifications."""

from __future__ import annotations

from time import time

from lexo.gui.dialogs import show_error
from lexo.gui.qt import QDesktopServices, QMessageBox, QThread, QTimer, QUrl
from lexo.update import (
    UpdateCheckError,
    UpdateStatus,
    check_update_available,
    is_newer_version,
    release_url,
)

_CHECK_INTERVAL = 24 * 60 * 60


class UpdateCheckWorker(QThread):
    def __init__(self) -> None:
        super().__init__()
        self.result: UpdateStatus | None = None
        self.error = ""

    def run(self) -> None:
        try:
            self.result = check_update_available()
        except UpdateCheckError as exc:
            self.error = str(exc)


class UpdateMixin:
    def _initialize_update_checks(self) -> None:
        self._update_worker: UpdateCheckWorker | None = None
        self._manual_update_check = False
        self._startup_update_timer = QTimer(self)
        self._startup_update_timer.setSingleShot(True)
        self._startup_update_timer.timeout.connect(self._maybe_check_for_updates)
        enabled = self._settings().value("updates/automatic", True, type=bool)
        self.auto_update_act.setChecked(enabled)
        self.auto_update_act.toggled.connect(self._set_automatic_updates)
        self.empty_import_panel.view_update_requested.connect(self._open_available_update)
        self.empty_import_panel.dismiss_update_requested.connect(self._dismiss_update)
        self._refresh_update_notice()
        if enabled:
            self._startup_update_timer.start(0)

    def _set_automatic_updates(self, enabled: bool) -> None:
        self._settings().setValue("updates/automatic", enabled)
        self._refresh_update_notice()
        self.notify(f"Automatic update checks are {'on' if enabled else 'off'}")
        if enabled:
            self._maybe_check_for_updates()

    def _maybe_check_for_updates(self) -> None:
        if not self.auto_update_act.isChecked():
            return
        last_check = self._settings().value("updates/last_check", 0, type=int)
        elapsed = int(time()) - last_check
        if last_check and 0 <= elapsed < _CHECK_INTERVAL:
            return
        self._start_update_check()

    def check_for_updates(self) -> None:
        self._manual_update_check = True
        self.notify("Checking PyPI for updates…")
        self._start_update_check()

    def _start_update_check(self) -> None:
        if self._update_worker is not None:
            return
        settings = self._settings()
        settings.setValue("updates/last_check", int(time()))
        settings.sync()
        self._update_worker = UpdateCheckWorker()
        self._update_worker.finished.connect(self._finish_update_check)
        self._update_worker.start()

    def _finish_update_check(self) -> None:
        worker = self._update_worker
        if worker is None:
            return
        result, error = worker.result, worker.error
        worker.wait()
        worker.deleteLater()
        self._update_worker = None
        manual = self._manual_update_check
        self._manual_update_check = False
        if result is None:
            if manual:
                self.status.showMessage("Update check failed")
                show_error(
                    self,
                    "Couldn't check for updates",
                    "LEXO couldn't check for updates. Check your internet connection and try "
                    "again.",
                    error,
                )
            return
        latest = result.latest_version if result.update_available else ""
        self._settings().setValue("updates/available_version", latest)
        self._refresh_update_notice()
        if manual:
            self._show_update_result(result)

    def _show_update_result(self, result: UpdateStatus) -> None:
        if not result.update_available:
            self.status.showMessage("LEXO is up to date")
            QMessageBox.information(
                self,
                "LEXO is up to date",
                f"You are running the latest version ({result.current_version}).",
            )
            return
        self.status.showMessage(f"Update available: LEXO {result.latest_version}")
        box = QMessageBox(self)
        box.setWindowTitle("Update available")
        box.setText(f"LEXO {result.latest_version} is available.")
        box.setInformativeText(f"You're using LEXO {result.current_version}.")
        view_update = box.addButton("See What's New", QMessageBox.ActionRole)
        box.addButton("Not Now", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == view_update:
            QDesktopServices.openUrl(QUrl(release_url(result.latest_version)))

    def _available_update(self) -> str:
        version = self._settings().value("updates/available_version", "", type=str)
        return version if is_newer_version(version) else ""

    def _refresh_update_notice(self) -> None:
        version = self._available_update() if self.auto_update_act.isChecked() else ""
        dismissed = self._settings().value("updates/dismissed_versions", [], type=list)
        self.empty_import_panel.set_available_update("" if version in dismissed else version)

    def _open_available_update(self) -> None:
        if version := self._available_update():
            QDesktopServices.openUrl(QUrl(release_url(version)))

    def _dismiss_update(self) -> None:
        if version := self._available_update():
            settings = self._settings()
            dismissed = settings.value("updates/dismissed_versions", [], type=list)
            if version not in dismissed:
                settings.setValue("updates/dismissed_versions", [*dismissed, version])
        self._refresh_update_notice()

    def _stop_update_checks(self) -> None:
        self._startup_update_timer.stop()
        if self._update_worker is not None:
            self._update_worker.blockSignals(True)
            self._update_worker.wait()
            self._update_worker.deleteLater()
            self._update_worker = None
