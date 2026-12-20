import json
import subprocess
import sys
from pathlib import Path

import pytest

from local_mcp import daemon, registry
from local_mcp.vault import Error


def test_install_preserves_directory(tmp_path, monkeypatch):
    path = tmp_path / "config.json"

    def configure(operator, *agents):
        return json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "scripts/service_config.py",
                    path,
                    operator,
                    *agents,
                ]
            )
        )

    settings = configure("1000", "1001")
    assert settings == {"operator": 1000, "agents": [1001], "LOCAL_MCP_TOOLS_DIR": ""}
    settings["LOCAL_MCP_TOOLS_DIR"] = "/etc/local-mcp/extra tools"
    path.write_text(json.dumps(settings))
    updated = configure("1003", "1004", "1005")
    assert updated == settings | {"operator": 1003, "agents": [1004, 1005]}
    monkeypatch.setattr(
        daemon, "discover", lambda *folders, production=True: (folders, production)
    )
    bundled = Path("/opt/local-mcp/tools")
    assert daemon.service_tools({}) == ((bundled,), True)
    assert daemon.service_tools(updated) == (
        (bundled, Path("/etc/local-mcp/extra tools")),
        True,
    )


@pytest.mark.parametrize(
    "value", [None, False, 1, [], "relative", "/", "/bad/../tools", "/bad\x00dir"]
)
def test_invalid_service_directory(value):
    with pytest.raises(Error, match="invalid_tools_directory"):
        daemon.service_tools({"LOCAL_MCP_TOOLS_DIR": value})


def test_untrusted_service_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(
        daemon, "discover", lambda base, extra: registry.discover(extra)
    )
    with pytest.raises(Error, match="unsafe_path"):
        daemon.service_tools({"LOCAL_MCP_TOOLS_DIR": str(tmp_path)})


def test_service_loads_both_directories(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    private = tmp_path / "private tools"
    bundled.mkdir()
    private.mkdir()
    public_tool = bundled / "count_words.py"
    public_tool.write_bytes(Path("tools/count_words.py").read_bytes())
    extra_tool = private / "get_title.py"
    extra_tool.write_bytes(Path("tests/fixtures/get_title.py").read_bytes())
    checked = []
    monkeypatch.setattr(registry, "trusted", checked.append)
    monkeypatch.setattr(
        daemon,
        "Path",
        lambda path: bundled if path == "/opt/local-mcp/tools" else Path(path),
    )
    config = {"LOCAL_MCP_TOOLS_DIR": str(private)}
    assert set(daemon.service_tools(config)) == {"count_words", "get_title"}
    assert checked == [bundled, public_tool, private, extra_tool]
    extra_tool.write_bytes(public_tool.read_bytes())
    with pytest.raises(registry.RegistrationError, match="duplicate tool name"):
        daemon.service_tools(config)
