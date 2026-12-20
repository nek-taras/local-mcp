"""Bound socket replies using the same JSON encoding as the transport."""

import hmac
import secrets

from . import ipc
from .protocol import success
from .vault import Error


class DiscoveryPages:
    def __init__(self):
        self.key = secrets.token_bytes(32)

    def cursor(self, scope, offset):
        data = f"{scope}:{offset}".encode()
        return f"{offset:016x}" + hmac.digest(self.key, data, "sha256").hex()

    def page(self, scope, allowed, cursor):
        names = sorted(allowed)
        offset = 0
        if cursor is not None:
            try:
                offset = int(cursor[:16], 16)
            except ValueError:
                raise Error("invalid_cursor") from None
            if not (
                0 < offset < len(names)
                and cursor.isascii()
                and hmac.compare_digest(cursor, self.cursor(scope, offset))
            ):
                raise Error("invalid_cursor")

        # IDs and cursors are fixed-width ASCII. Account for separators and
        # the entire envelope, including the shorter null on the final page.
        empty = success("0" * 32, "list", dict(tools=[], nextCursor=None))
        size = len(ipc.encode(empty))
        cursor_cost = len(ipc.encode(self.cursor(scope, 1))) - len(b"null")
        tools = []
        for index in range(offset, min(offset + 512, len(names))):
            schema = allowed[names[index]].schema()
            size += len(ipc.encode(schema)) + (2 if tools else 0)
            if size + (cursor_cost if index + 1 < len(names) else 0) > ipc.LIMIT:
                if not tools:
                    raise Error("too_large")
                break
            tools.append(schema)
        end = offset + len(tools)
        return dict(
            tools=tools,
            nextCursor=self.cursor(scope, end) if end < len(names) else None,
        )


class MetadataPages:
    """One read-only snapshot for the sole unlocked operator."""

    def __init__(self, metadata):
        self.data = ipc.encode(metadata).decode("ascii")
        self.offset = 0
        self.cursor = None

    def page(self, cursor):
        if cursor != self.cursor:
            raise Error("invalid_cursor")
        # ASCII JSON embedded in another string can at most double in size.
        empty = success("0" * 32, "metadata", dict(chunk="", nextCursor="0" * 32))
        limit = (ipc.LIMIT - len(ipc.encode(empty))) // 2
        if limit < 1:
            raise Error("too_large")
        chunk = self.data[self.offset : self.offset + limit]
        self.offset += len(chunk)
        self.cursor = secrets.token_hex(16) if self.offset < len(self.data) else None
        return dict(chunk=chunk, nextCursor=self.cursor)
