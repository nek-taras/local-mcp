"""Searchable client grants. Filtering never changes the underlying selection."""

from html import escape

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QLineEdit,
    QListView,
    QStackedWidget,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .design import CENTER, box, button, pix, text

Role = Qt.ItemDataRole
Check = Qt.CheckState


class GrantModel(QAbstractListModel):
    def __init__(self, names, granted, parent, descriptions):
        super().__init__(parent)
        self.names = sorted(names)
        self.descriptions = descriptions or {}
        self.selected = set(granted).intersection(self.names)
        self.visible = self.names

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def data(self, index, role=Role.DisplayRole):
        if not index.isValid():
            return None
        name = self.visible[index.row()]
        if role == Role.ToolTipRole and name in self.descriptions:
            return (
                "<qt>" + escape(self.descriptions[name]).replace("\n", "<br>") + "</qt>"
            )
        if role == Role.DisplayRole:
            return name
        if role == Role.CheckStateRole:
            return Check.Checked if name in self.selected else Check.Unchecked
        return None

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsUserCheckable

    def setData(self, index, value, role=Role.EditRole):
        if role != Role.CheckStateRole or not index.isValid():
            return False
        name = self.visible[index.row()]
        if Check(value) == Check.Checked:
            self.selected.add(name)
        else:
            self.selected.discard(name)
        self.dataChanged.emit(index, index, [Role.CheckStateRole])
        return True

    def filter(self, query, selected_only):
        words = query.casefold().split()
        self.beginResetModel()
        self.visible = [
            name
            for name in self.names
            if (not selected_only or name in self.selected)
            and all(
                word in name or word in self.descriptions.get(name, "").casefold()
                for word in words
            )
        ]
        self.endResetModel()


class RowToggle(QStyledItemDelegate):
    """Allow clicking anywhere on the row and retain the standard Space shortcut."""

    def editorEvent(self, event, model, option, index):
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            checked = index.data(Role.CheckStateRole) == Check.Checked
            return model.setData(
                index,
                Check.Unchecked if checked else Check.Checked,
                Role.CheckStateRole,
            )
        return super().editorEvent(event, model, option, index)


class ToolPicker(QWidget):
    def __init__(self, tools, granted, descriptions=None):
        super().__init__()
        self.model = GrantModel(tools, granted, self, descriptions)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        header, row = box(True)
        row.addWidget(text("Tool permissions", "strong"))
        row.addStretch()
        self.count = text("", "small")
        row.addWidget(self.count)
        layout.addWidget(header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search tools by name or description")
        self.search.setAccessibleName("Search tools")
        self.search.setClearButtonEnabled(True)
        self.search.installEventFilter(self)
        self.search.addAction(
            QIcon(pix("search", 17)), QLineEdit.ActionPosition.LeadingPosition
        )
        layout.addWidget(self.search)
        bar, row = box(True, gap=6)
        self.only = QCheckBox("Selected only")
        row.addWidget(self.only)
        row.addStretch()
        self.select = button("", lambda: self.bulk(True), "bulk")
        self.clear = button("", lambda: self.bulk(False), "bulk")
        row.addWidget(self.select)
        row.addWidget(self.clear)
        layout.addWidget(bar)

        self.stack = QStackedWidget()
        self.stack.setObjectName("panel")
        self.stack.setContentsMargins(4, 4, 4, 4)
        self.list = QListView()
        self.list.setAccessibleName("Tool permissions")
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setModel(self.model)
        self.list.setItemDelegate(RowToggle(self.list))
        self.stack.addWidget(self.list)
        self.empty = text("", "muted")
        self.empty.setAlignment(CENTER)
        self.stack.addWidget(self.empty)
        self.stack.setMinimumHeight(82)
        self.stack.setMaximumHeight(340)
        layout.addWidget(self.stack, 1)
        self.search.textChanged.connect(self.refresh)
        self.only.toggled.connect(self.refresh)
        self.model.dataChanged.connect(self.changed)
        self.refresh()

    def eventFilter(self, watched, event):
        if (
            watched is self.search
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down)
        ):
            if self.model.visible:
                self.list.setFocus()
                self.list.setCurrentIndex(self.model.index(0))
            return True
        return super().eventFilter(watched, event)

    def grants(self):
        return sorted(self.model.selected)

    def bulk(self, enabled):
        if enabled:
            self.model.selected.update(self.model.visible)
        else:
            self.model.selected.difference_update(self.model.visible)
        self.refresh()

    def changed(self, index):
        if self.only.isChecked():
            row = index.row()
            self.refresh()
            self.list.setCurrentIndex(
                self.model.index(min(row, self.model.rowCount() - 1))
            )
        else:
            self.summary()

    def refresh(self):
        query = self.search.text().strip()
        self.model.filter(query, self.only.isChecked())
        if not self.model.names:
            message = "No tools available"
        elif not query:
            message = "No tools selected"
        elif self.only.isChecked():
            message = "No selected tools match your search"
        else:
            message = "No tools match your search"
        self.empty.setText(message)
        self.stack.setCurrentIndex(0 if self.model.visible else 1)
        self.summary()

    def summary(self):
        model = self.model
        count = len(model.visible)
        checked = len(model.selected.intersection(model.visible))
        self.count.setText(f"{len(model.selected)} of {len(model.names)} selected")
        filtered = bool(self.search.text().strip())
        self.select.setVisible(not self.only.isChecked())
        matches = "1 match" if count == 1 else f"{count} matches"
        self.select.setText(f"Select {matches}" if filtered else "Select all")
        self.clear.setText("Clear matches" if filtered else "Clear all")
        self.select.setEnabled(count > checked)
        self.clear.setEnabled(checked > 0)
