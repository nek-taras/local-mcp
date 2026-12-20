"""Desktop tray actions for the current operator session."""

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .design import pix

STATES = {
    "connecting": ("Connecting", "#98a2ba"),
    "setup": ("Setup required", "#ffb020"),
    "locked": ("Vault locked", "#ffb020"),
    "unlocked": ("Running · Vault unlocked", "#23ce89"),
    "denied": ("Access denied", "#f34559"),
    "disconnected": ("Service disconnected", "#f34559"),
    "recovery": ("Vault missing", "#f34559"),
}


class Tray(QSystemTrayIcon):
    def __init__(self, window, pages):
        super().__init__(window)
        self.title = window.windowTitle()
        self.menu = QMenu(window)
        self.setContextMenu(self.menu)
        self.heading = self.menu.addAction(self.title)
        self.heading.setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction("Open dashboard", window.reopen)
        self.pages = {}
        for name in pages:
            self.pages[name] = self.menu.addAction(
                name, lambda checked=False, page=name: window.reopen(page)
            )
        self.menu.addSeparator()
        self.lock_action = self.menu.addAction("Lock vault", window.lock_vault)
        self.menu.addAction("Lock and quit", window.quit_app)
        self.activated.connect(self.on_activation)

    def on_activation(self, reason):
        if reason in (self.ActivationReason.Trigger, self.ActivationReason.DoubleClick):
            self.parent().reopen()

    def update_status(self, status, owner):
        label, color = STATES[status]
        if status == "unlocked" and not owner:
            label = "In use by another session"
        title = f"{self.title} — {label}"
        self.heading.setText(title)
        self.setToolTip(title)
        self.setIcon(QIcon(pix("tray", 32, color)))
        for action in self.pages.values():
            action.setEnabled(owner)
        self.lock_action.setEnabled(owner)

    def available(self):
        return self.isSystemTrayAvailable()
