import json
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QPushButton

from local_mcp.permissions import ClientVariables, ToolPicker
from local_mcp.ui import Window, application
from local_mcp.vault import Error


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = application()
    monkeypatch.setattr(Window, "poll", lambda self: None)
    window = Window(dev=True)
    window.show()
    yield app, window
    window.worker.shutdown()
    window.close()
    window.deleteLater()
    app.processEvents()


def click(widget, label):
    next(
        b for b in widget.findChildren(QPushButton) if b.text().strip() == label
    ).click()


def dashboard(window):
    window.render(
        "unlocked",
        {
            "status": "unlocked",
            "revision": 1,
            "clients": {},
            "agents": [1000],
            "variables": ["TEST_KEY"],
            "descriptions": {
                "one": "Fetch <articles>.\nUse the API.",
                "two": "Read files.",
            },
            "tools": {"one": ["MISSING_KEY"], "two": []},
        },
    )


def test_password_and_lock(desktop):
    app, window = desktop
    calls = []
    window.send = lambda op, **values: calls.append((op, values))
    window.render("setup")
    edits = window.centralWidget().findChildren(QLineEdit)
    assert len(edits) == 2 and all(
        e.echoMode() == QLineEdit.EchoMode.Password for e in edits
    )
    edits[0].setText("test")
    click(window, "Create vault")
    assert not calls
    edits[1].setText("test")
    click(window, "Create vault")
    assert calls == [("initialize", {"password": "test"})]
    assert not any(e.text() for e in edits)
    dashboard(window)
    click(window.centralWidget(), "Lock vault")
    assert calls[-1] == ("lock", {})
    window.render("locked")
    assert len(window.centralWidget().findChildren(QLineEdit)) == 1


@pytest.mark.parametrize("name", [None, "MISSING_KEY", "TEST_KEY"])
def test_variable_input_modes(desktop, name):
    app, window = desktop
    dashboard(window)
    calls = []
    window.send = lambda op, **values: calls.append((op, values))
    path = "/tmp/my files"

    def fill():
        form = app.activeModalWidget()
        try:
            value = next(
                e
                for e in form.findChildren(QLineEdit)
                if e.accessibleName() == "Global value"
            )
            if name is None:
                form.findChild(QLineEdit).setText("FILESYSTEM_ROOT")
            assert value.echoMode() == QLineEdit.EchoMode.Password
            assert not value.text()
            value.setText(path)
            click(form, "Show")
            assert value.displayText() == path
            click(form, "Hide")
            assert value.displayText() != path and value.text() == path
            click(form, "Show")
            click(form, "Save variable")
        finally:
            if form.isVisible():
                form.reject()

    QTimer.singleShot(0, fill)
    window.variable(name)
    assert calls == [("set", {"name": name or "FILESYSTEM_ROOT", "value": path})]


def test_filter_and_navigation(desktop):
    app, window = desktop
    dashboard(window)
    window.centralWidget().findChild(QLineEdit).setText("missing")
    app.processEvents()
    visible = {
        label.text()
        for label in window.centralWidget().findChildren(QLabel)
        if label.isVisible()
    }
    assert "MISSING_KEY" in visible and "TEST_KEY" not in visible
    click(window.centralWidget(), "Tools")
    assert [record[2] for record in window.records()] == ["Missing", "Ready"]
    window.centralWidget().findChild(QLineEdit).setText("ARTICLES")
    app.processEvents()
    labels = [
        label.text()
        for label in window.centralWidget().findChildren(QLabel)
        if label.isVisible()
    ]
    assert "Fetch <articles>.\nUse the API.\nMissing MISSING_KEY" in labels
    assert "two" not in labels
    click(window.centralWidget(), "Clients")
    assert window.page == "Clients"


def test_create_client(desktop):
    app, window = desktop
    dashboard(window)
    window.state["tools"]["one"].append("TEST_KEY")
    calls = []
    window.send = lambda op, **values: calls.append((op, values))

    def fill():
        form = app.activeModalWidget()
        form.findChild(QLineEdit).setText("example")
        picker = form.findChild(ToolPicker)
        picker.search.setText("one ARTICLES")
        assert picker.model.visible == ["one"]
        assert "&lt;articles&gt;" in picker.model.index(0).data(
            Qt.ItemDataRole.ToolTipRole
        )
        click_tool(picker, 0)
        click(form, "Review variables")
        variables = form.findChild(ClientVariables)
        assert variables.isVisible()
        missing = variables.rows["MISSING_KEY"]
        assert missing.input.isVisible()
        assert set(missing.options) == {"custom"}
        click(form, "Create client")
        assert form.isVisible()
        missing.input.edit.setText("custom")
        click(form, "Create client")
        assert form.isVisible()
        template = variables.rows["TEST_KEY"]
        assert template.mode is None
        click(template, "Copy global")
        click(form, "Create client")

    QTimer.singleShot(0, fill)
    window.client_form()
    assert calls == [
        (
            "create",
            {
                "label": "example",
                "uid": 1000,
                "grants": ["one"],
                "variables": {"MISSING_KEY": "custom"},
                "copy_templates": ["TEST_KEY"],
            },
        )
    ]


def test_status_and_unlock_worker(monkeypatch):
    from PySide6.QtCore import QEventLoop

    from local_mcp.ipc import Admin

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = application()

    def send(self, op, **params):
        if op == "status":
            return {"status": "locked"}
        assert op == "unlock" and params["password"] == "sample"
        return {
            "status": "unlocked",
            "revision": 1,
            "variables": [],
            "clients": {},
            "tools": {},
            "agents": [1000],
        }

    monkeypatch.setattr(Admin, "send", send)
    window = Window(dev=True)

    def settle():
        loop = QEventLoop()
        QTimer.singleShot(150, loop.quit)
        loop.exec()
        app.processEvents()

    try:
        settle()
        assert window.state["status"] == "locked"
        window.centralWidget().findChild(QLineEdit).setText("sample")
        click(window.centralWidget(), "Unlock vault")
        settle()
        assert window.state["status"] == "unlocked"
        window.poll()
        settle()
        assert window.state == {"status": "locked"}
    finally:
        window.worker.shutdown()
        window.close()


def click_tool(picker, row, parent=None):
    index = (
        picker.model.index(row, 0, parent)
        if parent is not None
        else picker.model.index(row)
    )
    rect = picker.list.visualRect(index)
    QTest.mouseClick(
        picker.list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center()
    )


def test_many_tools(desktop):
    app, _ = desktop
    tools = [f"repo_{i:04}_read" for i in range(5000)] + ["repo_write", "list_clients"]
    picker = ToolPicker(tools, ["list_clients"])
    picker.show()
    app.processEvents()
    assert picker.model.rowCount() == 5002
    assert picker.count.text() == "1 of 5002 selected"
    picker.search.setText("READ repo_009")
    assert picker.model.rowCount() == 10
    picker.select.click()
    assert len(picker.grants()) == 11
    picker.search.setText("repo_0093")
    picker.clear.click()
    assert "repo_0093_read" not in picker.grants()
    assert len(picker.grants()) == 10
    picker.search.setText("write")
    picker.only.click()
    assert picker.model.rowCount() == 0
    assert not picker.clear.isEnabled()
    picker.search.clear()
    assert picker.model.rowCount() == 10
    click_tool(picker, 0)
    assert "list_clients" not in picker.grants()
    assert picker.model.rowCount() == 9
    picker.clear.click()
    assert not picker.grants()
    picker.close()


def test_save_filtered_grants(desktop):
    app, window = desktop
    dashboard(window)
    window.state["clients"]["abc"] = {"label": "Demo", "grants": ["two"]}
    calls = []
    window.send = lambda op, **values: calls.append((op, values))

    def fill():
        form = app.activeModalWidget()
        picker = form.findChild(ToolPicker)
        picker.search.setText("one")
        QTest.keyClick(picker.search, Qt.Key.Key_Return)
        if not form.isVisible():
            return
        QTest.keyClick(picker.list, Qt.Key.Key_Space)
        click(form, "Save permissions")

    QTimer.singleShot(0, fill)
    window.client_form("abc")
    assert calls == [("grants", {"id": "abc", "grants": ["one", "two"]})]


@pytest.mark.parametrize("revoked", [False, True])
def test_delete_client_menu(desktop, revoked):

    app, window = desktop
    dashboard(window)
    window.state["clients"]["abc"] = {
        "label": "Demo",
        "grants": [],
        "uid": 1000,
        "revoked": revoked,
    }
    window.navigate("Clients")
    calls = []
    window.send = lambda op, **values: calls.append((op, values))

    def choose():
        menu = app.activePopupWidget()
        menu.close()
        actions = {action.text(): action for action in menu.actions()}
        assert ("Connect agent" in actions) is not revoked
        assert ("Revoke token" in actions) is not revoked
        actions["Delete client"].trigger()

    action = next(
        b
        for b in window.centralWidget().findChildren(QPushButton)
        if b.accessibleName() == "Actions for Demo"
    )
    for confirmed in (False, True):
        window.confirm = lambda *args: confirmed
        QTimer.singleShot(0, choose)
        action.click()
        assert calls == ([("delete_client", {"id": "abc"})] if confirmed else [])


@pytest.mark.parametrize("dev", [True, False])
def test_close_to_tray_and_restore(desktop, monkeypatch, dev):
    app, window = desktop
    window.dev = dev
    tray = window.tray
    monkeypatch.setattr(tray, "available", lambda: True)
    dashboard(window)
    window.close()
    assert not window.isVisible() and tray.isVisible()
    assert "Vault unlocked" in tray.toolTip()
    for page, action in tray.pages.items():
        action.trigger()
        assert window.isVisible() and window.page == page
        window.close()
    tray.activated.emit(tray.ActivationReason.Trigger)
    assert window.isVisible()
    window.close()
    monkeypatch.setattr(tray, "available", lambda: False)
    window.sync_tray()
    assert window.isVisible() and not tray.isVisible()
    window.dev = True


def test_tray_lock_hidden_and_reopen(desktop, monkeypatch):
    app, window = desktop
    tray = window.tray
    dashboard(window)
    window.hide()
    calls = []

    def send(op, **params):
        calls.append(op)
        return {"status": "locked"}

    monkeypatch.setattr(window.client, "send", send)
    tray.lock_action.trigger()
    wait_for_request(window)
    assert calls == ["lock"]
    assert window.isHidden()
    assert "Vault locked" in tray.toolTip()
    assert not tray.lock_action.isEnabled()
    assert all(not action.isEnabled() for action in tray.pages.values())
    next(a for a in tray.menu.actions() if a.text() == "Open dashboard").trigger()
    assert window.isVisible() and "revision" not in window.state
    window.render("disconnected")
    assert "disconnected" in tray.toolTip()
    window.render("unlocked")
    assert "another session" in tray.toolTip()
    assert not tray.lock_action.isEnabled()


def test_tray_clears_pending_password_and_falls_back(desktop, monkeypatch):
    app, window = desktop
    window.render("locked")
    edit = window.centralWidget().findChild(QLineEdit)
    edit.setText("discard this")
    monkeypatch.setattr(window.tray, "available", lambda: True)
    window.close()
    assert not edit.text()
    monkeypatch.setattr(window.tray, "available", lambda: False)
    window.sync_tray()
    assert window.close()


def wait_for_request(window):
    for _ in range(100):
        if not window.busy:
            return
        QTest.qWait(20)
    pytest.fail("UI request timed out")


def test_installed_permission_error(desktop, monkeypatch):
    _, window = desktop
    monkeypatch.setattr(window, "dev", False)

    def denied(op):
        raise PermissionError()

    monkeypatch.setattr(window.client, "send", denied)
    window.send("status")
    wait_for_request(window)
    assert "Access denied" in window.tray.toolTip()
    assert any(
        "local-mcp-admin" in label.text()
        for label in window.centralWidget().findChildren(QLabel)
    )


def test_conflict_refreshes_without_replaying_edit(desktop, monkeypatch):
    _, window = desktop
    dashboard(window)
    current = dict(window.state, revision=2)
    calls = []

    def send(op, **params):
        calls.append(op)
        if op == "delete":
            raise Error("conflict")
        return current

    monkeypatch.setattr(window.client, "send", send)
    window.send("delete", name="TEST_KEY")
    wait_for_request(window)
    assert calls == ["delete", "metadata"]
    assert window.state["revision"] == 2
    assert window.note.isVisible() and "not saved" in window.note.text()


def test_desktop_identity_and_window_controls(desktop):
    app, window = desktop
    assert app.desktopFileName() == app.applicationName() == "local-mcp"
    assert not window.windowIcon().isNull()
    assert window.windowFlags() & Qt.WindowType.WindowTitleHint
    assert window.windowFlags() & Qt.WindowType.WindowCloseButtonHint
    assert not window.windowFlags() & Qt.WindowType.FramelessWindowHint


@pytest.mark.parametrize("dev", [True, False])
def test_connect_agent(desktop, monkeypatch, dev):
    app, window = desktop
    monkeypatch.setattr(window, "dev", dev)
    monkeypatch.setattr(window, "confirm", lambda *args: True)
    dashboard(window)
    window.navigate("Clients")
    monkeypatch.setenv("LOCAL_MCP_TOKEN", "never-copy-this")
    copied = []
    monkeypatch.setattr(app.clipboard(), "setText", copied.append)

    def inspect_guide():
        guide = app.activeModalWidget()
        try:
            preview = guide.findChild(QPlainTextEdit)
            assert preview.isReadOnly()
            click(guide, "Copy JSON")
            assert copied[-1] == preview.toPlainText()
            instructions = " ".join(
                label.text() for label in guide.findChildren(QLabel)
            )
            assert "LOCAL_MCP_TOKEN" in instructions
            assert "never-copy-this" not in instructions
            if not dev:
                assert "My Agent" in instructions and "UID 1234" in instructions
        finally:
            guide.accept()

    QTimer.singleShot(0, inspect_guide)
    if dev:
        click(window.centralWidget(), "Connect agent")
    else:
        window.state["clients"]["id"] = {"label": "My Agent", "uid": 1234}
        window.connect_agent("id")
    assert json.loads(copied[0]) == {
        "mcpServers": {
            "local": {
                "command": str(Path(sys.executable).with_name("local-mcp"))
                if dev
                else "/usr/local/bin/local-mcp",
                "args": ["stdio", "--dev"] if dev else ["stdio"],
            }
        }
    }


@pytest.mark.parametrize("editing", [True, False])
def test_client_variable_selection(desktop, editing):
    from PySide6.QtWidgets import QTabWidget

    app, window = desktop
    dashboard(window)
    window.state["tools"] = {"one": ["TEST_KEY"], "two": ["TEST_KEY"]}
    if editing:
        window.state["clients"]["abc"] = {
            "label": "demo",
            "grants": ["one"],
            "variables": ["TEST_KEY"],
        }
    calls = []
    window.send = lambda op, **values: calls.append((op, values))

    def fill():
        form = app.activeModalWidget()
        if not editing:
            form.findChild(QLineEdit).setText("demo")
        picker = form.findChild(ToolPicker)
        picker.bulk(True)
        tabs = form.findChild(QTabWidget)
        tabs.setCurrentIndex(1)
        variables = form.findChild(ClientVariables)
        assert list(variables.rows) == ["TEST_KEY"]
        card = variables.rows["TEST_KEY"]
        assert card.mode == ("keep" if editing else None)
        assert "one, two" in card.usage.text()
        edit = card.input.edit
        assert not edit.text()
        click(card, "Custom value")
        assert edit.echoMode() == QLineEdit.EchoMode.Password
        edit.setText("custom-secret")
        if not editing:
            assert "1/1" in tabs.tabText(1)
        click(card, "Show")
        assert edit.displayText() == "custom-secret"
        tabs.setCurrentIndex(0)
        tabs.setCurrentIndex(1)
        assert edit.echoMode() == QLineEdit.EchoMode.Password
        assert edit.text() == "custom-secret"
        click(form, "Save permissions" if editing else "Create client")

    QTimer.singleShot(0, fill)
    window.client_form("abc" if editing else None)
    assert calls[0][1]["variables"] == {"TEST_KEY": "custom-secret"}


@pytest.mark.parametrize("creating", [False, True])
def test_preview_values_on_demand(desktop, creating):
    from concurrent.futures import Future

    from PySide6.QtWidgets import QTabWidget

    from local_mcp.permissions import ValuePreview

    app, window = desktop
    calls = []

    def fetch(name):
        calls.append(name)
        result = Future()
        result.set_result(dict(current="client-secret", template="global-secret"))
        return result

    tabs = QTabWidget(window)
    record = {} if creating else {"variables": ["KEY"], "grants": ["one"]}
    panel = ClientVariables(
        {"one": ["KEY"]}, ["KEY"], record, creating=creating, preview=fetch
    )
    panel.refresh(["one"])
    tabs.addTab(panel, "Variables")
    tabs.addTab(QLabel("Tools"), "Tools")
    tabs.resize(510, 350)
    tabs.show()
    app.processEvents()
    preview = panel.findChild(ValuePreview)
    assert not calls and not preview.details.isVisible()
    click(preview, "Show values")
    assert calls == ["KEY"]
    assert preview.details.isVisible()
    assert preview.fields["template"].text() == "global-secret"
    if creating:
        assert "current" not in preview.fields
        assert panel.rows["KEY"].mode is None
    else:
        assert preview.fields["current"].text() == "client-secret"
        assert panel.changes() == {}
    assert all(field.isReadOnly() for field in preview.fields.values())
    click(preview, "Hide values")
    assert all(not field.text() for field in preview.fields.values())
    click(preview, "Show values")
    preview.timer.timeout.emit()
    assert not preview.details.isVisible()
    click(preview, "Show values")
    tabs.setCurrentIndex(1)
    assert all(not field.text() for field in preview.fields.values())


def test_edit_variables_directly(desktop):
    app, window = desktop
    dashboard(window)
    window.state["tools"] = {"read": ["TEST_KEY"], "write": ["TEST_KEY"]}
    window.state["clients"]["abc"] = {
        "label": "Demo",
        "grants": ["read", "write"],
        "variables": ["TEST_KEY"],
    }
    calls = []
    window.send = lambda op, **values: calls.append((op, values))

    def edit():
        form = app.activeModalWidget()
        try:
            panel = form.findChild(ClientVariables)
            assert panel.isVisible()
            card = panel.rows["TEST_KEY"]
            click(card, "Custom value")
            card.input.edit.setText("discarded")
            click(card, "Unset")
            assert panel.changes() == {"variables": {"TEST_KEY": None}}
            click(card, "Keep current")
            assert panel.changes() == {}
            click(card, "Copy global")
            click(form, "Save permissions")
        finally:
            if form.isVisible():
                form.reject()

    QTimer.singleShot(0, edit)
    window.client_form("abc", show_variables=True)
    assert calls == [
        (
            "grants",
            {"id": "abc", "grants": ["read", "write"], "copy_templates": ["TEST_KEY"]},
        )
    ]


def test_long_variable_fits_narrow_dialog(desktop):
    app, window = desktop
    name = "A" * 96
    tool = "a" * 64
    panel = ClientVariables(
        {tool: [name]},
        [name],
        {"variables": [name], "grants": [tool]},
        creating=False,
        preview=None,
    )
    panel.resize(520, 300)
    panel.show()
    panel.refresh([tool])
    card = panel.rows[name]
    click(card, "Custom value")
    app.processEvents()
    assert panel.widget().width() <= panel.viewport().width()
    assert card.input.isVisible()
    panel.close()


@pytest.mark.parametrize("editing", [False, True])
def test_filesystem_group(desktop, monkeypatch, tmp_path, editing):
    from PySide6.QtWidgets import QFileDialog

    app, window = desktop
    dashboard(window)
    actions = ["delete_path", "list_directory", "read_file"]
    window.state["groups"] = dict.fromkeys(actions, "filesystem")
    window.state["tools"].update(dict.fromkeys(actions, ["FILESYSTEM_ROOT"]))
    window.state["clients"]["client"] = {"label": "agent", "grants": []}
    calls = []
    window.send = lambda op, **values: calls.append((op, values))
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )

    def fill():
        form = app.activeModalWidget()
        try:
            if not editing:
                form.findChild(QLineEdit).setText("agent")
            picker = form.findChild(ToolPicker)
            picker.search.setText("Filesystem")
            assert picker.model.rowCount() == 1
            group = picker.model.index(0)
            assert group.data().startswith("Filesystem")
            assert picker.list.isExpanded(group)
            assert picker.model.rowCount(group) == 3
            click_tool(picker, 1, group)
            click_tool(picker, 2, group)
            click(form, "Review variables")
            variables = form.findChild(ClientVariables)
            assert variables.isVisible()
            assert list(variables.rows) == ["FILESYSTEM_ROOT"]
            row = variables.rows["FILESYSTEM_ROOT"]
            row.input.edit.setText("/")
            with pytest.raises(ValueError):
                variables.changes()
            click(row, "Choose folder…")
            click(form, "Save permissions" if editing else "Create client")
        finally:
            if form.isVisible():
                form.reject()

    QTimer.singleShot(0, fill)
    window.client_form("client" if editing else None)
    assert len(calls) == 1
    assert calls[0][1]["grants"] == ["list_directory", "read_file"]
    assert calls[0][1]["variables"] == {"FILESYSTEM_ROOT": str(tmp_path)}


def test_permission_tree(desktop):
    from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

    app, _ = desktop
    actions = ["delete_path", "read_file"]
    picker = ToolPicker(
        [*actions, "other"], ["other"], groups=dict.fromkeys(actions, "filesystem")
    )
    picker.resize(600, 400)
    picker.show()
    app.processEvents()
    tree = picker.list
    model = picker.model
    group = model.index(0)
    role = Qt.ItemDataRole.CheckStateRole
    check = Qt.CheckState

    def checkbox():
        index = model.index(0)
        style = QStyleOptionViewItem()
        style.initFrom(tree)
        style.rect = tree.visualRect(index)
        tree.itemDelegate().initStyleOption(style, index)
        rect = tree.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, style, tree
        )
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())

    assert not tree.isExpanded(group)
    assert group.data(role) == check.Unchecked
    checkbox()
    assert group.data(role) == check.Checked
    assert picker.grants() == sorted(actions + ["other"])
    assert not tree.isExpanded(group)
    rect = tree.visualRect(group)
    arrow = rect.center()
    arrow.setX(rect.left() - tree.indentation() // 2)
    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=arrow)
    assert tree.isExpanded(group)
    click_tool(picker, 0, group)
    assert group.data(role) == check.PartiallyChecked
    assert picker.grants() == ["other", "read_file"]
    click_tool(picker, 0)
    assert not tree.isExpanded(group)
    checkbox()
    assert group.data(role) == check.Checked
    checkbox()
    assert picker.grants() == ["other"]
    picker.search.setText("read")
    assert tree.isExpanded(model.index(0))
    checkbox()
    assert picker.grants() == ["other", "read_file"]
    picker.search.clear()
    group = model.index(0)
    assert not tree.isExpanded(group)
    assert group.data(role) == check.PartiallyChecked
    tree.setCurrentIndex(group)
    QTest.keyClick(tree, Qt.Key.Key_Right)
    assert tree.isExpanded(group)
    QTest.keyClick(tree, Qt.Key.Key_Space)
    assert group.data(role) == check.Checked
    picker.only.click()
    checkbox()
    assert picker.grants() == ["other"]
    picker.only.click()
    assert tree.isExpanded(model.index(0))
    picker.close()
