import json
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict

from .vault import Error


class ToolResult(BaseModel):
    """Use for the return type and any nested result models."""

    model_config = ConfigDict(
        strict=True, extra="forbid", revalidate_instances="always"
    )


def tool(*, requires=(), origin=None, group=None):
    def decorate(fn):
        # Catch a second definition before Python overwrites the first binding.
        previous = fn.__globals__.get(fn.__name__)
        if hasattr(fn, "__tool__") or hasattr(previous, "__tool__"):
            raise ValueError()
        fn.__tool__ = requires, origin, group
        return fn

    return decorate


@dataclass(frozen=True)
class HTTP:
    origin: str | None

    async def get_json(self, path: str, *, bearer: str):
        if (
            not self.origin
            or not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
        ):
            raise Error("invalid_destination")
        url = httpx.URL(self.origin + path)
        if url.copy_with(path="/", query=None, fragment=None) != httpx.URL(
            self.origin + "/"
        ):
            raise Error("invalid_destination")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            async with client.stream(
                "GET",
                url,
                headers={
                    "Authorization": "Bearer " + bearer,
                    "Accept-Encoding": "identity",
                },
            ) as r:
                r.raise_for_status()
                if r.headers.get("content-encoding", "identity") != "identity":
                    raise Error("invalid_response")
                data = bytearray()
                async for part in r.aiter_bytes():
                    if len(data) + len(part) > 1048576:
                        raise Error("too_large")
                    data.extend(part)
                return json.loads(data)


@dataclass(frozen=True, repr=False)
class ToolContext:
    http: HTTP
    _values: dict[str, str]

    def secret(self, name: str) -> str:
        return self._values[name]
