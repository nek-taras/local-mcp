"""Searchable client grants. Filtering never changes the underlying selection."""

from dataclasses import dataclass
from html import escape

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QLineEdit,
    QScrollArea,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .design import CENTER, ValueInput, box, button, pix, text
from .vault import Error

Role = Qt.ItemDataRole
Check = Qt.CheckState


def grouped_tools(names, groups):
    """Keep standalone tools separate even when a group has the same name."""
    sections = {}
    for name in sorted(names):
        group = groups.get(name)
        sections.setdefault((group or name, bool(group)), []).append(name)
    for (label, grouped), actions in sorted(sections.items()):
        yield label if grouped else None, actions


def group_title(group):
    return group.replace("_", " ").capitalize()


@dataclass(frozen=True)
class GroupHeader:
    group: str
    actions: list[str]


class GrantModel(QAbstractItemModel):
    grantsChanged = Signal(QModelIndex)

    def __init__(self, names, granted, parent, descriptions, groups):
        super().__init__(parent)
        self.names = sorted(names)
        self.descriptions = descriptions or {}
        self.selected = set(granted).intersection(self.names)
        self.groups = groups or {}
        self.rows = []

    def columnCount(self, parent=QModelIndex()):
        return 1

    def rowCount(self, parent=QModelIndex()):
        if not parent.isValid():
            return len(self.rows)
        if parent.internalId():
            return 0
        item = self.rows[parent.row()]
        return len(item.actions) if isinstance(item, GroupHeader) else 0

    def index(self, row, column=0, parent=QModelIndex()):
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        # Zero identifies top-level rows. Children store their parent's row + 1.
        return self.createIndex(row, column, parent.row() + 1)

    def parent(self, index):
        if not index.internalId():
            return QModelIndex()
        return self.createIndex(index.internalId() - 1, 0, 0)

    def item(self, index):
        if index.internalId():
            return self.rows[index.internalId() - 1].actions[index.row()]
        return self.rows[index.row()]

    def data(self, index, role=Role.DisplayRole):
        if not index.isValid():
            return None
        name = self.item(index)
        if isinstance(name, GroupHeader):
            if role == Role.FontRole:
                font = QFont()
                font.setBold(True)
                return font
            if role == Role.ToolTipRole:
                return "Check to select all matching actions. Expand to choose individually."
            if role in (Role.DisplayRole, Role.CheckStateRole):
                count = len(self.selected.intersection(name.actions))
                total = len(name.actions)
                if role == Role.DisplayRole:
                    hint = "  ·  One folder" if name.group == "filesystem" else ""
                    scope = " matching" if self.filtered else ""
                    return f"{group_title(name.group)}  ·  {count}/{total}{scope}{hint}"
                if count == total:
                    return Check.Checked
                return Check.PartiallyChecked if count else Check.Unchecked
            return None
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
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return super().flags(index) | Qt.ItemFlag.ItemIsUserCheckable

    def setData(self, index, value, role=Role.EditRole):
        if role != Role.CheckStateRole or not index.isValid():
            return False
        item = self.item(index)
        group = isinstance(item, GroupHeader)
        actions = item.actions if group else [item]
        if Check(value) == Check.Checked:
            self.selected.update(actions)
        else:
            self.selected.difference_update(actions)
        self.dataChanged.emit(index, index)
        if group:
            self.dataChanged.emit(
                self.index(0, 0, index), self.index(len(actions) - 1, 0, index)
            )
        elif index.parent().isValid():
            self.dataChanged.emit(index.parent(), index.parent())
        self.grantsChanged.emit(index)
        return True

    def filter(self, query, selected_only):
        words = query.casefold().split()
        self.beginResetModel()
        self.filtered = bool(words or selected_only)
        self.visible = [
            name
            for name in self.names
            if (not selected_only or name in self.selected)
            and all(
                word in name
                or word in self.groups.get(name, "")
                or word in self.descriptions.get(name, "").casefold()
                for word in words
            )
        ]
        self.rows = []
        for group, actions in grouped_tools(self.visible, self.groups):
            if group:
                self.rows.append(GroupHeader(group, actions))
            else:
                self.rows.extend(actions)
        self.endResetModel()


class RowToggle(QStyledItemDelegate):
    """Allow clicking anywhere on the row and retain the standard Space shortcut."""

    def editorEvent(self, event, model, option, index):
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            if model.hasChildren(index):
                style = QStyleOptionViewItem(option)
                self.initStyleOption(style, index)
                rect = option.widget.style().subElementRect(
                    QStyle.SubElement.SE_ItemViewItemCheckIndicator,
                    style,
                    option.widget,
                )
                if not rect.contains(event.position().toPoint()):
                    tree = self.parent()
                    tree.setExpanded(index, not tree.isExpanded(index))
                    return True
            checked = index.data(Role.CheckStateRole) == Check.Checked
            return model.setData(
                index,
                Check.Unchecked if checked else Check.Checked,
                Role.CheckStateRole,
            )
        return super().editorEvent(event, model, option, index)


class ToolPicker(QWidget):
    selectionChanged = Signal()

    def __init__(self, tools, granted, descriptions=None, groups=None):
        super().__init__()
        self.model = GrantModel(tools, granted, self, descriptions, groups)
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
        self.list = QTreeView()
        self.list.setAccessibleName("Tool permissions")
        self.list.setUniformRowHeights(True)
        self.list.setHeaderHidden(True)
        self.list.setExpandsOnDoubleClick(False)
        self.expanded = set()
        self.list.expanded.connect(lambda index: self.remember(index, True))
        self.list.collapsed.connect(lambda index: self.remember(index, False))
        self.list.setSelectionMode(QTreeView.SelectionMode.NoSelection)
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
        self.model.grantsChanged.connect(self.changed)
        self.refresh()

    def eventFilter(self, watched, event):
        if (
            watched is self.search
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down)
        ):
            if self.model.visible:
                self.list.setFocus()
                first = self.model.index(0)
                self.list.setCurrentIndex(
                    self.list.indexBelow(first)
                    if self.list.isExpanded(first)
                    else first
                )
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
        self.selectionChanged.emit()

    def changed(self, index):
        self.selectionChanged.emit()
        if self.only.isChecked():
            row = index.parent().row() if index.parent().isValid() else index.row()
            self.refresh()
            self.list.setCurrentIndex(
                self.model.index(min(row, self.model.rowCount() - 1))
            )
        else:
            self.summary()

    def remember(self, index, expanded):
        if self.model.filtered:
            return
        group = self.model.item(index).group
        if expanded:
            self.expanded.add(group)
        else:
            self.expanded.discard(group)

    def refresh(self):
        query = self.search.text().strip()
        self.model.filter(query, self.only.isChecked())
        for row, item in enumerate(self.model.rows):
            if isinstance(item, GroupHeader) and (
                self.model.filtered or item.group in self.expanded
            ):
                self.list.expand(self.model.index(row))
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


def wrap_identifier(name):
    # Qt only breaks long identifiers at explicit word boundaries.
    return "\u200b".join(name[i : i + 24] for i in range(0, len(name), 24))


class ValuePreview(QWidget):
    """Fetch one variable only while the operator is inspecting its row."""

    def __init__(self, name, fetch, *, template_only=False, available=True):
        super().__init__()
        self.fetch = fetch
        self.name = name
        self.pending = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header, row = box(True)
        row.addWidget(text(wrap_identifier(name), "mono", True), 1)
        self.toggle = button("Show values", self.toggle_values, "bulk")
        self.toggle.setVisible(available)
        row.addWidget(self.toggle)
        layout.addWidget(header)
        self.details, row = box(True)
        self.fields = {}
        for key, label in (
            ("current", "Current client value"),
            ("template", "Global template"),
        ):
            if template_only and key == "current":
                continue
            column, body = box(gap=3)
            body.addWidget(text(label, "small"))
            value = QLineEdit()
            value.setAccessibleName(label + " for " + name)
            value.setReadOnly(True)
            value.setObjectName("preview")
            value.setPlaceholderText("Unset")
            body.addWidget(value)
            row.addWidget(column, 1)
            self.fields[key] = value
        layout.addWidget(self.details)
        self.details.hide()
        self.error = text(
            "Could not load values. Reopen the client and try again.", "error", True
        )
        layout.addWidget(self.error)
        self.error.hide()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear)

    def toggle_values(self):
        if self.details.isVisible():
            self.clear()
            return
        self.error.hide()
        self.toggle.setEnabled(False)
        self.toggle.setText("Loading…")
        self.pending = self.fetch(self.name)
        self.finish()

    def finish(self):
        if self.pending is None:
            return
        if not self.pending.done():
            QTimer.singleShot(40, self, self.finish)
            return
        future, self.pending = self.pending, None
        self.toggle.setEnabled(True)
        try:
            result = future.result()
        except (Error, OSError, EOFError, ValueError):
            self.toggle.setText("Show values")
            self.error.show()
            return
        for key, field in self.fields.items():
            field.setText(result[key] or "")
            field.setCursorPosition(0)
        self.details.show()
        self.toggle.setText("Hide values")
        self.timer.start(30_000)

    def clear(self):
        self.pending = None
        self.timer.stop()
        self.details.hide()
        for field in self.fields.values():
            field.setText("")
        self.toggle.setEnabled(True)
        self.toggle.setText("Show values")

    def hideEvent(self, event):
        self.clear()
        super().hideEvent(event)


class VariableRow(QWidget):
    changed = Signal()

    def __init__(self, name, *, creating, saved, template, previous, preview):
        super().__init__()
        self.setObjectName("panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 10, 15, 14)
        layout.setSpacing(7)
        layout.addWidget(
            ValuePreview(
                name, preview, template_only=creating, available=saved or template
            )
        )
        self.usage = text("", "small", True)
        layout.addWidget(self.usage)
        self.group = QButtonGroup(self)
        controls, row = box(True, gap=6)
        self.options = {}
        choices = {}
        if saved:
            choices["keep"] = "Keep current"
        if template:
            choices["copy"] = "Copy global"
        choices["custom"] = "Custom value"
        if not creating:
            choices["unset"] = "Unset"
        for mode, label in choices.items():
            option = button(label, self.choose, "mode")
            option.setCheckable(True)
            option.setProperty("mode", mode)
            option.setAccessibleName(f"{label} for {name}")
            self.group.addButton(option)
            row.addWidget(option)
            self.options[mode] = option
        row.addStretch()
        self.status = text("", "warning")
        row.addWidget(self.status)
        layout.addWidget(controls)
        self.input = ValueInput(name, "Enter a value for this client")
        if name == "FILESYSTEM_ROOT":
            self.options["custom"].setText("Custom folder")
        layout.addWidget(self.input)
        if creating and not template:
            controls.hide()
            self.options["custom"].setChecked(True)
        elif not creating:
            default = "unset"
            if saved:
                default = "keep"
            elif name == "FILESYSTEM_ROOT" and not previous:
                default = None if template else "custom"
            elif template and not previous:
                default = "copy"
            if default:
                self.options[default].setChecked(True)
        self.input.setVisible(self.mode == "custom")
        self.was_empty = True
        self.input.edit.textChanged.connect(self.input_changed)

    def input_changed(self, value):
        if self.was_empty != (not value):
            self.was_empty = not value
            self.changed.emit()

    @property
    def mode(self):
        selected = self.group.checkedButton()
        return selected.property("mode") if selected else None

    def choose(self):
        custom = self.mode == "custom"
        self.input.setVisible(custom)
        if custom:
            self.input.edit.setFocus()
        self.changed.emit()

    def incomplete(self):
        return self.mode is None or (
            self.mode == "custom" and not self.input.edit.text()
        )


class ClientVariables(QScrollArea):
    progress = Signal(int, int)

    def __init__(self, tools, templates, record, *, creating, preview):
        super().__init__()
        self.tools = tools
        self.creating = creating
        self.preview = preview
        self.templates = set(templates)
        self.saved = set(record.get("variables", []))
        self.previous = self.required(record.get("grants", []))
        self.rows = {}
        panel, self.body = box(pad=6, gap=10)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.hint = text("", "muted", True)
        self.body.addWidget(self.hint)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(panel)
        self.setWidgetResizable(True)

    def required(self, grants):
        return {name for tool in grants for name in self.tools.get(tool, [])}

    def refresh(self, grants):
        uses = {}
        for tool in grants:
            for name in self.tools[tool]:
                uses.setdefault(name, []).append(tool)
        self.names = set(uses)
        if not self.names:
            self.hint.setText("No variables required by the selected tools.")
        elif self.creating:
            self.hint.setText(
                "Choose a value for each variable. Global values are copied once."
            )
        else:
            self.hint.setText(
                "Changes apply only to this client. Unset disables the listed tools."
            )
        for name in sorted(self.names - self.rows.keys()):
            card = VariableRow(
                name,
                creating=self.creating,
                saved=name in self.saved,
                template=name in self.templates,
                previous=name in self.previous,
                preview=self.preview,
            )
            self.body.addWidget(card)
            self.rows[name] = card
            card.changed.connect(self.summary)
        for name, card in self.rows.items():
            card.setVisible(name in self.names)
            if name in uses:
                tools = uses[name]
                label = "Used by " + ", ".join(map(wrap_identifier, tools[:3]))
                if len(tools) > 3:
                    label += f" +{len(tools) - 3} more"
                if name == "FILESYSTEM_ROOT":
                    label = "One folder for " + ", ".join(tools)
                if name not in self.templates:
                    label += "  ·  No global template"
                card.usage.setText(label)
        self.summary()

    def summary(self):
        ready = 0
        for name in self.names:
            card = self.rows[name]
            card.status.setVisible(card.incomplete() or card.mode == "unset")
            if card.incomplete():
                card.status.setText("Required")
            else:
                ready += 1
                card.status.setText("Disabled" if card.mode == "unset" else "")
        self.progress.emit(ready, len(self.names))

    def changes(self):
        updates = {}
        copies = []
        for name, card in self.rows.items():
            if name not in self.names:
                continue
            if card.incomplete():
                target = (
                    card.input.edit if card.mode == "custom" else card.options["copy"]
                )
                self.ensureWidgetVisible(card, 0, 8)
                target.setFocus()
                raise ValueError(f"Choose or enter a value for {name}.")
            if card.mode == "custom":
                value = card.input.edit.text()
                if name == "FILESYSTEM_ROOT" and (
                    not value.startswith("/")
                    or not value.strip("/")
                    or any(
                        part in ("", ".", "..")
                        for part in value.rstrip("/").split("/")[1:]
                    )
                ):
                    self.ensureWidgetVisible(card)
                    card.input.edit.setFocus()
                    raise ValueError("Choose an absolute folder path below /.")
                updates[name] = value
            elif card.mode == "copy":
                copies.append(name)
            elif card.mode == "unset" and (
                name in self.saved or name in self.templates
            ):
                updates[name] = None
        result = {}
        if updates:
            result["variables"] = updates
        if copies:
            result["copy_templates"] = sorted(copies)
        return result

    def clear(self):
        for card in self.rows.values():
            card.input.edit.setText("")
