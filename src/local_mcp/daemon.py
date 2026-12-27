import asyncio
import json
import logging
import os
import signal
import socket
from collections import Counter
from pathlib import Path

from .audit import Event
from .ipc import ROOT, frame, read, uid
from .protocol import failure, parse_request, success
from .registry import RegistrationError, discover, trusted
from .service import Service
from .vault import Error, Vault


async def dispatch(service, admin, reader, writer, event, message):
    event.identify(message, admin)
    op, params = parse_request(message, admin)
    operation = (
        service.admin(writer, op, **params)
        if admin
        else service.agent(event.uid, op, event=event, **params)
    )
    work = asyncio.create_task(operation)
    closed = asyncio.create_task(reader.read(1))
    try:
        await asyncio.wait([work, closed], return_when=asyncio.FIRST_COMPLETED)
        if not work.done() or work.cancelled():
            raise Error("cancelled")
        result = work.result()
        event.committed = admin and op not in (
            "metadata",
            "preview_variable",
            "status",
            "unlock",
            "lock",
        )
        return frame(success(event.request_id, op, result))
    finally:
        closed.cancel()
        work.cancel()
        await asyncio.gather(work, closed, return_exceptions=True)


async def handle(service, admin, reader, writer, operator, counts):
    user = uid(writer.get_extra_info("socket"))
    counts[user] += 1
    try:
        if not (user == operator if admin else user in service.agents):
            Event(user, "connect").record("denied")
            return
        if counts[user] > 32:
            Event(user, "connect").record("busy")
            return
        while True:
            # Exclude idle time between requests on the persistent admin socket.
            first = await reader.read(1) if admin else b""
            if admin and not first:
                return
            event = Event(user)
            try:
                async with asyncio.timeout(5):
                    message = await read(reader, first)
            except asyncio.IncompleteReadError as exc:
                if first or exc.partial or exc.expected != 4:
                    event.record("invalid_input")
                return
            except TimeoutError:
                event.record("timeout")
                return
            except Error as exc:
                event.record(str(exc))
                writer.write(frame(failure(event.request_id, str(exc))))
                async with asyncio.timeout(5):
                    await writer.drain()
                return
            try:
                output = await dispatch(service, admin, reader, writer, event, message)
                event.record("ok")
            except asyncio.CancelledError:
                event.record("cancelled")
                raise
            except Exception as exc:
                code = str(exc) if isinstance(exc, Error) else "invalid_input"
                response = failure(event.request_id, code)
                event.record(response["error"])
                output = frame(response)
            finally:
                del message
            writer.write(output)
            del output
            async with asyncio.timeout(5):
                await writer.drain()
            if not admin:
                return
    except (OSError, TimeoutError):
        pass
    finally:
        if service.owner is writer:
            Event(user, "lock").record("disconnected")
        service.disconnect(writer)
        writer.close()
        counts[user] -= 1


def service_tools(settings):
    directory = settings.get("LOCAL_MCP_TOOLS_DIR", "")
    if directory == "":
        return discover(Path("/opt/local-mcp/tools"))
    if not isinstance(directory, str) or "\x00" in directory:
        raise Error("invalid_tools_directory")
    extra = Path(directory)
    if not extra.is_absolute() or ".." in extra.parts or extra == extra.parent:
        raise Error("invalid_tools_directory")
    return discover(Path("/opt/local-mcp/tools"), extra)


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
        service_tools(settings),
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
    except RegistrationError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit(
            "Service startup failed. Check configuration, tools and sockets."
        ) from None
