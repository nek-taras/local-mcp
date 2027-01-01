import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_mcp.registry import discover
from local_mcp.service import Service, digest
from local_mcp.vault import Client, Error, State

TOOLS = discover(Path(__file__).resolve().parents[1] / "tools", production=False)
FILESYSTEM_TOOLS = {
    "list_directory",
    "create_directory",
    "create_file",
    "read_file",
    "update_file",
    "delete_path",
}
TOKEN = "lm1.test.synthetic"
UID = 1234


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "test root"
    root.mkdir()
    state = State(
        clients={
            "test": Client(
                uid=UID,
                variables={"FILESYSTEM_ROOT": str(root)},
                grants=sorted(FILESYSTEM_TOOLS),
                label="test",
                digest=digest(TOKEN),
                created=0,
                revoked=False,
            )
        },
    )
    service = Service(SimpleNamespace(state=state, generation=0), TOOLS, {UID})

    async def call(name, path, **args):
        return await service.agent(UID, "call", TOKEN, name, {"path": path, **args})

    return root, state, service, call


@pytest.mark.asyncio
async def test_crud(workspace):
    root, _, _, call = workspace
    await call("create_directory", "notes")
    path = "notes/текст.txt"
    await call("create_file", path, content="first")
    assert await call("list_directory", ".") == {"entries": ["notes/"]}
    assert await call("list_directory", "notes") == {"entries": ["текст.txt"]}
    with pytest.raises(Error):
        await call("create_file", path, content="duplicate")
    assert await call("read_file", path) == {"content": "first"}
    await call("update_file", path, content="Привіт!\n")
    assert (root / path).read_text() == "Привіт!\n"
    with pytest.raises(Error):
        await call("delete_path", "notes")
    await call("delete_path", path)
    with pytest.raises(Error):
        await call("update_file", path, content="")
    await call("delete_path", "notes")
    assert not list(root.iterdir())


@pytest.mark.asyncio
async def test_grants(workspace):
    root, state, service, call = workspace
    assert service.metadata()["groups"] == dict.fromkeys(FILESYSTEM_TOOLS, "filesystem")
    listing = await service.agent(UID, "list", TOKEN)
    assert {t["name"] for t in listing["tools"]} == FILESYSTEM_TOOLS
    state.clients["test"].grants = ["list_directory"]
    listing = await service.agent(UID, "list", TOKEN)
    assert [t["name"] for t in listing["tools"]] == ["list_directory"]
    assert str(root) not in str(listing)
    with pytest.raises(Error, match="unavailable"):
        await call("create_file", "no", content="")
    state.clients["test"].grants = sorted(FILESYSTEM_TOOLS)
    state.clients["test"].variables.clear()
    assert not (await service.agent(UID, "list", TOKEN))["tools"]


@pytest.mark.asyncio
async def test_boundaries(workspace):
    root, state, _, call = workspace
    outside = root.parent / "outside"
    outside.write_text("untouched")
    (root / "escape").symlink_to(root.parent)
    (root / "link").symlink_to(outside)
    (root / "hard").hardlink_to(outside)
    os.mkfifo(root / "pipe")
    for path in [
        "",
        "..",
        "../outside",
        str(outside),
        "escape/outside",
        "link",
        "hard",
        "pipe",
        "x//y",
        "./x",
        ".mcp-tmp",
        "a\x00b",
    ]:
        for name in FILESYSTEM_TOOLS:
            args = {"content": "bad"} if name in ("create_file", "update_file") else {}
            with pytest.raises(Error, match="execution_failed"):
                await call(name, path, **args)
    assert outside.read_text() == "untouched"
    assert await call("list_directory", ".") == {"entries": []}
    for bad in ["/", "relative", str(root / "escape"), str(root / "missing")]:
        state.clients["test"].variables["FILESYSTEM_ROOT"] = bad
        with pytest.raises(Error):
            await call("list_directory", ".")


@pytest.mark.asyncio
async def test_limits_and_concurrent_create(workspace):
    root, _, _, call = workspace
    results = await asyncio.gather(
        *(call("create_file", "a", content=str(i)) for i in range(4)),
        return_exceptions=True,
    )
    assert results.count({"success": True}) == 1
    with pytest.raises(Error):
        await call("update_file", "a", content="é" * 32769)
    assert (root / "a").stat().st_size == 1
    (root / "a").write_bytes(b"x" * 65537)
    with pytest.raises(Error):
        await call("read_file", "a")
