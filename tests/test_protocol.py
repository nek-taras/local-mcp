import asyncio
import logging
import os
import re
import struct
from dataclasses import replace

import pytest

from local_mcp import daemon, ipc, protocol
from local_mcp.dev import instance
from local_mcp.vault import Error

USER = os.getuid()
pytestmark = pytest.mark.skipif(
    not USER, reason="development sockets require regular user"
)


@pytest.fixture
async def server(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    async with instance() as service:
        yield service


async def connect(role):
    return await asyncio.open_unix_connection(ipc.dev_root() / f"{role}.sock")


async def exchange(role, raw):
    reader, writer = await connect(role)
    try:
        writer.write(raw)
        await writer.drain()
        response = await ipc.read(reader)
        assert response["version"] == protocol.VERSION
        assert re.fullmatch("[0-9a-f]{32}", response["request_id"])
        return response
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize(
    "role,message,code",
    [
        ("admin", dict(op="status"), "unsupported_version"),
        ("admin", dict(version=True, op="status"), "unsupported_version"),
        ("agent", dict(version=999, op="list", token="x"), "unsupported_version"),
        (
            "admin",
            dict(version=protocol.VERSION, op="list", token="x"),
            "invalid_operation",
        ),
        (
            "agent",
            dict(version=protocol.VERSION, op="unlock", password="x"),
            "invalid_operation",
        ),
        (
            "agent",
            dict(version=protocol.VERSION, op="list", token="x", request_id="SENTINEL"),
            "invalid_input",
        ),
        (
            "agent",
            dict(
                version=protocol.VERSION,
                op="call",
                token="x",
                name="test",
                arguments=[],
            ),
            "invalid_input",
        ),
        (
            "admin",
            dict(version=protocol.VERSION, op="initialize", password=1),
            "invalid_input",
        ),
        (
            "admin",
            dict(
                version=protocol.VERSION,
                op="create",
                label="test",
                revision=0,
                uid=True,
                grants=[],
            ),
            "invalid_input",
        ),
        (
            "admin",
            dict(
                version=protocol.VERSION,
                op="set",
                revision=False,
                name="KEY",
                value="x",
            ),
            "invalid_input",
        ),
        (
            "admin",
            dict(
                version=protocol.VERSION, op="delete", revision=0, name="KEY", value="x"
            ),
            "invalid_input",
        ),
    ],
)
async def test_bad_request(server, role, message, code):
    reply = await exchange(role, ipc.frame(message))
    assert reply == protocol.failure(reply["request_id"], code)
    assert server.owner is None


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b"\xff",
        b'{"op":1,"op":2}',
        b'{"x":NaN}',
        b'{"x":1e500}',
        b'{"x":Infinity}',
    ],
)
async def test_bad_json(server, raw):
    reply = await exchange("agent", struct.pack("!I", len(raw)) + raw)
    assert reply["error"] == "invalid_input"


async def test_frame_bounds(server):
    for size in [0, ipc.LIMIT + 1]:
        reply = await exchange("admin", struct.pack("!I", size))
        assert reply["error"] == "too_large"
    for partial in [
        b"\x00",
        ipc.frame(dict(version=protocol.VERSION, op="status"))[:-1],
    ]:
        reader, writer = await connect("admin")
        writer.write(partial)
        writer.write_eof()
        assert await asyncio.wait_for(reader.read(), 1) == b""
        writer.close()
    reader, writer = await connect("agent")
    writer.write(b"\x00")
    assert await asyncio.wait_for(reader.read(), 7) == b""
    writer.close()


@pytest.mark.parametrize("role", ["admin", "agent"])
async def test_reject_peer_before_read(server, role, monkeypatch):
    monkeypatch.setattr(daemon, "uid", lambda sock: USER + 1)
    reader, writer = await connect(role)
    assert await asyncio.wait_for(reader.read(), 1) == b""
    writer.close()


def test_bad_responses():
    valid = protocol.success("a" * 32, "status", dict(status="setup"))
    for changes in [
        dict(version=True),
        dict(version=999),
        dict(request_id="x"),
        dict(extra=1),
        dict(error="busy"),
        dict(result={"status": "setup", "token": "x"}),
        dict(result=[]),
    ]:
        with pytest.raises(Error):
            protocol.unwrap(valid | changes, "status")
    with pytest.raises(Error, match="invalid_response"):
        protocol.unwrap(
            dict(version=protocol.VERSION, request_id="a" * 32, error="SENTINEL"),
            "call",
        )
    with pytest.raises(Error, match="invalid_response"):
        protocol.success("a" * 32, "list", [dict(name="test")])


async def test_disconnect_during_unlock(server, monkeypatch):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def pending(password, create):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(server.vault, "open", pending)
    _, writer = await connect("admin")
    writer.write(
        ipc.frame(dict(version=protocol.VERSION, op="unlock", password="synthetic"))
    )
    await asyncio.wait_for(started.wait(), 1)
    writer.close()
    await asyncio.wait_for(cancelled.wait(), 1)
    assert server.owner is server.vault.state is None


async def test_calls_and_lock(server, monkeypatch, caplog):
    admin = ipc.Admin(dev=True)

    async def send(op, **params):
        return await asyncio.to_thread(admin.send, op, **params)

    try:
        await send("initialize", password="synthetic")
        created = await send(
            "create", revision=0, uid=USER, label="test", grants=["count_words"]
        )
        token = created["token"]
        raw = ipc.frame(
            dict(
                version=protocol.VERSION,
                op="call",
                token=token,
                name="count_words",
                arguments=dict(text="hello"),
            )
        )
        caplog.set_level(logging.INFO)
        reply = await exchange("agent", raw)
        assert reply["result"] == dict(count=1)
        assert "request=" + reply["request_id"] in caplog.text
        started = asyncio.Event()

        async def slow(ctx, text):
            started.set()
            await asyncio.Future()

        tool = server.registry["count_words"]
        monkeypatch.setattr(server, "registry", {"count_words": replace(tool, fn=slow)})
        pending = asyncio.create_task(exchange("agent", raw))
        await asyncio.wait_for(started.wait(), 2)
        await send("lock")
        failure = await asyncio.wait_for(pending, 2)
        assert failure["error"] == "cancelled"
        assert any(
            "request=" + failure["request_id"] in record.message
            and "outcome=cancelled" in record.message
            for record in caplog.records
        )
        assert failure["request_id"] != reply["request_id"]
        assert not server.calls and token not in caplog.text
    finally:
        admin.close()


async def test_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    admin = ipc.Admin(dev=True)
    async with instance():
        await asyncio.to_thread(admin.send, "initialize", password="synthetic")
        info = await asyncio.to_thread(
            admin.send, "create", revision=0, label="test", uid=USER, grants=[]
        )
        admin.close()
    async with instance():
        with pytest.raises(Error, match="locked"):
            await ipc.request(info["token"], "list", dev=True)
        try:
            await asyncio.to_thread(admin.send, "unlock", password="synthetic")
            assert (await ipc.request(info["token"], "list", dev=True))["tools"] == []
        finally:
            admin.close()


async def test_swapped_systemd_endpoints(tmp_path, monkeypatch):
    config = tmp_path / "configuration"
    config.write_text('{"operator": 51, "agents": [52]}')
    monkeypatch.setattr(
        daemon, "Path", lambda path: config if path.endswith(".json") else tmp_path
    )
    monkeypatch.setattr(daemon, "trusted", lambda path: None)
    monkeypatch.setattr(daemon, "discover", lambda path: {})
    monkeypatch.setenv("LISTEN_PID", str(os.getpid()))
    monkeypatch.setenv("LISTEN_FDS", "2")
    monkeypatch.setenv("LISTEN_FDNAMES", "agent:admin")

    class WrongSocket:
        def getsockname(self):
            return str(ipc.ROOT / "admin.sock")

    monkeypatch.setattr(daemon.socket, "socket", lambda fileno: WrongSocket())
    with pytest.raises(Error, match="invalid_sockets"):
        await daemon.run()


async def test_variable_preview_is_private_to_unlocked_operator(server, caplog):
    admin = ipc.Admin(dev=True)
    caplog.set_level(logging.INFO)

    async def send(op, **params):
        return await asyncio.to_thread(admin.send, op, **params)

    try:
        await send("initialize", password="synthetic")
        await send("set", revision=0, name="FILESYSTEM_ROOT", value="/template-secret")
        created = await send(
            "create",
            revision=1,
            uid=USER,
            label="test",
            grants=["list_directory"],
            variables={"FILESYSTEM_ROOT": "/client-secret"},
        )
        assert "-secret" not in str(created)
        cid = next(iter(created["clients"]))
        params = dict(name="FILESYSTEM_ROOT", revision=2)
        assert await send("preview_variable", **params) == dict(
            current=None, template="/template-secret"
        )
        assert await send("preview_variable", id=cid, **params) == dict(
            current="/client-secret", template="/template-secret"
        )
        assert server.vault.state.revision == 2
        assert "-secret" not in caplog.text
        assert any(
            "op=preview_variable" in line and "committed=0" in line
            for line in caplog.messages
        )
        with pytest.raises(Error, match="conflict"):
            await send("preview_variable", revision=1, name="FILESYSTEM_ROOT", id=cid)
        raw = ipc.frame(
            dict(version=protocol.VERSION, op="preview_variable", id=cid, **params)
        )
        for role, error in (("agent", "invalid_operation"), ("admin", "locked")):
            assert (await exchange(role, raw))["error"] == error
        await send("lock")
        with pytest.raises(Error, match="locked"):
            await send("preview_variable", id=cid, **params)
    finally:
        admin.close()
