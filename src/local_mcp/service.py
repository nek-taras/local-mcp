import asyncio
import hashlib
import hmac
import json
import secrets
import time
from collections import Counter

from pydantic import TypeAdapter

from .pagination import DiscoveryPages, MetadataPages
from .tools_api import HTTP, ToolContext
from .vault import Client, Error, Name, Value


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Service:
    def __init__(self, vault, registry, agents):
        self.vault = vault
        self.registry = registry
        self.agents = agents
        self.calls = set()
        self.counts = Counter()
        self.owner = None
        self.retry = 0
        self.discovery = DiscoveryPages()
        self.snapshot = None

    def disconnect(self, session):
        if session is self.owner:
            self.owner = None
            self.snapshot = None
            self.vault.lock()
            for task in self.calls:
                task.cancel()

    def metadata(self):
        state = self.vault.state
        return dict(
            status="unlocked",
            revision=state.revision,
            variables=sorted(state.variables),
            agents=sorted(self.agents),
            tools={k: list(v.requires) for k, v in self.registry.items()},
            descriptions={k: v.description for k, v in self.registry.items()},
            clients={
                k: v.model_dump(exclude={"digest"}) for k, v in state.clients.items()
            },
        )

    async def admin(self, session, op, **data):
        if op == "status":
            return {"status": self.vault.status()}
        if op in ("initialize", "unlock"):
            if self.owner is not None:
                raise Error("busy")
            if time.monotonic() < self.retry:
                raise Error("retry_later")
            self.owner = session
            try:
                await self.vault.open(data["password"], op == "initialize")
            except BaseException:
                self.retry = time.monotonic() + 1
                self.disconnect(session)
                raise
            return dict(status="unlocked", revision=self.vault.state.revision)
        if self.owner is not session or self.vault.state is None:
            raise Error("locked")
        if op == "lock":
            self.disconnect(session)
            return {"status": "locked"}
        if op == "metadata":
            cursor = data.get("cursor")
            if cursor is None:
                self.snapshot = MetadataPages(self.metadata())
            if self.snapshot is None:
                raise Error("invalid_cursor")
            page = self.snapshot.page(cursor)
            if page["nextCursor"] is None:
                self.snapshot = None
            return page

        def change(state):
            if op in ("set", "delete"):
                name = TypeAdapter(Name).validate_python(data["name"], strict=True)
                if op == "set":
                    state.variables[name] = TypeAdapter(Value).validate_python(
                        data["value"], strict=True
                    )
                else:
                    del state.variables[name]
            elif op == "delete_client":
                if state.clients.pop(data["id"], None) is None:
                    raise Error("client_not_found")
            elif op == "password":
                pass
            elif op in ("create", "rotate", "grants", "revoke"):
                cid = secrets.token_hex(12) if op == "create" else data["id"]
                if op in ("create", "grants"):
                    grants = data["grants"]
                    if (
                        type(grants) is not list
                        or not set(grants) <= self.registry.keys()
                    ):
                        raise Error("invalid_grants")
                if op == "create":
                    if data["uid"] not in self.agents:
                        raise Error("invalid_uid")
                    state.clients[cid] = Client(
                        label=data["label"],
                        uid=data["uid"],
                        grants=grants,
                        created=int(time.time()),
                        digest="0" * 64,
                    )
                client = state.clients[cid]
                if client.revoked:
                    raise Error("revoked")
                if op == "revoke":
                    client.revoked = True
                elif op == "grants":
                    client.grants = grants
                else:
                    token = f"lm1.{cid}.{secrets.token_urlsafe(32)}"
                    client.digest = digest(token)
                    return token
            else:
                raise Error("invalid_operation")

        token = await self.vault.edit(
            data["revision"],
            change,
            (data["current"], data["password"]) if op == "password" else None,
        )
        self.snapshot = None
        result = dict(status="unlocked", revision=self.vault.state.revision)
        if token:
            result["token"] = token
        return result

    def authorize(self, uid, token):
        state = self.vault.state
        if state is None:
            raise Error("locked")
        parts = token.split(".") if type(token) is str and len(token) < 128 else []
        cid = parts[1] if len(parts) == 3 and parts[0] == "lm1" else ""
        client = state.clients.get(cid)
        if (
            not client
            or client.revoked
            or uid != client.uid
            or uid not in self.agents
            or not hmac.compare_digest(client.digest, digest(token))
        ):
            raise Error("unauthenticated")
        grants = set(client.grants)
        return cid, {
            k: v
            for k, v in self.registry.items()
            if k in grants and all(n in state.variables for n in v.requires)
        }

    async def agent(
        self, uid, op, token, name="", arguments=None, *, cursor=None, event=None
    ):
        cid, allowed = self.authorize(uid, token)
        if event is not None:
            event.client = cid
        if op == "list":
            scope = f"{cid}:{self.vault.generation}:{self.vault.state.revision}"
            return self.discovery.page(scope, allowed, cursor)
        if op != "call" or type(name) is not str or name not in allowed:
            raise Error("unavailable")
        if event is not None:
            event.tool = name
        if len(self.calls) >= 16 or self.counts[cid] >= 4:
            raise Error("busy")
        definition = allowed[name]
        try:
            params = definition.inputs.model_validate(arguments, strict=True)
        except Exception:
            raise Error("invalid_input") from None
        snapshot = self.vault.state
        ctx = ToolContext(
            HTTP(definition.origin),
            {k: snapshot.variables[k] for k in definition.requires},
        )
        task = asyncio.current_task()
        self.calls.add(task)
        self.counts[cid] += 1
        try:
            try:
                async with asyncio.timeout(15):
                    raw = await definition.fn(ctx, **dict(params))
                    if type(raw) is not definition.output:
                        raise ValueError()
                    value = definition.output.model_validate(
                        raw, strict=True
                    ).model_dump(mode="json", warnings="error")
                    definition.output.model_validate(value, strict=True)
                    encoded = json.dumps(value, allow_nan=False)
                    if len(encoded) > 524288 or leaks(
                        value, [token, *snapshot.variables.values()]
                    ):
                        raise ValueError()
            except Exception:
                raise Error("execution_failed") from None
            if name not in self.authorize(uid, token)[1]:
                raise Error("unavailable")
            return value
        finally:
            self.calls.discard(task)
            self.counts[cid] -= 1


def leaks(value, values):
    if isinstance(value, dict):
        return leaks(list(value), values) or leaks(list(value.values()), values)
    if isinstance(value, list):
        return any(leaks(v, values) for v in value)
    return any(s in str(value) for s in values)
