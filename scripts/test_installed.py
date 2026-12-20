"""Run as the dedicated agent using the installed Python environment."""

import asyncio
import errno
import getpass
import json
import os
import socket
import warnings
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def check_account():
    config = json.loads(Path("/etc/local-mcp/config.json").read_text())
    if os.getuid() not in config["agents"]:
        raise SystemExit("Select an installed agent account.")
    with socket.socket(socket.AF_UNIX) as sock:
        if sock.connect_ex("/run/local-mcp/admin.sock") != errno.EACCES:
            raise SystemExit("Expected permission denied on the admin socket.")
    if os.access("/var/lib/local-mcp", os.R_OK | os.X_OK) or os.access(
        "/opt/local-mcp/tools", os.W_OK
    ):
        raise SystemExit("Unexpected vault or tool directory permissions.")
    print(f"PASS Agent UID {os.getuid()} and filesystem permissions")


async def exercise(server):
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        page = await client.list_tools()
        if page.nextCursor or [tool.name for tool in page.tools] != ["count_words"]:
            raise ValueError("unexpected grants")
        print("PASS Only count_words is available")
        result = await client.call_tool("count_words", {"text": "hello world"})
        if result.isError or result.structuredContent != {"count": 2}:
            raise ValueError("unexpected word count")
        print("PASS count_words returned 2")
        invalid = await client.call_tool("count_words", {"text": 123})
        if not invalid.isError:
            raise ValueError("invalid input accepted")
        print("PASS Invalid input rejected")


if __name__ == "__main__":
    check_account()
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        token = getpass.getpass("Temporary Local MCP client token (hidden): ")
    except getpass.GetPassWarning:
        raise SystemExit("Run from an interactive terminal.") from None
    if not token.startswith("lm1."):
        raise SystemExit("Expected a Local MCP client token.")
    server = StdioServerParameters(
        command="/usr/local/bin/local-mcp",
        args=["stdio"],
        env={"LOCAL_MCP_TOKEN": token},
    )
    try:
        asyncio.run(asyncio.wait_for(exercise(server), timeout=30))
    except Exception:
        raise SystemExit(
            "Test failed. Check the vault is unlocked, the token and grants, "
            "then inspect make logs as the operator."
        ) from None
