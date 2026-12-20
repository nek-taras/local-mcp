"""Pack the reviewed release payload without checkout data or private modules."""

import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_TOOLS = ("count_words.py", "filesystem.py")


def stage_release(stage):
    for item in (
        "scripts/install",
        "scripts/uninstall",
        "scripts/service_config.py",
        "packaging/local-mcp",
        "packaging/local-mcp-ui",
        "packaging/local-mcp.desktop",
        "packaging/systemd/local-mcp.service",
        "packaging/systemd/local-mcp-admin.socket",
        "packaging/systemd/local-mcp-agent.socket",
        "build/local-mcp.svg",
        "build/env/pyvenv.cfg",
        *(f"tools/{name}" for name in PUBLIC_TOOLS),
    ):
        src = ROOT / item
        if src.is_symlink() or not src.is_file():
            raise SystemExit(f"Expected a regular release file: {item}")
        (stage / item).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, stage / item)

    for command in (
        "packaging/local-mcp",
        "packaging/local-mcp-ui",
        "scripts/install",
        "scripts/uninstall",
    ):
        (stage / command).chmod(0o755)

    env = stage / "build/env"
    shutil.copytree(
        ROOT / "build/env/lib",
        env / "lib",
        symlinks=True,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "direct_url.json", "uv_cache.json"
        ),
    )
    # Use the host's interpreter. The native wrappers invoke these scripts with -I.
    (env / "bin").mkdir()
    (env / "bin/python").symlink_to("/usr/bin/python3")
    for name in ("local-mcp", "local-mcpd", "local-mcp-ui"):
        script = (ROOT / "build/env/bin" / name).read_text()
        target = env / "bin" / name
        target.write_text("#!/usr/bin/python3\n" + script.split("\n", 1)[1])
        target.chmod(0o755)

    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    metadata = (ROOT / "packaging/snap/snap.yaml").read_text()
    (stage / "meta").mkdir()
    (stage / "meta/snap.yaml").write_text(
        metadata.replace("@VERSION@", version).replace("@ARCH@", arch)
    )


def main():
    if not shutil.which("snap") or not shutil.which("mksquashfs"):
        raise SystemExit("Install snapd and squashfs-tools to build a Snap.")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        stage = Path(tmp) / "snap"
        stage_release(stage)
        # Exercise the staged runtime in isolation before creating an archive.
        env = os.environ.copy()
        env.pop("LOCAL_MCP_TOOLS_DIR", None)
        subprocess.run(
            ["build/env/bin/python", "-IB", "-m", "local_mcp.registry"],
            cwd=stage,
            env=env,
            check=True,
        )
        subprocess.run(["snap", "pack", "--check-skeleton", stage], check=True)
        subprocess.run(["snap", "pack", "--compression=lzo", stage, tmp], check=True)
        (archive,) = Path(tmp).glob("*.snap")
        print(archive.replace(dist / archive.name))


if __name__ == "__main__":
    main()
