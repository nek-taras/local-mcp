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
        "owner", "create", revision=0, label="sample", uid=uid, grants=[]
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
    await s.admin(
        "owner",
        "grants",
        revision=1,
        id=cid,
        grants=["get_title"],
        variables={"ISSUES_KEY": key},
    )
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
    await s.admin(
        "owner",
        "grants",
        revision=1,
        id=cid,
        grants=["get_title"],
        variables={"ISSUES_KEY": key},
    )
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
    token, cid = await provision(service)
    await service.admin(
        "owner",
        "grants",
        revision=1,
        id=cid,
        grants=["get_title"],
        variables={"ISSUES_KEY": key},
    )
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
    first, cid = await provision(service)
    second = await service.admin(
        "owner", "create", revision=1, label="second", uid=uid, grants=[]
    )
    await service.admin(
        "owner",
        "grants",
        revision=2,
        id=cid,
        grants=["get_title"],
        variables={"ISSUES_KEY": key},
    )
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


async def test_client_template_isolation(service, monkeypatch):
    s = service
    grants = ["get_title"]
    await s.admin("owner", "set", revision=0, name="ISSUES_KEY", value=key)
    first = await s.admin(
        "owner",
        "create",
        revision=1,
        label="one",
        uid=uid,
        grants=grants,
        copy_templates=["ISSUES_KEY"],
    )
    custom = "client-only-key"
    second = await s.admin(
        "owner",
        "create",
        revision=2,
        label="two",
        uid=uid,
        grants=grants,
        variables={"ISSUES_KEY": custom},
    )
    cid = second["token"].split(".")[1]
    assert s.metadata()["clients"][cid]["variables"] == ["ISSUES_KEY"]
    assert (
        custom not in str(s.metadata())
        and custom.encode() not in s.vault.path.read_bytes()
    )
    await s.admin("owner", "set", revision=3, name="ISSUES_KEY", value="new-template")
    s.disconnect("owner")
    await s.admin("owner", "unlock", password=password)
    seen = []

    async def upstream(self, path, *, bearer):
        seen.append(bearer)
        return {"title": "safe"}

    monkeypatch.setattr(HTTP, "get_json", upstream)

    async def call(client):
        return await s.agent(uid, "call", client["token"], "get_title", {"issue": 1})

    await call(first)
    await call(second)
    assert seen == [key, custom]
    with pytest.raises(Error, match="invalid_input"):
        await s.admin(
            "owner",
            "grants",
            revision=4,
            id=cid,
            grants=grants,
            variables={"UNUSED": "bad"},
        )
    await s.admin(
        "owner",
        "grants",
        revision=4,
        id=cid,
        grants=grants,
        variables={"ISSUES_KEY": None},
    )
    await s.admin("owner", "grants", revision=5, id=cid, grants=grants)
    assert not (await s.agent(uid, "list", second["token"]))["tools"]
    await s.admin(
        "owner",
        "grants",
        revision=6,
        id=cid,
        grants=grants,
        copy_templates=["ISSUES_KEY"],
    )
    await s.admin("owner", "delete", revision=7, name="ISSUES_KEY")
    await call(first)
    await call(second)
    assert seen[-2:] == [key, "new-template"]
    await s.admin("owner", "grants", revision=8, id=cid, grants=[])
    assert not s.metadata()["clients"][cid]["variables"]


async def test_legacy_client_migration(service):
    from nacl.secret import Aead

    token, cid = await provision(service)
    vault = service.vault
    vault.state.clients[cid].grants = ["get_title"]
    vault.state.variables.update(ISSUES_KEY=key, OTHER="unrelated")
    legacy = vault.state.model_dump_json(exclude={"clients": {cid: {"variables"}}})
    vault.path.write_bytes(
        vault.header + Aead(vault.key).encrypt(legacy.encode(), vault.header)
    )
    service.disconnect("owner")
    await service.admin("owner", "unlock", password=password)
    await service.admin("owner", "delete", revision=1, name="ISSUES_KEY")
    service.disconnect("owner")
    await service.admin("owner", "unlock", password=password)
    assert vault.state.clients[cid].variables == {"ISSUES_KEY": key}
    assert (await service.agent(uid, "list", token))["tools"]


async def test_create_requires_every_variable(service):
    original = service.registry["get_title"]
    service.registry = {
        "get_title": replace(original, requires=("ISSUES_KEY", "SECOND"))
    }
    await service.admin("owner", "set", revision=0, name="ISSUES_KEY", value=key)

    async def create(**choices):
        return await service.admin(
            "owner",
            "create",
            revision=1,
            label="test",
            uid=uid,
            grants=["get_title"],
            **choices,
        )

    for choices in [
        {},
        {"variables": {"SECOND": "custom"}},
        {"copy_templates": ["ISSUES_KEY"], "variables": {"SECOND": None}},
        {"copy_templates": ["ISSUES_KEY", "SECOND"]},
    ]:
        with pytest.raises(Error, match="invalid_input"):
            await create(**choices)
        assert not service.vault.state.clients
        assert service.vault.state.revision == 1
    await create(copy_templates=["ISSUES_KEY"], variables={"SECOND": "custom"})
    client = next(iter(service.vault.state.clients.values()))
    assert client.variables == {"ISSUES_KEY": key, "SECOND": "custom"}
