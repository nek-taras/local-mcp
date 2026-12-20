import asyncio
import logging
import os
import re
from dataclasses import replace

import pytest

from local_mcp import daemon, ipc
from local_mcp.dev import instance
from local_mcp.vault import Error

USER = os.getuid()
pytestmark = pytest.mark.skipif(not USER, reason="regular user required")


async def test_audit(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HOME", str(tmp_path))
    caplog.set_level(logging.INFO)
    async with instance() as service:
        admin = ipc.Admin(dev=True)

        async def send(op, **params):
            return await asyncio.to_thread(admin.exchange, op, **params)

        try:
            await send("status")
            await send("initialize", password="SENTINEL_pass")
            await send("set", revision=0, name="SENTINEL_KEY", value="SENTINEL_secret")
            with pytest.raises(Error, match="conflict"):
                await send("delete", revision=0, name="SENTINEL_KEY")
            await send("delete", revision=1, name="SENTINEL_KEY")
            await send(
                "password", revision=2, current="SENTINEL_pass", password="SENTINEL_new"
            )
            service.agents.add(USER + 1)
            tokens = []
            for revision, uid in enumerate([USER, USER, USER + 1], 3):
                result = await send(
                    "create",
                    revision=revision,
                    uid=uid,
                    label="SENTINEL_label",
                    grants=["count_words"],
                )
                tokens.append(result["token"])
            for token in tokens[:2]:
                await ipc.request(token, "list", dev=True)
            with monkeypatch.context() as patch:
                patch.setattr(daemon, "uid", lambda sock: USER + 1)
                await ipc.request(tokens[2], "list", dev=True)
            for token, uid in zip(tokens, [USER, USER, USER + 1]):
                assert (
                    f"uid={uid} client={token.split('.')[1]} op=list tool=-"
                    in caplog.text
                )
            token = tokens[0]
            cid = token.split(".")[1]

            async def call(name="count_words", text="SENTINEL_argument", auth=token):
                return await ipc.request(
                    auth, "call", dev=True, name=name, arguments={"text": text}
                )

            assert await call() == {"count": 1}
            with pytest.raises(Error, match="unauthenticated"):
                await call(auth=f"lm1.{cid}.SENTINEL_fake")
            with pytest.raises(Error, match="unavailable"):
                await call(name="sentinel_hidden")
            with pytest.raises(Error, match="invalid_input"):
                await call(text=["SENTINEL_argument"])
            with pytest.raises(Error, match="invalid_operation"):
                await ipc.request(token, "SENTINEL_operation", dev=True)
            service.counts[cid] = 4
            with pytest.raises(Error, match="busy"):
                await call()
            service.counts[cid] = 0

            async def failing(ctx, text):
                raise RuntimeError("SENTINEL_header SENTINEL_body")

            service.registry = {
                "count_words": replace(service.registry["count_words"], fn=failing)
            }
            with pytest.raises(Error, match="execution_failed"):
                await call()
            await send("grants", revision=6, id=cid, grants=[])
            rotated = await send("rotate", revision=7, id=cid)
            await send("revoke", revision=8, id=cid)
            await send("delete_client", revision=9, id=cid)
            await send("lock")
            await send("unlock", password="SENTINEL_new")
            await send("status")
        finally:
            admin.close()
    messages = [r.message for r in caplog.records if r.message.startswith("timestamp=")]
    assert messages
    for message in messages:
        assert re.fullmatch(
            r"timestamp=\d+ request=[0-9a-f]{32} uid=\d+ client=(-|[0-9a-f]{24}) op=\w+ tool=(-|count_words) ms=\d+ outcome=\w+ committed=[01]",
            message,
        )
    assert len({m.split()[1] for m in messages}) == len(messages)
    assert "op=status" not in caplog.text
    assert "sentinel" not in caplog.text.lower()
    assert all(t not in caplog.text for t in [*tokens, rotated["token"]])
    for op in (
        "initialize",
        "set",
        "delete",
        "password",
        "create",
        "grants",
        "rotate",
        "revoke",
        "delete_client",
    ):
        assert any(f"op={op} " in m and "outcome=ok committed=1" in m for m in messages)
    assert any(
        "op=delete " in m and "outcome=conflict committed=0" in m for m in messages
    )
    assert any(
        "client=- op=call tool=-" in m and "outcome=unauthenticated" in m
        for m in messages
    )
    assert any(
        f"client={cid} op=call tool=-" in m and "outcome=unavailable" in m
        for m in messages
    )
    for outcome in ("ok", "invalid_input", "busy", "execution_failed"):
        assert any(
            f"client={cid} op=call tool=count_words " in m
            and f"outcome={outcome} " in m
            for m in messages
        )
    for op in ("lock", "unlock"):
        assert any(f"op={op} " in m and "outcome=ok committed=0" in m for m in messages)
