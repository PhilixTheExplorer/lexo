"""The start screen for importing a document or resuming a saved project."""

from __future__ import annotations

from lexo.gui.qt import (
    QAction,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSize,
    QSizePolicy,
    Qt,
    QVBoxLayout,
    QWidget,
    Signal,
)
from lexo.gui.resources import logo_pixmap

COLUMN_WIDTH = 560


class WelcomePanel(QWidget):
    view_update_requested = Signal()
    dismiss_update_requested = Signal()

    def __init__(
        self,
        open_action: QAction,
        open_set_action: QAction,
        batch_action: QAction,
        projects_action: QAction,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ImportPanel")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setObjectName("ImportScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content = QWidget()
        content.setObjectName("ImportContent")
        scroll.setWidget(content)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(32, 36, 32, 32)
        layout.setSpacing(0)
        layout.addStretch(1)

        # Above the buttons: who/what the app is.
        welcome_group = QWidget()
        welcome_group.setFixedWidth(COLUMN_WIDTH)
        welcome_layout = QVBoxLayout(welcome_group)
        welcome_layout.setContentsMargins(0, 0, 0, 0)
        welcome_layout.setSpacing(8)

        logo = QLabel()
        logo.setAlignment(Qt.AlignCenter)
        pixmap = logo_pixmap()
        if not pixmap.isNull():
            logo.setPixmap(pixmap.scaled(72, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        title = QLabel("Welcome to Lexo")
        title.setObjectName("WelcomeTitle")
        title.setAlignment(Qt.AlignCenter)
        acronym = QLabel(
            "<span style='color:#9aa7b4;'><b>L</b>ocal <b>EX</b>traction and <b>O</b>CR</span>"
        )
        acronym.setObjectName("WelcomeAcronym")
        acronym.setTextFormat(Qt.RichText)
        acronym.setAlignment(Qt.AlignCenter)
        about = QLabel(
            "Burmese-first, with free high-accuracy OCR through your own Google account."
        )
        about.setObjectName("WelcomeBody")
        about.setAlignment(Qt.AlignCenter)
        about.setWordWrap(True)
        about.setFixedWidth(COLUMN_WIDTH)
        about.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Minimum)
        for widget in (logo, title, acronym, about):
            welcome_layout.addWidget(widget, 0, Qt.AlignCenter)
        layout.addWidget(welcome_group, 0, Qt.AlignCenter)
        layout.addSpacing(28)

        actions_group = QWidget()
        actions_group.setObjectName("WelcomeActions")
        actions_group.setFixedWidth(420)
        actions_layout = QGridLayout(actions_group)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(10)
        actions_layout.setColumnStretch(0, 1)
        actions_layout.setColumnStretch(1, 1)

        import_button = QPushButton("Import PDF or Image")
        import_button.setObjectName("PrimaryButton")
        import_button.setIcon(open_action.icon())
        import_button.setToolTip("Open a single PDF or image")
        import_button.clicked.connect(open_action.trigger)
        image_set_button = QPushButton("Select Image Set")
        image_set_button.setObjectName("SecondaryButton")
        image_set_button.setIcon(open_set_action.icon())
        image_set_button.setToolTip("Open several images as one multi-page document")
        image_set_button.clicked.connect(open_set_action.trigger)
        batch_button = QPushButton("Batch OCR PDFs")
        batch_button.setObjectName("SecondaryButton")
        batch_button.setIcon(batch_action.icon())
        batch_button.setToolTip("OCR multiple PDFs into separate TXT files")
        batch_button.clicked.connect(batch_action.trigger)
        self.projects_button = QPushButton("Projects")
        self.projects_button.setObjectName("SecondaryButton")
        self.projects_button.setIcon(projects_action.icon())
        self.projects_button.clicked.connect(projects_action.trigger)
        projects_action.changed.connect(
            lambda: self.projects_button.setEnabled(projects_action.isEnabled())
        )
        buttons = (import_button, image_set_button, batch_button, self.projects_button)
        for index, button in enumerate(buttons):
            button.setIconSize(QSize(18, 18))
            button.setFixedHeight(44)
            actions_layout.addWidget(button, index // 2, index % 2)
        layout.addWidget(actions_group, 0, Qt.AlignCenter)

        self.update_notice = QWidget()
        self.update_notice.setFixedWidth(actions_group.width())
        notice_layout = QVBoxLayout(self.update_notice)
        notice_layout.setContentsMargins(0, 12, 0, 0)
        notice = QWidget()
        notice.setObjectName("WelcomeUpdate")
        notice_row = QHBoxLayout(notice)
        notice_row.setContentsMargins(10, 6, 8, 6)
        notice_row.setSpacing(6)
        self.update_text = QLabel()
        self.update_text.setTextFormat(Qt.PlainText)
        self.update_text.setWordWrap(True)
        notice_row.addWidget(self.update_text, 1)
        self.view_update_button = QPushButton("View update")
        self.view_update_button.clicked.connect(self.view_update_requested.emit)
        notice_row.addWidget(self.view_update_button)
        self.dismiss_update_button = QPushButton("Dismiss")
        self.dismiss_update_button.clicked.connect(self.dismiss_update_requested.emit)
        notice_row.addWidget(self.dismiss_update_button)
        notice_layout.addWidget(notice)
        self.update_notice.hide()
        layout.addWidget(self.update_notice, 0, Qt.AlignCenter)

        # Below the buttons: how the workflow runs.
        layout.addSpacing(30)
        steps = QLabel(
            "<div align='left'><b>How it works</b></div>"
            "<table cellspacing='0' cellpadding='3'>"
            "<tr><td valign='top'>1.</td><td>Open a PDF, image, or image set</td></tr>"
            "<tr><td valign='top'>2.</td><td>Tune pages: rotate, crop, split, or reorder</td></tr>"
            "<tr><td valign='top'>3.</td>"
            "<td>Extract the text layer, or run Google Docs OCR on scans</td></tr>"
            "<tr><td valign='top'>4.</td>"
            "<td>Proofread, then export to text, Markdown, or JSONL</td></tr>"
            "</table>"
        )
        steps.setObjectName("WelcomeSteps")
        steps.setTextFormat(Qt.RichText)
        steps.setAlignment(Qt.AlignCenter)
        steps.setWordWrap(True)
        steps.setFixedWidth(COLUMN_WIDTH)
        setup = QLabel(
            "Google Docs OCR is free but needs a one-time setup: place a "
            "<b>credentials.json</b> from Google Cloud in your config folder, then "
            "sign in under the Account menu. See the README for the full steps. "
            "Text-layer extraction needs no setup and no account."
        )
        setup.setObjectName("WelcomeSetup")
        setup.setTextFormat(Qt.RichText)
        setup.setAlignment(Qt.AlignLeft)
        setup.setWordWrap(True)
        setup.setFixedWidth(COLUMN_WIDTH)
        layout.addWidget(steps, 0, Qt.AlignCenter)
        layout.addSpacing(12)
        layout.addWidget(setup, 0, Qt.AlignCenter)
        layout.addStretch(1)

    def set_available_update(self, version: str) -> None:
        self.update_text.setText(f"Lexo {version} is available" if version else "")
        self.update_notice.setVisible(bool(version))
