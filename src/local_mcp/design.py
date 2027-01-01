"""Shared widgets and artwork for the local desktop."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

CENTER = Qt.AlignmentFlag.AlignCenter
ACCENT = "#6146df"
ART = {
    "key": '<circle cx="8" cy="15" r="5"/><path d="m12 11 8-8m-4 4 3 3m-1-5 3 3M7 16h.1"/>',
    "clients": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4M7 8l3 2.5L7 13m6 0h4"/>',
    "tools": '<path d="m4 8 8-5 8 5v9l-8 4-8-4zm0 0 8 4 8-4m-8 4v9m-4-16 8 5"/>',
    "lock": '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2"/>',
    "open": '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0m-4 8v2"/>',
    "plus": '<path d="M5 12h14M12 5v14"/>',
    "more": '<path stroke-width="3.2" d="M5 12h.1M12 12h.1M19 12h.1"/>',
    "search": '<circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/>',
    "exit": '<path d="M10 4H5v16h5M9 12h12m-4-4 4 4-4 4"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V3H4v12h1"/>',
    "arrow": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    "shield": '<path d="m12 2 8 3v6q0 7-8 11-8-4-8-11V5zm-3 10 2 2 4-5"/>',
    "logo": '<rect width="24" height="24" rx="7" fill="#6146df" stroke="none"/><path stroke="white" d="m5 9 7-4 7 4-7 4zm0 4 7 4 7-4"/><path stroke="#cfc6ff" d="m7.7 17.6 4.3 2.3 4.3-2.3"/>',
}
ART["tray"] = (
    ART["logo"]
    + '<circle cx="18.5" cy="18.5" r="4.7" stroke="white" stroke-width="1.3" fill="currentColor"/>'
)


def svg(name, size, color="#657086"):
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" color="{color}" stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{ART[name]}</svg>'


def pix(name, size=20, color="#657086"):
    data = svg(name, size * 2, color)
    image = QPixmap()
    image.loadFromData(data.encode(), "SVG")
    image.setDevicePixelRatio(2)
    return image


def symbol(name, size=20, color=ACCENT):
    label = QLabel()
    label.setPixmap(pix(name, size, color))
    label.setAlignment(CENTER)
    return label


def text(value, style="", wrap=False):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(value)
    label.setObjectName(style)
    label.setWordWrap(wrap)
    return label


def box(horizontal=False, style="", gap=12, pad=0):
    panel = QWidget()
    panel.setObjectName(style)
    layout = (QHBoxLayout if horizontal else QVBoxLayout)(panel)
    layout.setContentsMargins(pad, pad, pad, pad)
    layout.setSpacing(gap)
    return panel, layout


def button(title, action, style="", icon=None):
    b = QPushButton(title)
    b.setAutoDefault(False)
    b.setObjectName(style)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        color = {"primary": "white", "selected": ACCENT, "nav": "#566176"}.get(
            style, "#47516a"
        )
        b.setIcon(QIcon(pix(icon, 18, color)))
        b.setIconSize(QSize(18, 18))
    b.clicked.connect(lambda: action())
    return b


def field(layout, title, *, secret=False, hint=""):
    layout.addWidget(text(title, "field"))
    edit = QLineEdit()
    edit.setAccessibleName(title)
    edit.setPlaceholderText(hint)
    if secret:
        edit.setEchoMode(QLineEdit.EchoMode.Password)
    layout.addWidget(edit)
    return edit


class ValueInput(QWidget):
    def __init__(self, name, hint):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.edit.setAccessibleName(name)
        self.edit.setPlaceholderText(hint)
        self.edit.setMaxLength(16384)
        row.addWidget(self.edit, 1)
        self.toggle = button("Show", self.toggle_visibility, "mode")
        row.addWidget(self.toggle)
        if name == "FILESYSTEM_ROOT":
            self.edit.setPlaceholderText("Absolute folder path")
            row.addWidget(button("Choose folder…", self.choose_folder, "mode"))
        self.mask()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose filesystem folder")
        if path:
            self.edit.setText(path)

    def mask(self):
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.toggle.setText("Show")

    def toggle_visibility(self):
        if self.edit.echoMode() == QLineEdit.EchoMode.Password:
            self.edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.toggle.setText("Hide")
        else:
            self.mask()
        self.edit.setFocus()

    def hideEvent(self, event):
        self.mask()
        super().hideEvent(event)


class Form(QDialog):
    def __init__(self, parent, title, description=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(440)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(26, 24, 26, 24)
        self.body.setSpacing(9)
        self.body.addWidget(text(title, "heading"))
        if description:
            self.body.addWidget(text(description, "muted", True))
        self.note = text("", "error", True)
        self.note.hide()

    def actions(self, title, action, *, danger=False, cancel=True):
        self.body.addWidget(self.note)
        self.body.addSpacing(10)
        row = QHBoxLayout()
        row.addStretch()
        if cancel:
            row.addWidget(button("Cancel", self.reject))
        submit = button(title, action, "danger" if danger else "primary")
        submit.setDefault(not danger)
        row.addWidget(submit)
        self.body.addLayout(row)
        return submit

    def error(self, message):
        self.note.setText(message)
        self.note.show()


STYLE = """
QWidget {font-size:14px; color:#20243a;}
QMainWindow,QDialog,#surface,QScrollArea,QScrollArea>QWidget>QWidget {background:#fff;}
QLabel {background:transparent;}
#rail {background:#f6f7fc; border-right:1px solid #e6e8f0;}
#brand {font-weight:700;font-size:19px;letter-spacing:-0.5px;}
#title {font-weight:700;font-size:27px;letter-spacing:-0.8px;}
#heading {font-weight:700;font-size:20px;letter-spacing:-0.4px;}
#eyebrow {color:#7b8198;font-weight:700;font-size:11px;letter-spacing:1.3px;}
#muted {color:#69718a;}
#small {font-size:13px;color:#69718a;}
#field {padding-top:5px;font-weight:600;}
#strong {font-weight:650;}
#mono {font-family:"DejaVu Sans Mono";font-weight:600;font-size:13px;}
#error {color:#be3346;}
#tile {background:#f0edff; border-radius:10px;}
#hero {background:#f0edff;border-radius:20px;}
#line {background:#e6e8f0;max-height:1px;min-height:1px;}
#panel {border:1px solid #e5e7ef;border-radius:12px;background:white;}
#good,#warning,#off {border-radius:11px; padding:4px 10px;font-size:12px;font-weight:600;}
#good {background:#e2f7ee;color:#137557;}
#warning {background:#fff1da;color:#995a0b;}
#off {background:#eff0f5;color:#656d82;}
QPushButton {background:white;border:1px solid #dce0ea;border-radius:8px;padding:9px 14px;font-weight:600;}
QPushButton:hover {background:#f3f4fb;}
QPushButton#primary {background:#6146df;color:white;border-color:#6146df;}
QPushButton#primary:hover {background:#5034cd;}
QPushButton#danger {background:#bf3346;color:white;border-color:#bf3346;}
QPushButton#nav,QPushButton#selected,QPushButton#plain {text-align:left;background:transparent;border-color:transparent;color:#505a73;padding:11px 12px;}
QPushButton#nav:hover,QPushButton#plain:hover {background:#eaedf6;}
QPushButton#selected {color:#583bce;background:#e9e5ff;}
QPushButton#plain {padding:6px;}
QPushButton:focus,QPushButton#nav:focus,QPushButton#plain:focus {border-color:#9987fb;}
QPlainTextEdit#config {background:#f6f7fc;border:1px solid #dde0eb;border-radius:8px;padding:7px;font-family:"DejaVu Sans Mono";font-size:13px;}
QLineEdit,QComboBox {background:white;color:#20243a;selection-background-color:#6146df;border:1px solid #dde0eb;padding:10px;border-radius:8px;}
QLineEdit:focus,QComboBox:focus {border:1px solid #745be9;}
QComboBox::drop-down {border:none;width:26px;}
QComboBox QAbstractItemView,QMenu {background:#fff;color:#20243a;selection-background-color:#eeeaff;selection-color:#5235cb;}
QMenu {padding:5px;border:1px solid #dce0ea;}
QMenu::item {padding:8px 28px 8px 12px;border-radius:5px;}
QMenu::item:selected {background:#efedff;color:#5336c8;}
QMenu::item:disabled {color:#737c92;}
QMenu::separator {height:1px;background:#e6e8f0;margin:4px 6px;}
QPushButton#mode {padding:6px 10px;font-size:13px;}
QPushButton#mode:checked {color:#583bce;background:#e9e5ff;border-color:#b5a8ff;}
QPushButton#mode:focus {border-color:#6146df;}
QPushButton#bulk {color:#583bce;background:transparent;border-color:transparent;padding:5px 7px;font-size:13px;}
QPushButton#bulk:hover,QPushButton#bulk:focus {background:#f0edff;}
QPushButton#bulk:disabled {color:#8991a6;}
QTabWidget::pane {border:0;border-top:1px solid #e5e7ef;top:-1px;}
QTabBar::tab {color:#626980;background:white;padding:10px 16px;border-bottom:2px solid transparent;font-weight:600;}
QTabBar::tab:selected {color:#583bce;border-color:#6146df;}
QTabBar::tab:hover {background:#f6f5ff;}
QLineEdit#preview {background:#f6f7fc;border:0;padding:8px;font-family:"DejaVu Sans Mono";font-size:13px;}
QPushButton#mode:checked {font-weight:700;}
QListView,QTreeView {background:white;border:0;outline:0;}
QListView::item,QTreeView::item {height:35px;padding-left:8px;border-radius:6px;}
QListView::item:hover,QListView::item:focus,QTreeView::item:hover,QTreeView::item:focus {background:#f0edff;}
QCheckBox {spacing:10px;padding:5px;}
QScrollArea {border:0;}
QScrollBar:vertical {width:8px;background:transparent;}
QScrollBar::handle:vertical {background:#d5d8e6;min-height:26px;border-radius:4px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
"""
