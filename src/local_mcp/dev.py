"""Run a single-user development instance from a trusted checkout."""

import asyncio
import fcntl
import os
import sys
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from .daemon import handle
from .ipc import dev_root
from .registry import discover
from .service import Service
from .vault import Error, Vault


@asynccontextmanager
async def instance():
    user = os.getuid()
    if not user:
        raise Error("Run development mode as a regular user.")
    folder = Path.cwd() / "tools"
    if not folder.is_dir():
        raise Error("Start from the project directory containing tools/.")
    root = dev_root()
    vault = Vault(root)
    with (root / "instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("Development server already running.") from None
        service = Service(vault, discover(folder, production=False), {user})
        counts = Counter()
        async with AsyncExitStack() as stack:
            for role in ("admin", "agent"):
                path = root / (role + ".sock")
                if path.is_socket():
                    path.unlink()

                async def accept(reader, writer, admin=role == "admin"):
                    await handle(service, admin, reader, writer, user, counts)

                server = await asyncio.start_unix_server(accept, path=path)
                stack.callback(path.unlink, missing_ok=True)
                await stack.enter_async_context(server)
            try:
                yield service
            finally:
                service.disconnect(service.owner)


async def run():
    async with instance():
        print(
            "Development mode uses your Linux account. Use test credentials only.",
            flush=True,
        )
        ui = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "local_mcp.ui", "--dev"
        )
        try:
            if await ui.wait():
                raise Error(
                    "Desktop UI failed to start. Check the Qt platform libraries and desktop session."
                )
        finally:
            if ui.returncode is None:
                ui.terminate()
                await ui.wait()


def main():
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except (Error, OSError) as exc:
        raise SystemExit(str(exc)) from None
