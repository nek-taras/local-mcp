import subprocess
import sys
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from local_mcp import daemon, registry
from local_mcp.registry import RegistrationError, discover

SOURCE = '''
from pydantic import BaseModel, Field
from local_mcp.tools_api import ToolContext, ToolResult, tool

class Item(ToolResult):
    count: int

class Result(ToolResult):
    items: list[Item]

@tool(requires=("PRIVATE_KEY",), origin="https://private.example")
async def sample(ctx: ToolContext, text: str) -> Result:
    """Count items."""
    return Result(items=[])
'''


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("@tool", "# @tool"),
        ("@tool", "@tool()\n@tool"),
        ("sample(", "InvalidName("),
        ("async def", "def"),
        ("text: str", "text"),
        ("text: str", "text: bytes"),
        ("text: str", "text: str = 'SENTINEL'"),
        ("text: str", "*args: str"),
        ("text: str", "**kwargs: str"),
        ("ctx: ToolContext", "ctx: str"),
        ('"""Count items."""', ""),
        ("PRIVATE_KEY", "bad-key"),
        ("https://", "http://"),
        ("private.example", "private.example/path"),
        ("private.example", "private..example"),
        ("Item(ToolResult)", "Item(BaseModel)"),
        ("Result(ToolResult)", "Result(BaseModel)"),
        ("count: int", "count: int = 0"),
        (
            "count: int",
            """count: int = Field(json_schema_extra={"default":{"secret":"SENTINEL"}})""",
        ),
        ("items: list[Item]", "items: list[Item] = Field(default_factory=list)"),
        ("items: list[Item]", "items: list[Item] = Field(exclude=True)"),
        (
            "return Result(items=[])",
            "return Result(items=[])\n\n@tool()\nasync def another(): pass",
        ),
    ],
)
def test_invalid_module(tmp_path, old, new):
    (tmp_path / "sample.py").write_text(SOURCE.replace(old, new))
    with pytest.raises(RegistrationError, match=r"invalid_tool \(sample\)") as exc:
        discover(tmp_path, production=False)
    assert "SENTINEL" not in str(exc.value)


def test_imported_function(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "external").mkdir()
    (tmp_path / "external/__init__.py").write_text(SOURCE)
    (tmp_path / "sample.py").write_text("from external import sample")
    with pytest.raises(RegistrationError, match="defined here"):
        discover(tmp_path, production=False)


def test_schema_contract(tmp_path):
    (tmp_path / "sample.py").write_text(SOURCE)
    tool = discover(tmp_path, production=False)["sample"]
    schema = tool.schema()
    assert not any(
        s in str(schema) for s in ("ctx", "private.example", "PRIVATE_KEY", "default")
    )
    assert schema["inputSchema"]["required"] == ["text"]
    output = schema["outputSchema"]
    assert output["additionalProperties"] is False
    assert output["$defs"]["Item"]["additionalProperties"] is False
    assert output["$defs"]["Item"]["required"] == ["count"]
    valid = {"items": [{"count": 2}]}
    assert tool.output.model_validate(valid).model_dump(mode="json") == valid
    for bad in [
        dict(valid, extra=1),
        {"items": [{"count": "2"}]},
        {"items": [{"count": 2, "extra": 1}]},
    ]:
        with pytest.raises(ValidationError):
            tool.output.model_validate(bad)


@pytest.mark.parametrize("name", ["sample", "bad SENTINEL"])
def test_diagnostics(tmp_path, name, monkeypatch, capsys):
    folder = tmp_path / "tools"
    folder.mkdir()
    (folder / (name + ".py")).write_text('raise RuntimeError("SENTINEL")')
    result = subprocess.run(
        [sys.executable, "-m", "local_mcp.registry"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode and not result.stdout
    assert ("sample" if name == "sample" else "<invalid filename>") in result.stderr
    assert "Traceback" not in result.stderr and "SENTINEL" not in result.stderr

    async def startup():
        discover(folder, production=False)

    monkeypatch.setattr(daemon, "run", startup)
    with pytest.raises(SystemExit) as exc:
        daemon.main()
    assert str(exc.value) == result.stderr.strip()
    assert not capsys.readouterr().err


@pytest.mark.parametrize("uid,mode", [(1, 0o644), (0, 0o664), (0, 0o646)])
def test_installed_path(tmp_path, uid, mode, monkeypatch):
    monkeypatch.setattr(
        type(tmp_path), "lstat", lambda self: SimpleNamespace(st_uid=uid, st_mode=mode)
    )
    with pytest.raises(registry.Error, match="unsafe_path"):
        registry.trusted(tmp_path)


def test_external_tools(tmp_path, monkeypatch):
    folder = tmp_path / "private tools"
    monkeypatch.setenv("LOCAL_MCP_TOOLS_DIR", str(folder))
    with pytest.raises(registry.Error, match="directory"):
        registry.checkout_tools()
    folder.mkdir()
    with pytest.raises(registry.Error, match="No Python"):
        registry.checkout_tools()
    (folder / "sample.py").write_text(SOURCE)
    (folder / "README.md").write_text("Ignored")
    tools = registry.checkout_tools()
    assert {"count_words", "sample"} <= tools.keys()
    assert tools["sample"].description == "Count items."
    (folder / "count_words.py").write_text("raise SystemExit()")
    with pytest.raises(RegistrationError, match="duplicate module name"):
        registry.checkout_tools()


def test_grouped_tools(tmp_path):
    (tmp_path / "items.py").write_text(
        SOURCE
        + '''

def helper():
    return Result(items=[])

@tool()
async def empty(ctx: ToolContext) -> Result:
    """Return no items."""
    return helper()
'''
    )
    tools = discover(tmp_path, production=False)
    assert set(tools) == {"sample", "empty"}
    assert tools["sample"].requires == ("PRIVATE_KEY",)
    assert tools["empty"].requires == ()
    assert tools["empty"].schema()["description"] == "Return no items."
    assert tools["empty"].schema()["inputSchema"]["properties"] == {}
    assert tools["sample"].output is tools["empty"].output


def test_duplicate_tool_in_different_modules(tmp_path):
    (tmp_path / "items.py").write_text(SOURCE)
    (tmp_path / "other.py").write_text(SOURCE)
    with pytest.raises(RegistrationError, match="duplicate tool name: sample"):
        discover(tmp_path, production=False)


def test_duplicate_definition_in_module(tmp_path):
    (tmp_path / "items.py").write_text(SOURCE + SOURCE)
    with pytest.raises(RegistrationError, match="decoration failed"):
        discover(tmp_path, production=False)
