import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError

from local_mcp import ipc, protocol
from local_mcp.dev import instance
from local_mcp.pagination import DiscoveryPages
from local_mcp.vault import Error

USER = os.getuid()


def definition(schema, name):
    return SimpleNamespace(
        description=schema["description"],
        group=None,
        requires=(),
        schema=lambda: schema | {"name": name},
    )


def test_exact_frame(monkeypatch):
    pages = DiscoveryPages()
    schema = dict(description="é" * 80, inputSchema={}, outputSchema={})
    tools = {name: definition(schema, name) for name in ("b", "a")}
    example = dict(tools=[tools["a"].schema()], nextCursor=pages.cursor("test", 1))
    size = len(ipc.encode(protocol.success("0" * 32, "list", example)))
    monkeypatch.setattr(ipc, "LIMIT", size)
    page = pages.page("test", tools, None)
    assert page == example
    assert len(ipc.frame(protocol.success("1" * 32, "list", page))) == size + 4
    assert pages.page("test", tools, page["nextCursor"]) == dict(
        tools=[tools["b"].schema()], nextCursor=None
    )
    with pytest.raises(Error, match="invalid_cursor"):
        DiscoveryPages().page("test", tools, page["nextCursor"])
    monkeypatch.setattr(ipc, "LIMIT", size - 1)
    with pytest.raises(Error, match="too_large"):
        pages.page("test", tools, None)
    with pytest.raises(Error, match="too_large"):
        pages.page(
            "test", {"a": definition(schema | {"description": "x" * size}, "a")}, None
        )


@pytest.mark.skipif(not USER, reason="regular user required")
async def test_large_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    async with instance() as service:
        schema = service.registry["count_words"].schema()
        names = [f"tool_{i:05d}" for i in range(5002)]
        service.registry = {
            name: definition(schema, name) for name in reversed(names + ["hidden"])
        }
        admin = ipc.Admin(dev=True)

        async def send(op, **params):
            return await asyncio.to_thread(admin.send, op, **params)

        try:
            await send("initialize", password="synthetic")
            first = await send(
                "create", revision=0, label="first", uid=USER, grants=names
            )
            cid = next(iter(first["clients"]))
            second = await send(
                "create", revision=1, label="second", uid=USER, grants=names
            )
            params = StdioServerParameters(
                command=str(Path(sys.executable).with_name("local-mcp")),
                args=["stdio", "--dev"],
                env={"LOCAL_MCP_TOKEN": first["token"], "HOME": str(tmp_path)},
            )
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                result = await session.list_tools()
                cursor = result.nextCursor
                assert cursor
                found = [tool.name for tool in result.tools]
                while result.nextCursor:
                    result = await session.list_tools(
                        params=types.PaginatedRequestParams(cursor=result.nextCursor)
                    )
                    assert result.tools
                    found.extend(t.name for t in result.tools)
                    assert len(found) <= len(names)
                assert found == names
                assert result.nextCursor is None
                for token, bad in [
                    (second["token"], cursor),
                    (first["token"], "bad"),
                    (first["token"], cursor[:-1] + "z"),
                ]:
                    with pytest.raises(Error, match="invalid_cursor"):
                        await ipc.request(token, "list", dev=True, cursor=bad)
                await send("grants", revision=2, id=cid, grants=names[1:])
                with pytest.raises(McpError, match="invalid_cursor"):
                    await session.list_tools(
                        params=types.PaginatedRequestParams(cursor=cursor)
                    )
                fresh = await session.list_tools()
                assert fresh.tools[0].name == names[1]
                await send("revoke", revision=3, id=cid)
                with pytest.raises(McpError, match="unauthenticated"):
                    await session.list_tools(
                        params=types.PaginatedRequestParams(cursor=fresh.nextCursor)
                    )
        finally:
            admin.close()


@pytest.mark.skipif(not USER, reason="regular user required")
async def test_large_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    async with instance() as service:
        names = [f"tool_{i:055d}" for i in range(5002)]
        tool = service.registry["count_words"]
        # The tool catalog alone exceeds a frame, even before any grants.
        service.registry = dict.fromkeys(names, tool)
        service.registry["large_dependencies"] = SimpleNamespace(
            description="Large dependencies",
            group=None,
            requires=tuple(f"KEY_{i:076d}" for i in range(13000)),
        )
        admin = ipc.Admin(dev=True)

        async def send(op, **params):
            return await asyncio.to_thread(admin.send, op, **params)

        try:
            await send("initialize", password="synthetic")
            assert len(ipc.encode(service.metadata()["tools"])) > ipc.LIMIT
            for revision in range(4):
                result = await send(
                    "create", revision=revision, label="sample", uid=USER, grants=names
                )
                assert result["token"].startswith("lm1.")
            assert len(ipc.encode(service.metadata()["clients"])) > ipc.LIMIT
            cid = next(iter(result["clients"]))
            await send("lock")
            restored = await send("unlock", password="synthetic")
            assert restored == service.metadata()
            partial = await asyncio.to_thread(admin.exchange, "metadata")
            assert partial["nextCursor"]
            rotated = await send("rotate", revision=4, id=cid)
            assert rotated["token"].startswith(f"lm1.{cid}.")
            assert rotated["clients"][cid]["grants"] == names
            with pytest.raises(Error, match="invalid_cursor"):
                await asyncio.to_thread(
                    admin.exchange, "metadata", cursor=partial["nextCursor"]
                )
            assert (await send("set", revision=5, name="KEY", value="safe"))[
                "variables"
            ] == ["KEY"]

            def failed_refresh():
                raise ConnectionError()

            monkeypatch.setattr(admin, "metadata", failed_refresh)
            committed = await send("rotate", revision=6, id=cid)
            assert committed["refresh_failed"] and committed["revision"] == 7
            assert committed["token"].startswith(f"lm1.{cid}.")
        finally:
            admin.close()
