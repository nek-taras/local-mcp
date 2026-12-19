import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from local_mcp import ipc
from local_mcp.dev import instance
from local_mcp.vault import Error


async def test_stdio(tmp_path, monkeypatch):
    user = os.getuid()
    if not user:
        pytest.skip("requires unprivileged account")
    monkeypatch.setenv("HOME", str(tmp_path))
    async with instance() as service:
        with pytest.raises(Error, match="already running"):
            async with instance():
                pytest.fail()
        await exercise_client(user, service)
    assert not (ipc.dev_root() / "agent.sock").exists()


async def exercise_client(user, service):
    client = ipc.Admin(dev=True)

    async def send(op, **params):
        return await asyncio.to_thread(client.send, op, **params)

    try:
        assert (await send("status"))["status"] == "setup"
        await send("initialize", password="synthetic")
        response = await send(
            "create", label="test", revision=0, uid=user, grants=["count_words"]
        )
        token = response["token"]
        with pytest.raises(Error):
            await ipc.request(token, "metadata", dev=True)
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("local-mcp")),
            args=["stdio", "--dev"],
            env={"LOCAL_MCP_TOKEN": token, "HOME": os.environ["HOME"]},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            assert [t.name for t in (await session.list_tools()).tools] == [
                "count_words"
            ]
            result = await session.call_tool("count_words", {"text": "hello world"})
            assert result.structuredContent == {"count": 2}
            await send("revoke", revision=1, id=next(iter(response["clients"])))
            assert (await session.call_tool("count_words", {"text": "one"})).isError
        client.close()
        await asyncio.sleep(0.05)
        assert service.vault.status() == "locked"
    finally:
        client.close()


def test_protocol():
    with pytest.raises(Error):
        ipc.frame("x" * ipc.LIMIT)
    with pytest.raises(Error):
        ipc.unique([("op", 1), ("op", 2)])
    with pytest.raises(Error):
        ipc.length(bytes(4))
