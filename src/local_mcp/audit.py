"""One event per socket request. No argument or exception formatting."""

import logging
import secrets
import time
from dataclasses import dataclass, field

from .protocol import ADMIN, AGENT, failure


@dataclass
class Event:
    uid: int
    op: str = "unknown"
    request_id: str = field(default_factory=lambda: secrets.token_hex(16))
    start: float = field(default_factory=time.monotonic)
    client: str = "-"
    tool: str = "-"
    committed: bool = False

    def identify(self, message, admin):
        op = message.get("op") if isinstance(message, dict) else None
        if type(op) is str and op in (ADMIN if admin else AGENT):
            self.op = op

    def record(self, outcome):
        if self.op == "status" and outcome == "ok":
            return
        if outcome not in ("ok", "denied", "timeout", "disconnected"):
            outcome = failure(self.request_id, outcome)["error"]
        logging.info(
            "timestamp=%d request=%s uid=%d client=%s op=%s tool=%s ms=%d outcome=%s committed=%d",
            int(time.time()),
            self.request_id,
            self.uid,
            self.client,
            self.op,
            self.tool,
            (time.monotonic() - self.start) * 1000,
            outcome,
            self.committed,
        )
