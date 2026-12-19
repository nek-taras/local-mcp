import asyncio
import json
import os
import socket
import struct
from pathlib import Path

from .vault import Error

ROOT = Path("/run/local-mcp")
LIMIT = 1048576


def uid(sock):
    return struct.unpack(
        "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    )[1]


def frame(data):
    raw = json.dumps(data, allow_nan=False).encode()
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


async def read(reader, idle=False):
    first = await reader.readexactly(1) if idle else b""
    async with asyncio.timeout(25 if not idle else 5):
        size = length(first + await reader.readexactly(4 - len(first)))
        return json.loads(await reader.readexactly(size), object_pairs_hook=unique)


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
    if path.parent != ROOT or uid(sock) != 0:
        raise Error("unsafe_socket")
    for item in (ROOT, ROOT.parent, path):
        st = item.lstat()
        if (
            st.st_uid
            or item.is_symlink()
            or st.st_mode & (0o002 if item == path else 0o022)
        ):
            raise Error("unsafe_socket")


def unwrap(response):
    if "error" in response:
        raise Error(response["error"])
    return response["result"]


async def request(token, op, *, dev=False, **params):
    path = (dev_root() if dev else ROOT) / "agent.sock"
    async with asyncio.timeout(22):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            verify(writer.get_extra_info("socket"), path, dev)
            writer.write(frame(dict(op=op, token=token, **params)))
            await writer.drain()
            return unwrap(await read(reader))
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
        try:
            if self.sock is None:
                path = (dev_root() if self.dev else ROOT) / "admin.sock"
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.settimeout(15)
                self.sock.connect(os.fspath(path))
                verify(self.sock, path, self.dev)
            self.sock.sendall(frame(dict(op=op, **params)))
            response = json.loads(self.receive(length(self.receive(4))))
        except Exception:
            self.close()
            raise
        return unwrap(response)
