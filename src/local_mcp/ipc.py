import asyncio
import json
import math
import os
import pwd
import socket
import struct
from pathlib import Path

from .protocol import VERSION, Metadata, unwrap
from .vault import Error

ROOT = Path("/run/local-mcp")
LIMIT = 1048576


def uid(sock):
    return struct.unpack(
        "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    )[1]


def encode(data):
    return json.dumps(data, allow_nan=False).encode()


def frame(data):
    raw = encode(data)
    if not 0 < len(raw) <= LIMIT:
        raise Error("too_large")
    return struct.pack("!I", len(raw)) + raw


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise Error("invalid_input")
    return dict(pairs)


def length(header):
    size = struct.unpack("!I", header)[0]
    if not 0 < size <= LIMIT:
        raise Error("too_large")
    return size


def finite(raw):
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError()
    return number


def decode(raw):
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=finite,
            parse_float=finite,
        )
    except (ValueError, RecursionError):
        raise Error("invalid_input") from None


async def read(reader, first=b""):
    async with asyncio.timeout(25):
        size = length(first + await reader.readexactly(4 - len(first)))
        return decode(await reader.readexactly(size))


def dev_root():
    return Path.home() / ".local-mcp-dev"


def verify(sock, path, dev=False):
    if dev:
        root = dev_root()
        user = os.getuid()
        if not user or path.parent != root or uid(sock) != user:
            raise Error("unsafe_socket")
        for item in (root, path):
            st = item.lstat()
            if (
                item.is_symlink()
                or st.st_uid != user
                or (item == root and st.st_mode & 0o077)
            ):
                raise Error("unsafe_socket")
        return
    # An activated socket can report systemd or the accepting daemon as peer.
    try:
        service_uid = pwd.getpwnam("local-mcp").pw_uid
    except KeyError:
        raise Error("unsafe_socket") from None
    if path.parent != ROOT or uid(sock) not in (0, service_uid):
        raise Error("unsafe_socket")
    for item in (ROOT, ROOT.parent, path):
        st = item.lstat()
        if (
            st.st_uid
            or item.is_symlink()
            or st.st_mode & (0o002 if item == path else 0o022)
        ):
            raise Error("unsafe_socket")


async def request(token, op, *, dev=False, **params):
    path = (dev_root() if dev else ROOT) / "agent.sock"
    async with asyncio.timeout(22):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            verify(writer.get_extra_info("socket"), path, dev)
            writer.write(frame(dict(version=VERSION, op=op, token=token, **params)))
            await writer.drain()
            return unwrap(await read(reader), op)
        finally:
            writer.close()


class Admin:
    def __init__(self, *, dev=False):
        self.dev = dev
        self.sock = None

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def receive(self, size):
        data = bytearray()
        while len(data) < size:
            part = self.sock.recv(size - len(data))
            if not part:
                raise ConnectionError()
            data.extend(part)
        return data

    def send(self, op, **params):
        if op == "metadata":
            return self.metadata()
        ack = self.exchange(op, **params)
        if "revision" not in ack:
            return ack
        try:
            return self.metadata() | ack
        except (Error, OSError, EOFError, ValueError):
            # The write is already committed. Preserve any one-time token.
            self.close()
            return ack | {"refresh_failed": True}

    def metadata(self):
        chunks = []
        cursor = None
        while True:
            page = self.exchange("metadata", cursor=cursor)
            chunks.append(page["chunk"])
            cursor = page["nextCursor"]
            if cursor is None:
                result = decode("".join(chunks).encode())
                Metadata.model_validate(result)
                return result

    def exchange(self, op, **params):
        try:
            if self.sock is None:
                path = (dev_root() if self.dev else ROOT) / "admin.sock"
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.settimeout(15)
                self.sock.connect(os.fspath(path))
                verify(self.sock, path, self.dev)
            self.sock.sendall(frame(dict(version=VERSION, op=op, **params)))
            response = decode(self.receive(length(self.receive(4))))
        except Exception:
            self.close()
            raise
        return unwrap(response, op)
