"""Message boxes whose buttons name the action, for readers who aren't technical."""

from __future__ import annotations

from lexo.gui.qt import QMessageBox, QWidget


def confirm(
    parent: QWidget,
    title: str,
    question: str,
    detail: str,
    *,
    accept: str,
    reject: str,
    destructive: bool = False,
) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning if destructive else QMessageBox.Question)
    box.setWindowTitle(title)
    box.setText(question)
    if detail:
        box.setInformativeText(detail)
    accept_button = box.addButton(
        accept, QMessageBox.DestructiveRole if destructive else QMessageBox.AcceptRole
    )
    reject_button = box.addButton(reject, QMessageBox.RejectRole)
    if destructive:
        accept_button.setObjectName("DangerButton")
    box.setDefaultButton(reject_button if destructive else accept_button)
    box.setEscapeButton(reject_button)
    box.exec()
    return box.clickedButton() is accept_button


def show_error(parent: QWidget, title: str, message: str, error: object = None) -> None:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Critical)
    box.setWindowTitle(title)
    box.setText(message)
    if error is not None and str(error):
        box.setDetailedText(str(error))
    box.exec()
