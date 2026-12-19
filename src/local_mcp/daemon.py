import asyncio
import json
import logging
import os
import signal
import socket
from collections import Counter
from pathlib import Path

from .ipc import ROOT, frame, read, uid
from .registry import discover, trusted
from .service import Service
from .vault import Error, Vault


async def handle(service, admin, reader, writer, operator, counts):
    user = uid(writer.get_extra_info("socket"))
    counts[user] += 1
    try:
        if counts[user] > 32 or not (
            user == operator if admin else user in service.agents
        ):
            return
        while True:
            async with asyncio.timeout(None if admin else 5):
                message = await read(reader, idle=admin)
            try:
                if not isinstance(message, dict):
                    raise Error("invalid_input")
                method = service.admin if admin else service.agent
                work = asyncio.create_task(method(writer if admin else user, **message))
                del message
                closed = asyncio.create_task(reader.read(1))
                try:
                    await asyncio.wait(
                        [work, closed], return_when=asyncio.FIRST_COMPLETED
                    )
                    if closed.done():
                        return
                    output = frame({"result": work.result()})
                finally:
                    closed.cancel()
                    work.cancel()
                    await asyncio.gather(work, closed, return_exceptions=True)
                    del work
            except Error as e:
                output = frame({"error": str(e)})
            except Exception:
                output = frame({"error": "invalid_input"})
            writer.write(output)
            del output
            async with asyncio.timeout(5):
                await writer.drain()
            if not admin:
                return
    except Exception:
        pass
    finally:
        service.disconnect(writer)
        writer.close()
        counts[user] -= 1


async def run():
    config = Path("/etc/local-mcp/config.json")
    trusted(config)
    settings = json.loads(config.read_text())
    operator = settings["operator"]
    agents = set(settings["agents"])
    if (
        not agents
        or operator in agents
        or min(operator, *agents) <= 0
        or os.getuid() in agents | {operator, 0}
    ):
        raise Error("unsafe_roles")
    service = Service(
        Vault(Path("/var/lib/local-mcp")),
        discover(Path("/opt/local-mcp/tools")),
        agents,
    )
    names = os.environ["LISTEN_FDNAMES"].split(":")
    if (
        int(os.environ["LISTEN_PID"]) != os.getpid()
        or os.environ["LISTEN_FDS"] != "2"
        or sorted(names) != ["admin", "agent"]
    ):
        raise Error("invalid_sockets")
    servers = []
    counts = Counter()
    for fd, name in enumerate(names, 3):
        sock = socket.socket(fileno=fd)
        if sock.getsockname() != str(ROOT / (name + ".sock")) or not sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_ACCEPTCONN
        ):
            raise Error("invalid_sockets")

        async def accept(r, w, admin=name == "admin"):
            await handle(service, admin, r, w, operator, counts)

        servers.append(await asyncio.start_unix_server(accept, sock=sock))
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await stop.wait()
    for server in servers:
        server.close()
    service.disconnect(service.owner)


def main():
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").disabled = True
    logging.getLogger("asyncio").disabled = True
    try:
        asyncio.run(run())
    except Exception:
        raise SystemExit(
            "Service startup failed. Check configuration, tools and sockets."
        ) from None
