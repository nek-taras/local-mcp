from local_mcp.tools_api import ToolContext, ToolResult, tool


class WordCount(ToolResult):
    count: int


@tool()
async def count_words(ctx: ToolContext, text: str) -> WordCount:
    """Count whitespace-separated words."""
    return WordCount(count=len(text.split()))
