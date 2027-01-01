"""Local MCP desktop operator. IPC stays on a single worker thread."""

import fcntl
import json
import os
import pwd
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QScrollArea,
    QTabWidget,
    QWidget,
)

from .design import (
    ACCENT,
    CENTER,
    STYLE,
    Form,
    ValueInput,
    box,
    button,
    field,
    pix,
    symbol,
    text,
)
from .ipc import Admin, dev_root
from .permissions import (
    ClientVariables,
    ToolPicker,
    ValuePreview,
    group_title,
    grouped_tools,
)
from .tray import Tray
from .vault import Error

PAGES = {
    "Variables": (
        "key",
        "Global templates for clients. Changes leave client copies intact.",
        "Add variable",
    ),
    "Clients": (
        "clients",
        "Control which tools each local agent can use.",
        "Create client",
    ),
    "Tools": (
        "tools",
        "Ready and Missing reflect global templates. Client values can differ.",
        None,
    ),
}


def account(uid):
    try:
        return f"{pwd.getpwuid(uid).pw_name}  ·  UID {uid}"
    except KeyError:
        return f"UID {uid}"


def section(layout):
    line = QWidget()
    line.setObjectName("line")
    layout.addWidget(line)


def scroll(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(content)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return area


def brand(layout):
    line, row = box(True, gap=10)
    row.addWidget(symbol("logo", 34))
    row.addWidget(text("Local MCP", "brand"))
    row.addStretch()
    layout.addWidget(line)


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()


class Window(QMainWindow):
    def __init__(self, *, dev=False):
        super().__init__()
        self.dev = dev
        self.client = Admin(dev=dev)
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.state = {}
        self.busy = False
        self.page = "Variables"
        self.setWindowTitle("Local MCP — Development" if dev else "Local MCP")
        self.tray = Tray(self, PAGES)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(2500)
        self.render("connecting")
        self.sync_tray()
        self.poll()

    def sync_tray(self):
        available = self.tray.available()
        if available != self.tray.isVisible():
            self.tray.setVisible(available)
            if not available and self.isHidden():
                self.reopen()

    def reopen(self, page=None):
        modal = QApplication.activeModalWidget()
        if (
            modal is None
            and page in PAGES
            and "revision" in self.state
            and not self.busy
        ):
            self.navigate(page)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        target = modal or self
        target.raise_()
        target.activateWindow()

    def lock_vault(self):
        if "revision" not in self.state:
            return
        modal = QApplication.activeModalWidget()
        if modal:
            modal.reject()
        self.send("lock")

    def quit_app(self):
        self.tray.hide()
        QApplication.exit(0)

    def closeEvent(self, event):
        self.sync_tray()
        if self.tray.isVisible():
            event.ignore()
            for edit in self.centralWidget().findChildren(QLineEdit):
                if edit.echoMode() == QLineEdit.EchoMode.Password:
                    edit.clear()
            self.hide()
            return
        if self.dev:
            return
        event.ignore()
        if "revision" not in self.state or self.confirm(
            "Hide Local MCP?",
            "Agents will retain access. Reopen Local MCP to lock the vault.",
            "Hide",
            False,
        ):
            self.hide()

    def poll(self):
        self.sync_tray()
        if (
            not self.busy
            and not QApplication.activeModalWidget()
            and not QApplication.activePopupWidget()
        ):
            self.send("status")

    def send(self, op, *, conflict=False, **params):
        if self.busy:
            if op != "status":
                QTimer.singleShot(60, self, lambda: self.send(op, **params))
            return
        self.busy = True
        if op in {
            "set",
            "delete",
            "delete_client",
            "create",
            "rotate",
            "revoke",
            "grants",
            "password",
        }:
            if "revision" not in self.state:
                self.busy = False
                return
            params["revision"] = self.state["revision"]
        if op != "status":
            self.centralWidget().setEnabled(False)
        future = self.worker.submit(self.client.send, op, **params)

        def finish():
            if not future.done():
                QTimer.singleShot(40, self, finish)
                return
            self.busy = False
            self.centralWidget().setEnabled(True)
            try:
                result = future.result()
            except Error as exc:
                if op == "status":
                    self.render("disconnected")
                elif str(exc) == "conflict":
                    self.send("metadata", conflict=True)
                else:
                    self.note.setText(
                        {
                            "unlock_failed": "Check your passphrase and try again.",
                            "retry_later": "Please wait a moment and try again.",
                            "invalid_password": "Enter a passphrase of up to 1,024 characters.",
                        }.get(str(exc), str(exc).replace("_", " ").capitalize())
                    )
                    self.note.show()
                return
            except PermissionError:
                self.render("disconnected" if self.dev else "denied")
                return
            except (OSError, EOFError, ValueError):
                self.render("disconnected")
                return
            status = result["status"]
            if op == "status" and self.state.get("status") == status:
                return
            token = result.pop("token", None)
            if result.get("refresh_failed"):
                self.render("disconnected")
                self.note.setText(
                    "Operation succeeded. Reconnect to refresh the dashboard."
                )
                self.note.show()
            else:
                self.render(status, result, prompt=op != "lock")
            if conflict:
                self.note.setText(
                    "Your change was not saved. Review the updated vault and enter it again."
                )
                self.note.show()
            if token:
                self.show_token(token)

        finish()

    def render(self, status, data=None, *, prompt=True):
        was_open = "revision" in self.state
        self.state = data or {"status": status}
        opened = "revision" in self.state
        self.tray.update_status(status, opened)
        self.note = text("", "error", True)
        self.note.hide()
        body, layout = box(True, "surface", gap=0)
        self.setCentralWidget(body)
        if opened:
            self.setMinimumSize(830, 540)
            if not was_open:
                self.resize(1000, 650)
                self.center()
            self.dashboard(layout)
        else:
            self.setMinimumSize(420, 460)
            self.resize(460, 560 if status == "setup" else 500)
            self.center()
            self.gate(layout, status)
            if prompt and status in ("setup", "locked"):
                self.show()

    def center(self):
        rect = self.frameGeometry()
        rect.moveCenter(self.screen().availableGeometry().center())
        self.move(rect.topLeft())

    def gate(self, layout, status):
        panel, col = box(pad=42, gap=10)
        layout.addWidget(panel)
        brand(col)
        col.addStretch()
        title, description = {
            "setup": (
                "Create your vault",
                "Choose a unique passphrase. You’ll need it each time Local MCP starts.",
            ),
            "locked": (
                "Unlock your vault",
                "Enter your passphrase to enable tools for your clients.",
            ),
            "recovery": ("Vault missing", "Restore your encrypted backup to continue."),
            "unlocked": ("Vault in use", "Another operator session is active."),
            "connecting": ("Connecting…", "Checking the local service."),
            "denied": (
                "Access denied",
                "Sign out of Ubuntu and sign back in after installation. "
                "If this continues, check that your account belongs to local-mcp-admin.",
            ),
            "disconnected": (
                "Service unavailable",
                "Trying to reconnect to the local service…",
            ),
        }[status]
        col.addWidget(text(title, "title"))
        col.addWidget(text(description, "muted", True))
        col.addSpacing(5)
        if status in ("locked", "setup"):
            setup = status == "setup"
            password = field(col, "Passphrase", secret=True)
            repeat = field(col, "Confirm passphrase", secret=True) if setup else None
            col.addWidget(self.note)

            def unlock():
                value = password.text()
                if not value or (repeat and repeat.text() != value):
                    self.note.setText(
                        "Passphrases must match." if value else "Enter your passphrase."
                    )
                    self.note.show()
                    return
                password.clear()
                if repeat:
                    repeat.clear()
                password.setFocus()
                self.send("initialize" if setup else "unlock", password=value)

            password.returnPressed.connect(repeat.setFocus if repeat else unlock)
            if repeat:
                repeat.returnPressed.connect(unlock)
            col.addSpacing(6)
            col.addWidget(
                button(
                    "Create vault" if setup else "Unlock vault",
                    unlock,
                    "primary",
                    "lock" if setup else "open",
                )
            )
            password.setFocus()
        col.addStretch()
        foot, row = box(True)
        row.addWidget(
            text("Development mode" if self.dev else "Local service", "small")
        )
        row.addStretch()
        row.addWidget(
            button(
                "Quit" if self.dev else "Cancel",
                self.quit_app if self.dev else self.close,
                "plain",
            )
        )
        col.addWidget(foot)

    def dashboard(self, layout):
        rail, nav = box(style="rail", gap=5, pad=18)
        rail.setFixedWidth(216)
        nav.addSpacing(9)
        brand(nav)
        nav.addSpacing(34)
        nav.addWidget(text("  WORKSPACE", "eyebrow"))
        nav.addSpacing(4)
        for name, (icon, _, _) in PAGES.items():
            nav.addWidget(
                button(
                    "  " + name,
                    lambda n=name: self.navigate(n),
                    "selected" if name == self.page else "nav",
                    icon,
                )
            )
        nav.addStretch()
        nav.addWidget(
            button("  Change password", self.change_password, "nav", "shield")
        )
        nav.addWidget(button("  Lock and quit", self.quit_app, "nav", "exit"))
        nav.addSpacing(8)
        section(nav)
        nav.addSpacing(12)
        nav.addWidget(
            text("  Development mode" if self.dev else "  Local service", "small")
        )
        nav.addSpacing(5)
        nav.addWidget(button(" Lock vault", self.lock_vault, "", "lock"))
        layout.addWidget(rail)
        main, col = box(pad=32, gap=14)
        layout.addWidget(main, 1)
        icon, description, action = PAGES[self.page]
        head, row = box(True)
        row.addWidget(text(self.page, "title"))
        row.addStretch()
        records = list(self.records())
        if self.page == "Clients":
            row.addWidget(button("Connect agent", self.connect_agent, "", "clients"))
        if action and records:
            row.addWidget(
                button(
                    action,
                    self.variable if self.page == "Variables" else self.client_form,
                    "primary",
                    "plus",
                )
            )
        col.addWidget(head)
        col.addWidget(text(description, "muted"))
        col.addWidget(self.note)
        col.addSpacing(6)
        if not records:
            col.addWidget(self.empty(icon), 1)
            return
        search = QLineEdit()
        search.setPlaceholderText("Search " + self.page.lower())
        search.setClearButtonEnabled(True)
        search.addAction(
            QIcon(pix("search", 17)), QLineEdit.ActionPosition.LeadingPosition
        )
        col.addWidget(search)
        content, self.listing = box(gap=0)
        col.addWidget(scroll(content), 1)

        def update(query):
            clear(self.listing)
            for record in records:
                if query.casefold() in " ".join(record[:3]).casefold():
                    self.item(*record)
            if not self.listing.count():
                self.listing.addWidget(text("No matches found.", "muted"))
            self.listing.addStretch()

        search.textChanged.connect(update)
        update("")

    def navigate(self, name):
        self.page = name
        self.render("unlocked", self.state)

    def empty(self, icon):
        panel, col = box(style="panel", gap=14, pad=24)
        col.addStretch()
        tile = symbol(icon, 36)
        tile.setObjectName("hero")
        tile.setFixedSize(76, 76)
        col.addWidget(tile, 0, CENTER)
        var = self.page == "Variables"
        title, body = {
            "Variables": (
                "No variables yet",
                "Add a global template for your clients. Values are hidden by default.",
            ),
            "Clients": (
                "No clients yet",
                "Create a client to grant an agent access to specific tools.",
            ),
            "Tools": (
                "No tools found",
                "Add a tool to the tools directory and restart Local MCP.",
            ),
        }[self.page]
        col.addWidget(text(title, "heading"), 0, CENTER)
        hint = text(body, "muted", True)
        hint.setAlignment(CENTER)
        col.addWidget(hint)
        if self.page != "Tools":
            col.addWidget(
                button(
                    "Add your first variable" if var else "Create your first client",
                    self.variable if var else self.client_form,
                    "primary",
                    "plus",
                ),
                0,
                CENTER,
            )
        col.addStretch()
        return panel

    def records(self):
        variables = self.state["variables"]
        tools = self.state["tools"]
        if self.page == "Variables":
            for name in sorted(set(variables).union(*tools.values())):
                uses = ", ".join(k for k, v in tools.items() if name in v)
                yield (
                    name,
                    ("Used by " + uses if uses else "No linked tools"),
                    ("Configured" if name in variables else "Missing"),
                    name,
                )
        elif self.page == "Clients":
            for cid, c in self.state["clients"].items():
                grants = ", ".join(c["grants"][:2]) or "No tools granted"
                if len(c["grants"]) > 2:
                    grants += f" +{len(c['grants']) - 2} more"
                yield (
                    c["label"],
                    account(c["uid"]) + "  ·  " + cid[:8] + "  ·  " + grants,
                    ("Revoked" if c["revoked"] else "Active"),
                    cid,
                )
        else:
            for group, actions in grouped_tools(tools, self.state.get("groups", {})):
                name = group_title(group) if group else actions[0]
                needs = sorted({key for action in actions for key in tools[action]})
                missing = sorted(set(needs) - set(variables))
                detail = (
                    "Missing " + ", ".join(missing)
                    if missing
                    else ", ".join(needs) or "No variables required"
                )
                descriptions = self.state.get("descriptions", {})
                description = descriptions.get(name)
                if group:
                    description = "\n".join(
                        f"{action}  ·  {descriptions.get(action, '')}"
                        for action in actions
                    )
                if description:
                    detail = f"{description}\n{detail}"
                yield name, detail, ("Missing" if missing else "Ready"), name

    def item(self, title, detail, status, key):
        line, row = box(True, gap=14)
        row.setContentsMargins(1, 16, 4, 16)
        tile = symbol(PAGES[self.page][0], 21)
        tile.setObjectName("tile")
        tile.setFixedSize(40, 40)
        row.addWidget(tile)
        info, col = box(gap=5)
        col.addWidget(text(title, "strong" if self.page == "Clients" else "mono", True))
        col.addWidget(text(detail, "small", True))
        row.addWidget(info, 1)
        row.addWidget(
            text(
                "●  " + status,
                {"Revoked": "off", "Missing": "warning"}.get(status, "good"),
            ),
            0,
            CENTER,
        )
        if self.page != "Tools":
            more = button(
                "", lambda: self.menu(more, key, title, detail, status), "plain", "more"
            )
            more.setAccessibleName("Actions for " + title)
            row.addWidget(more)
        self.listing.addWidget(line)
        section(self.listing)

    def menu(self, anchor, key, title, detail, status):
        menu = QMenu(self)
        if self.page == "Variables":
            menu.addAction(
                "Set value" if status == "Missing" else "Replace value",
                lambda: self.variable(key),
            )
            if status != "Missing":

                def delete():
                    if self.confirm(
                        "Delete variable?",
                        f"{key} will be removed from global templates. Existing client copies will stay in place.",
                        "Delete",
                    ):
                        self.send("delete", name=key)

                menu.addAction("Delete variable", delete)
        else:
            if status != "Revoked":
                menu.addAction("Connect agent", lambda: self.connect_agent(key))
                menu.addAction("Edit permissions", lambda: self.client_form(key))
                menu.addAction(
                    "Edit variables", lambda: self.client_form(key, show_variables=True)
                )

                def change(op):
                    if self.confirm(
                        op.capitalize() + " token?",
                        f"The current token for {title} will stop working immediately.",
                        op.capitalize(),
                        True,
                    ):
                        self.send(op, id=key)

                menu.addAction("Rotate token", lambda: change("rotate"))
                menu.addAction("Revoke token", lambda: change("revoke"))
                menu.addSeparator()

            def delete_client():
                if self.confirm(
                    "Delete client?",
                    f"Remove {title} ({key[:8]}) and its permissions and saved values permanently? "
                    "Its token will no longer work. Other clients and variables are unaffected.",
                    "Delete client",
                ):
                    self.send("delete_client", id=key)

            menu.addAction("Delete client", delete_client)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        menu.deleteLater()

    def confirm(self, title, body, action, danger=True):
        form = Form(self, title, body)
        form.actions(action, form.accept, danger=danger)
        result = form.exec()
        form.deleteLater()
        return bool(result)

    def change_password(self):
        form = Form(self, "Change password")
        old = field(form.body, "Current passphrase", secret=True)
        new = field(form.body, "New passphrase", secret=True)
        repeat = field(form.body, "Confirm new passphrase", secret=True)

        def save():
            if not old.text() or not new.text() or new.text() != repeat.text():
                form.error("Fill in all fields and match the new passphrases.")
                return
            form.accept()

        form.actions("Change password", save)
        if form.exec():
            self.send("password", current=old.text(), password=new.text())
        for edit in (old, new, repeat):
            edit.clear()
        form.deleteLater()

    def variable_preview(self, cid=None):
        revision = self.state["revision"]

        def preview(name):
            return self.worker.submit(
                self.client.send,
                "preview_variable",
                revision=revision,
                id=cid,
                name=name,
            )

        return preview

    def variable(self, name=None):
        replacing = name in self.state["variables"]
        title = "Set variable" if name else "Add variable"
        form = Form(
            self,
            "Replace global value" if replacing else title,
            "Clients can copy this template. Existing client values stay unchanged.",
        )
        form.setMinimumWidth(510)
        if replacing:
            form.body.addWidget(
                ValuePreview(name, self.variable_preview(), template_only=True)
            )
        elif name:
            form.body.addWidget(text(name, "mono", True))
        else:
            key = field(form.body, "Variable name", hint="API_KEY")
            key.setMaxLength(96)
        form.body.addWidget(
            text("New global value" if replacing else "Global value", "field")
        )
        entry = ValueInput("Global value", "Enter a template value")
        form.body.addWidget(entry)
        value = entry.edit
        if name:
            value.setFocus()

        def save():
            if not name and not re.fullmatch("[A-Z_][A-Z0-9_]*", key.text()):
                form.error(
                    "Use uppercase letters, digits and underscores. Start with a letter or underscore."
                )
            elif not name and key.text() in self.state["variables"]:
                form.error("This variable already exists. Use Replace value instead.")
            elif not value.text():
                form.error("Enter a value.")
            else:
                form.accept()

        form.actions("Save variable", save)
        if form.exec():
            self.send("set", name=name or key.text(), value=value.text())
        value.clear()
        form.deleteLater()

    def client_form(self, cid=None, *, show_variables=False):
        record = self.state["clients"].get(cid, {})
        form = Form(
            self,
            "Edit permissions" if cid else "Create client",
            record.get("label", "Grant this client access to selected tools."),
        )
        setup, column = box(gap=9)
        if not cid:
            identity, fields = box(True)
            name_box, names = box(gap=5)
            label = field(names, "Client name", hint="Local agent")
            fields.addWidget(name_box, 1)
            user_box, accounts = box(gap=5)
            fields.addWidget(user_box, 1)
            column.addWidget(identity)
            label.setMaxLength(80)
            users = QComboBox()
            for uid in self.state["agents"]:
                users.addItem(account(uid), uid)
            accounts.addWidget(text("Linux account", "field"))
            accounts.addWidget(users)
        picker = ToolPicker(
            self.state["tools"],
            record.get("grants", []),
            self.state.get("descriptions"),
            self.state.get("groups"),
        )
        form.body.addSpacing(6)
        tabs = QTabWidget()
        column.addWidget(picker, 1)
        tabs.addTab(setup, "Tools" if cid else "Client && tools")
        variables = ClientVariables(
            self.state["tools"],
            self.state["variables"],
            record,
            creating=cid is None,
            preview=self.variable_preview(cid),
        )
        tabs.addTab(variables, "Client variables")
        form.body.addWidget(tabs, 1)

        form.setMinimumWidth(590)
        form.resize(680, min(720, self.screen().availableGeometry().height() - 60))
        changes = {}
        action = "Save permissions" if cid else "Create client"

        def review_required():
            return tabs.currentIndex() == 0 and (
                bool(variables.names)
                if not cid
                else "FILESYSTEM_ROOT" in variables.names - variables.previous
            )

        def save():
            if not cid and not label.text().strip():
                tabs.setCurrentIndex(0)
                label.setFocus()
                form.error("Enter a client name.")
                return
            if review_required():
                tabs.setCurrentIndex(1)
                return
            try:
                changes.update(variables.changes())
            except ValueError as exc:
                tabs.setCurrentIndex(1)
                form.error(str(exc))
            else:
                form.accept()

        submit = form.actions(action, save)
        submit.setMinimumWidth(
            submit.fontMetrics().horizontalAdvance("Review variables") + 40
        )

        def update_action():
            form.note.hide()
            review = review_required()
            submit.setText("Review variables" if review else action)

        def progress(ready, total):
            count = f"{ready}/{total}" if not cid else str(total)
            tabs.setTabText(1, f"Client variables ({count})")
            update_action()

        variables.progress.connect(progress)
        tabs.currentChanged.connect(update_action)
        picker.selectionChanged.connect(lambda: variables.refresh(picker.grants()))
        variables.refresh(picker.grants())
        if show_variables:
            tabs.setCurrentIndex(1)
        if form.exec():
            grants = picker.grants()
            if cid:
                self.send("grants", id=cid, grants=grants, **changes)
            else:
                self.send(
                    "create",
                    label=label.text().strip(),
                    uid=users.currentData(),
                    grants=grants,
                    **changes,
                )
        variables.clear()
        form.deleteLater()

    def connect_agent(self, cid=None):
        client = self.state["clients"].get(cid)
        mode = "Development mode" if self.dev else "Local service"
        form = Form(self, "Connect an agent", mode + "  ·  MCP over stdio")
        form.setMinimumWidth(560)
        if client:
            setup = f"Run the agent as {account(client['uid'])} using the token for {client['label']}."
        else:
            setup = (
                "Create a client, grant the tools it needs and save its token. "
                "Run the agent under the Linux account selected for that client."
            )
        if self.dev:
            setup += " Keep make dev running and use the same HOME directory."
        form.body.addWidget(
            text(
                "1. Run the agent under the client’s Linux account"
                if client
                else "1. Create or choose a client",
                "field",
            )
        )
        form.body.addWidget(text(setup, "muted", True))

        line, row = box(True)
        row.addWidget(text("2. Add the server to your agent", "field"))
        row.addStretch()
        command = (
            str(Path(sys.executable).with_name("local-mcp"))
            if self.dev
            else "/usr/local/bin/local-mcp"
        )
        args = ["stdio", "--dev"] if self.dev else ["stdio"]
        config = json.dumps(
            {"mcpServers": {"local": {"command": command, "args": args}}}, indent=2
        )

        def copy():
            QApplication.clipboard().setText(config)
            copy_button.setText("Copied")

        copy_button = button("Copy JSON", copy, "bulk", "copy")
        row.addWidget(copy_button)
        form.body.addWidget(line)
        form.body.addWidget(
            text(
                "Merge this example into your agent’s MCP settings. The token is separate.",
                "muted",
                True,
            )
        )
        preview = QPlainTextEdit()
        preview.setPlainText(config)
        preview.setReadOnly(True)
        preview.setAccessibleName("MCP server configuration")
        preview.setObjectName("config")
        preview.setMinimumHeight(155)
        form.body.addWidget(preview, 1)

        form.body.addWidget(text("3. Set LOCAL_MCP_TOKEN and reconnect", "field"))
        form.body.addWidget(
            text(
                "Use your agent’s secret settings to pass the client token as LOCAL_MCP_TOKEN "
                "to the server process. If you lost it, choose Rotate token in the client menu.",
                "muted",
                True,
            )
        )
        form.body.addWidget(
            text(
                "Unlock the vault, restart the agent’s MCP connection and refresh its tools. "
                "Only granted tools with all required variables appear.",
                "muted",
                True,
            )
        )
        form.actions("Done", form.accept, cancel=False)
        form.resize(620, min(640, self.screen().availableGeometry().height() - 60))
        form.exec()
        form.deleteLater()

    def show_token(self, token):
        form = Form(
            self,
            "Save your token",
            "This token appears only once. Clipboard managers may keep a copy.",
        )
        edit = field(form.body, "Client token")
        edit.setReadOnly(True)
        edit.setText(token)
        edit.setCursorPosition(0)

        def copy():
            QApplication.clipboard().setText(token)
            copy_button.setText("Copied")

        copy_button = button("Copy token", copy, "", "copy")
        form.body.addWidget(copy_button)
        form.body.addWidget(
            text(
                "Save this as LOCAL_MCP_TOKEN in your agent’s secret settings. "
                "Open Clients → Connect agent for the server configuration.",
                "muted",
                True,
            )
        )
        form.actions("Done", form.accept, cancel=False)
        form.exec()
        edit.clear()
        form.deleteLater()


def application():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("local-mcp")
    app.setApplicationDisplayName("Local MCP")
    app.setDesktopFileName("local-mcp")
    app.setWindowIcon(QIcon(pix("logo", 128)))
    app.setStyle("Fusion")
    app.setFont(QFont(["Lato", "Ubuntu Sans", "Noto Sans", "sans-serif"]))
    palette = app.style().standardPalette()
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#787f94"))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
    return app


def main():
    dev = sys.argv[1:] == ["--dev"]
    runtime = dev_root() if dev else Path(os.environ["XDG_RUNTIME_DIR"])
    with (runtime / "local-mcp.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            (runtime / "local-mcp.raise").touch()
            return
        app = application()
        app.setQuitOnLastWindowClosed(dev)
        window = Window(dev=dev)

        def activate():
            trigger = runtime / "local-mcp.raise"
            if trigger.exists():
                trigger.unlink()
                window.reopen()

        timer = QTimer(window)
        timer.timeout.connect(activate)
        timer.start(400)
        window.show()
        try:
            app.exec()
        finally:
            window.tray.hide()
            window.worker.shutdown()
            window.client.close()


if __name__ == "__main__":
    main()
