import asyncio
import os
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from local_mcp.registry import discover
from local_mcp.service import Service
from local_mcp.tools_api import HTTP, ToolContext
from local_mcp.vault import HEADER, Error, Vault

password = "synthetic passphrase"
key = "sentinel-external-credential"
uid = 1099


async def test_vault(tmp_path, monkeypatch):
    v = Vault(tmp_path)
    await v.open(password, True)
    initial = v.path.read_bytes()
    await v.edit(0, lambda s: s.variables.update(API_KEY=key))
    saved = v.path.read_bytes()
    assert saved[HEADER : HEADER + 24] != initial[HEADER : HEADER + 24]
    assert key.encode() not in saved and password.encode() not in saved
    with pytest.raises(Error, match="conflict"):
        await v.edit(0, lambda s: None)
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError()

        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            await v.edit(1, lambda s: s.variables.clear())
    assert saved == v.path.read_bytes() and v.state.variables["API_KEY"] == key
    await v.edit(1, lambda s: None, (password, "another passphrase"))
    v.lock()
    with pytest.raises(Error):
        await v.open(password)
    await v.open("another passphrase")
    assert v.state.variables["API_KEY"] == key
    v.lock()
    for blob in [saved[:5], b"BAD" + saved[3:], saved[:-1] + bytes([saved[-1] ^ 1])]:
        v.path.write_bytes(blob)
        with pytest.raises(Error):
            await v.open(password)
        assert v.state is None
    v.path.unlink()
    assert v.status() == "recovery"
    with pytest.raises(Error):
        await v.open(password, True)


@pytest.fixture
async def service(tmp_path):
    s = Service(
        Vault(tmp_path), discover(Path("tests/fixtures"), production=False), {uid}
    )
    await s.admin("owner", "initialize", password=password)
    return s


async def provision(s):
    result = await s.admin(
        "owner", "create", revision=0, label="sample", uid=uid, grants=["get_title"]
    )
    return result["token"], next(iter(s.metadata()["clients"]))


async def test_policy(service, monkeypatch, caplog):
    s = service
    token, cid = await provision(s)
    assert (await s.agent(uid, "list", token))["tools"] == []
    for user, t in [(uid + 1, token), (uid, token + "x"), (uid, "bad")]:
        with pytest.raises(Error, match="unauthenticated"):
            await s.agent(user, "list", t)
    with pytest.raises(Error):
        await s.admin("other", "metadata")
    await s.admin("owner", "set", revision=1, name="ISSUES_KEY", value=key)
    assert key not in str(s.metadata()) and token not in str(s.metadata())
    listing = await s.agent(uid, "list", token)
    assert (
        s.metadata()["descriptions"]["get_title"] == listing["tools"][0]["description"]
    )
    assert "ISSUES_KEY" not in str(listing) and "ctx" not in str(listing)

    async def call(**args):
        return await s.agent(uid, "call", token, "get_title", args)

    for args in [{"issue": "1"}, {"issue": 1, "ctx": {}}, {}]:
        with pytest.raises(Error, match="invalid_input"):
            await call(**args)
    title = "safe"

    async def upstream(self, request):
        assert request.headers["Authorization"] == "Bearer " + key
        assert str(request.url) == "https://issues.example.com/issue/1"
        return httpx.Response(
            200, json={"title": title, "private": key}, request=request
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", upstream)
    assert await call(issue=1) == {"title": "safe"}
    title = key
    with pytest.raises(Error, match="execution_failed"):
        await call(issue=1)
    assert key not in caplog.text and token.encode() not in s.vault.path.read_bytes()
    new = await s.admin("owner", "rotate", revision=2, id=cid)
    with pytest.raises(Error):
        await call(issue=1)
    token = new["token"]
    await s.admin("owner", "grants", revision=3, id=cid, grants=[])
    with pytest.raises(Error, match="unavailable"):
        await call(issue=1)
    await s.admin("owner", "revoke", revision=4, id=cid)
    with pytest.raises(Error, match="unauthenticated"):
        await s.agent(uid, "list", token)
    s.disconnect("owner")
    assert s.vault.status() == "locked"


@pytest.mark.parametrize("op", ["revoke", "delete_client", "rotate", "grants"])
async def test_access_removed_during_call(service, monkeypatch, op):
    s = service
    token, cid = await provision(s)
    await s.admin("owner", "set", revision=1, name="ISSUES_KEY", value=key)
    started = asyncio.Event()
    done = asyncio.Event()

    async def wait(*a, **kw):
        started.set()
        await done.wait()
        return {"title": "late"}

    monkeypatch.setattr(HTTP, "get_json", wait)
    task = asyncio.create_task(s.agent(uid, "call", token, "get_title", {"issue": 1}))
    await asyncio.wait_for(started.wait(), 2)
    params = {"grants": []} if op == "grants" else {}
    await s.admin("owner", op, revision=2, id=cid, **params)
    done.set()
    expected = "unavailable" if op == "grants" else "unauthenticated"
    with pytest.raises(Error, match=expected):
        await task


async def test_boundaries(tmp_path):
    with pytest.raises(KeyError):
        ToolContext(HTTP(None), {}).secret("NO")
    for path in ["//evil.test", "https://evil.test", "/\\evil.test"]:
        with pytest.raises(Error):
            await HTTP("https://test.example").get_json(path, bearer=key)
    file = tmp_path / "bad.py"
    file.write_text("x=1")
    with pytest.raises(Error):
        discover(tmp_path, production=False)
    file.unlink()
    file.symlink_to(Path("tools/count_words.py").absolute())
    with pytest.raises(Error):
        discover(tmp_path, production=False)


@pytest.mark.parametrize("revoked", [False, True])
async def test_delete_client(service, revoked):
    token, cid = await provision(service)
    other = await service.admin(
        "owner", "create", revision=1, label="other", uid=uid, grants=[]
    )
    state = await service.admin(
        "owner", "set", revision=2, name="ISSUES_KEY", value=key
    )
    if revoked:
        state = await service.admin("owner", "revoke", revision=3, id=cid)
    with pytest.raises(Error, match="conflict"):
        await service.admin("owner", "delete_client", revision=0, id=cid)
    assert cid in service.metadata()["clients"]
    await service.admin("owner", "delete_client", revision=state["revision"], id=cid)
    assert cid not in service.metadata()["clients"]
    with pytest.raises(Error, match="unauthenticated"):
        await service.agent(uid, "list", token)
    service.disconnect("owner")
    await service.admin("new", "unlock", password=password)
    assert cid not in service.metadata()["clients"]
    assert service.vault.state.variables["ISSUES_KEY"] == key
    assert (await service.agent(uid, "list", other["token"]))["tools"] == []


async def test_reject_mutated_output(service, monkeypatch):
    token, _ = await provision(service)
    await service.admin("owner", "set", revision=1, name="ISSUES_KEY", value=key)
    original = service.registry["get_title"]

    async def bad_result(ctx, issue):
        return original.output(title="safe").model_copy(
            update={"unexpected": "private"}
        )

    monkeypatch.setattr(
        service, "registry", {"get_title": replace(original, fn=bad_result)}
    )
    with pytest.raises(Error, match="execution_failed"):
        await service.agent(uid, "call", token, "get_title", {"issue": 1})


async def test_independent_grants_across_registry_changes(service):
    first, _ = await provision(service)
    second = await service.admin(
        "owner", "create", revision=1, label="second", uid=uid, grants=[]
    )
    await service.admin("owner", "set", revision=2, name="ISSUES_KEY", value=key)
    original = service.registry
    service.disconnect("owner")
    for registry, expected in [
        (discover(Path("tools"), production=False), []),
        (original, ["get_title"]),
    ]:
        service = Service(Vault(service.vault.path.parent), registry, {uid})
        await service.admin("owner", "unlock", password=password)
        for token, names in [(first, expected), (second["token"], [])]:
            tools = (await service.agent(uid, "list", token))["tools"]
            assert [tool["name"] for tool in tools] == names
            assert token not in service.vault.state.model_dump_json()
            assert token not in str(service.metadata())
            with pytest.raises(Error, match="unavailable"):
                await service.agent(uid, "call", token, "count_words", {"text": "a"})
        with pytest.raises(Error, match="unavailable"):
            await service.agent(uid, "call", second["token"], "get_title", {"issue": 1})
        service.disconnect("owner")
