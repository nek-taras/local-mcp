from pydantic import BaseModel

from local_mcp.tools_api import ToolContext, tool


class Title(BaseModel):
    title: str


@tool(requires=("ISSUES_KEY",), origin="https://issues.example.com")
async def get_title(ctx: ToolContext, issue: int) -> Title:
    """Read an issue title."""
    data = await ctx.http.get_json(f"/issue/{issue}", bearer=ctx.secret("ISSUES_KEY"))
    return Title(title=data["title"])
