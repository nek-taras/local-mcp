"""Directory-scoped filesystem tools for Local MCP."""

import asyncio
import fcntl
import json
import os
import secrets
import stat
from contextlib import contextmanager

from local_mcp.tools_api import ToolContext, ToolResult, tool


def mount(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        return next(line for line in info if line.startswith("mnt_id:"))


@contextmanager
def parent(root, path):
    """Anchor each lookup to an open directory. Never follow symlinks."""
    if not root.startswith("/") or not root.strip("/") or "\x00" in root:
        raise ValueError("invalid_root")
    base = root.rstrip("/").split("/")[1:]
    components = base + path.split("/")
    if any(p.startswith(".mcp-") for p in path.split("/")):
        raise ValueError("reserved_name")
    if "\x00" in path or any(p in ("", ".", "..") for p in components):
        raise ValueError("invalid_path")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    fd = os.open("/", flags)
    lock = None
    try:
        for index, part in enumerate(components[:-1], 1):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if index == len(base):
                lock = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                boundary = mount(fd)
            elif index > len(base) and mount(fd) != boundary:
                raise ValueError("nested_mount")
        yield fd, components[-1]
    finally:
        os.close(fd)
        if lock is not None:
            os.close(lock)


def regular(fd, name):
    handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if mount(handle) != mount(fd):
            raise ValueError("nested_mount")
    finally:
        os.close(handle)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected_single_link_file")
    return info


def write(fd, name, content, create):
    data = content.encode("utf-8")
    if len(data) > 65536:
        raise ValueError("too_large")
    original = None if create else regular(fd, name)
    temp = ".mcp-" + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    handle = os.open(temp, flags, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        else:
            if regular(fd, name) != original:
                raise ValueError("changed")
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
            return
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass


class Change(ToolResult):
    success: bool


class FileContent(ToolResult):
    content: str


class DirectoryEntries(ToolResult):
    entries: list[str]


def write_file(root, path, content, *, create):
    with parent(root, path) as (fd, name):
        write(fd, name, content, create)
    return Change(success=True)


def _list_directory(root, path):
    probe = "entry" if path == "." else path + "/entry"
    with parent(root, probe) as (fd, _):
        handle = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
        try:
            entries = []
            size = 0
            with os.scandir(handle) as items:
                for item in items:
                    if item.name.startswith(".mcp-"):
                        continue
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        entry = item.name + "/"
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        entry = item.name
                    else:
                        continue
                    size += len(json.dumps(entry)) + 2
                    if size > 500000 or len(entries) >= 5000:
                        raise ValueError("too_many_entries")
                    entries.append(entry)
            return DirectoryEntries(entries=sorted(entries))
        finally:
            os.close(handle)


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def list_directory(ctx: ToolContext, path: str) -> DirectoryEntries:
    """List a relative directory. Use . for the root. Directories end in /."""
    return await asyncio.to_thread(_list_directory, ctx.secret("FILESYSTEM_ROOT"), path)


def _read_file(root, path):
    with parent(root, path) as (fd, name):
        info = regular(fd, name)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
            if os.fstat(stream.fileno()) != info:
                raise ValueError("changed")
            data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError("too_large")
            return FileContent(content=data.decode("utf-8"))


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def read_file(ctx: ToolContext, path: str) -> FileContent:
    """Read a relative UTF-8 text file up to 64 KiB."""
    return await asyncio.to_thread(_read_file, ctx.secret("FILESYSTEM_ROOT"), path)


def _create_directory(root, path):
    with parent(root, path) as (fd, name):
        os.mkdir(name, mode=0o700, dir_fd=fd)
    return Change(success=True)


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def create_directory(ctx: ToolContext, path: str) -> Change:
    """Create one relative directory inside an existing parent."""
    return await asyncio.to_thread(
        _create_directory, ctx.secret("FILESYSTEM_ROOT"), path
    )


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def create_file(ctx: ToolContext, path: str, content: str) -> Change:
    """Create a new relative UTF-8 file up to 64 KiB. Fails if it exists."""
    return await asyncio.to_thread(
        write_file, ctx.secret("FILESYSTEM_ROOT"), path, content, create=True
    )


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def update_file(ctx: ToolContext, path: str, content: str) -> Change:
    """Replace all text in an existing relative file with up to 64 KiB of UTF-8."""
    return await asyncio.to_thread(
        write_file, ctx.secret("FILESYSTEM_ROOT"), path, content, create=False
    )


def _delete_path(root, path):
    with parent(root, path) as (fd, name):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            os.rmdir(name, dir_fd=fd)
        else:
            regular(fd, name)
            os.unlink(name, dir_fd=fd)
    return Change(success=True)


@tool(group="filesystem", requires=("FILESYSTEM_ROOT",))
async def delete_path(ctx: ToolContext, path: str) -> Change:
    """Delete a relative file or empty directory. Never recursive."""
    return await asyncio.to_thread(_delete_path, ctx.secret("FILESYSTEM_ROOT"), path)
