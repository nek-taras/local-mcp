import json
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QPushButton

from local_mcp.permissions import ToolPicker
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
            key, value = form.findChildren(QLineEdit)
            if name is None:
                key.setText("FILESYSTEM_ROOT")
            assert value.echoMode() == QLineEdit.EchoMode.Password
            assert not value.text()
            value.setText(path)
            click(form, "Normal text")
            assert value.displayText() == path
            click(form, "Password")
            assert value.displayText() != path and value.text() == path
            click(form, "Normal text")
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
        click(form, "Create client")

    QTimer.singleShot(0, fill)
    window.client_form()
    assert calls == [("create", {"label": "example", "uid": 1000, "grants": ["one"]})]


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


def click_tool(picker, row):
    rect = picker.list.visualRect(picker.model.index(row))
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
