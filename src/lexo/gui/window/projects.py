"""The desktop library for saved projects."""

from __future__ import annotations

from datetime import datetime

from lexo.gui.icons import material_icon
from lexo.gui.qt import (
    QDesktopServices,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSize,
    Qt,
    QTreeWidget,
    QTreeWidgetItem,
    QUrl,
    QVBoxLayout,
    QWidget,
    Signal,
)
from lexo.gui.resources import myanmar_font_family
from lexo.infra.projects import Project, ProjectProgress


class ProjectsPanel(QWidget):
    CONTROL_HEIGHT = 40
    MAX_CONTENT_WIDTH = 1120

    project_opened = Signal(object)
    project_delete_requested = Signal(object)
    back_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ProjectsPanel")
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        self.heading = QHBoxLayout()
        self.heading.setSpacing(12)
        self.navigation = QHBoxLayout()
        self.navigation.setSpacing(12)
        self.back_button = QPushButton("Back to Start")
        self.back_button.setIcon(material_icon("chevron_left"))
        self.back_button.clicked.connect(self.back_requested.emit)
        self.navigation.addWidget(self.back_button)
        title = QLabel("Projects")
        title.setObjectName("ProjectsTitle")
        self.navigation.addWidget(title)
        self.navigation.addStretch()
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        self.actions.addStretch()
        self.delete_button = QPushButton("Delete")
        self.delete_button.setObjectName("DangerButton")
        self.delete_button.setIcon(material_icon("delete", color="#ffb9b9"))
        self.delete_button.setToolTip("Delete the selected project")
        self.delete_button.clicked.connect(self._delete_selected)
        self.actions.addWidget(self.delete_button)
        self.open_folder_button = QPushButton("Show in Folder")
        self.open_folder_button.clicked.connect(self._show_folder)
        self.actions.addWidget(self.open_folder_button)
        self.open_project_button = QPushButton("Open Project")
        self.open_project_button.setObjectName("OpenProjectButton")
        self.open_project_button.clicked.connect(self._open_selected)
        self.actions.addWidget(self.open_project_button)
        self.heading.addLayout(self.navigation, 1)
        self.heading.addLayout(self.actions)
        for button in (
            self.back_button,
            self.delete_button,
            self.open_folder_button,
            self.open_project_button,
        ):
            button.setFixedHeight(self.CONTROL_HEIGHT)
        layout.addLayout(self.heading)

        hint = QLabel(
            "LEXO creates an unsaved project when you start OCR or proofreading, so you can "
            "pick up where you left off. Choose File → Save Project to keep it."
        )
        hint.setObjectName("ProjectsHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.project_list = QTreeWidget()
        self.project_list.setObjectName("ProjectsList")
        self.project_list.setAccessibleName("Projects")
        self.project_list.setRootIsDecorated(False)
        self.project_list.setAlternatingRowColors(True)
        self.project_list.setUniformRowHeights(True)
        self.project_list.setHeaderLabels(
            ["Project", "Status", "OCR done", "Reviewed", "Last updated"]
        )
        for column in (1, 2, 3):
            self.project_list.headerItem().setTextAlignment(column, Qt.AlignCenter)
        self.project_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header = self.project_list.header()
        header.setFixedHeight(self.CONTROL_HEIGHT)
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2, 3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        if family := myanmar_font_family():
            font = self.project_list.font()
            font.setFamilies([font.family(), family])
            self.project_list.setFont(font)
        self.project_list.itemActivated.connect(self._open_item)
        self.project_list.currentItemChanged.connect(self._update_actions)
        layout.addWidget(self.project_list, 1)

        self.empty = QLabel("No projects yet. Open a document and run OCR to start one.")
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty, 1, Qt.AlignTop)
        self.set_projects([])

    def resizeEvent(self, event: object) -> None:
        horizontal = max(24, (self.width() - self.MAX_CONTENT_WIDTH) // 2)
        self.layout().setContentsMargins(horizontal, 24, horizontal, 24)
        header_width = self.width() - 2 * horizontal
        required = (
            self.navigation.minimumSize().width()
            + self.actions.minimumSize().width()
            + self.heading.spacing()
        )
        direction = QHBoxLayout.LeftToRight if header_width >= required else QHBoxLayout.TopToBottom
        self.heading.setDirection(direction)
        super().resizeEvent(event)

    def set_projects(self, projects: list[tuple[Project, ProjectProgress | None]]) -> None:
        selected = self._selected()
        self.project_list.clear()
        for project, progress in projects:
            saved = datetime.fromtimestamp(project.last_saved).strftime("%d %b %Y, %H:%M")
            total = project.page_count
            done, reviewed = (
                (f"{progress.ocr_done} of {total}", f"{progress.reviewed} of {total}")
                if progress is not None
                else ("Unavailable", "Unavailable")
            )
            status = "Saved" if project.saved else "Unsaved"
            item = QTreeWidgetItem([project.name, status, done, reviewed, saved])
            item.setSizeHint(0, QSize(0, self.CONTROL_HEIGHT))
            for column in (1, 2, 3):
                item.setTextAlignment(column, Qt.AlignCenter)
            item.setToolTip(0, project.name)
            item.setData(0, Qt.UserRole, project)
            self.project_list.addTopLevelItem(item)
            if selected and selected.directory == project.directory:
                self.project_list.setCurrentItem(item)
        self.project_list.setVisible(bool(projects))
        self.empty.setVisible(not projects)
        if projects and self.project_list.currentItem() is None:
            self.project_list.setCurrentItem(self.project_list.topLevelItem(0))
        self._update_actions()

    def _selected(self) -> Project | None:
        item = self.project_list.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def _update_actions(self) -> None:
        project = self._selected()
        self.open_project_button.setEnabled(project is not None)
        self.delete_button.setEnabled(project is not None)
        self.open_folder_button.setEnabled(project is not None)
        self.open_folder_button.setToolTip(str(project.directory) if project else "")

    def _delete_selected(self) -> None:
        project = self._selected()
        if project is not None:
            self.project_delete_requested.emit(project)

    def _show_folder(self) -> None:
        project = self._selected()
        if project is not None:
            directory = project.directory
            url = QUrl.fromLocalFile(str(directory))
            if not directory.is_dir() or not QDesktopServices.openUrl(url):
                QMessageBox.warning(
                    self,
                    "Couldn't open folder",
                    f"LEXO couldn't open this project's folder:\n{directory}",
                )

    def _open_selected(self) -> None:
        item = self.project_list.currentItem()
        if item is not None:
            self._open_item(item)

    def _open_item(self, item: QTreeWidgetItem) -> None:
        self.project_opened.emit(item.data(0, Qt.UserRole))
