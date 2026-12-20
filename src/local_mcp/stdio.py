import asyncio
import json
import logging
import os
import sys

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from .ipc import request
from .vault import Error


async def serve(token, dev=False):
    server = Server("local-mcp")

    @server.list_tools()
    async def listing(req: types.ListToolsRequest):
        try:
            cursor = req.params.cursor if req and req.params else None
            page = await request(token, "list", dev=dev, cursor=cursor)
            return types.ListToolsResult(**page)
        except (OSError, EOFError, TimeoutError):
            raise Error("service_unavailable") from None

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        try:
            result = await request(
                token, "call", dev=dev, name=name, arguments=arguments
            )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(result))],
                structuredContent=result,
            )
        except Error:
            raise
        except Exception:
            raise Error("service_unavailable") from None

    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


def main():
    logging.disable(logging.CRITICAL)
    token = os.environ.pop("LOCAL_MCP_TOKEN", None)
    if sys.argv[1:] == ["dev"]:
        from .dev import main as run_dev

        return run_dev()
    dev = sys.argv[1:] == ["stdio", "--dev"]
    if (not dev and sys.argv[1:] != ["stdio"]) or not token:
        raise SystemExit("Expected local-mcp stdio with LOCAL_MCP_TOKEN")
    try:
        asyncio.run(serve(token, dev))
    except Exception:
        raise SystemExit("MCP connection failed") from None
