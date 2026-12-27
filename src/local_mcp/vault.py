"""Single-writer vault. Only encrypted bytes cross the filesystem boundary."""

import asyncio
import hmac
import os
import secrets
import tempfile
from pathlib import Path
from typing import Annotated

from nacl.pwhash import argon2id
from nacl.secret import Aead
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MAGIC = b"LMCP\x01\x01"
HEADER = len(MAGIC) + argon2id.SALTBYTES
MAX = 4 * 1024 * 1024
Name = Annotated[str, StringConstraints(pattern=r"^[A-Z_][A-Z_0-9]{0,95}$")]
Value = Annotated[str, StringConstraints(min_length=1, max_length=16384)]


class Error(Exception):
    """Only fixed public error codes may be used."""


class Model(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", validate_assignment=True, hide_input_in_errors=True
    )


class Client(Model):
    label: str = Field(min_length=1, max_length=80)
    uid: int = Field(gt=0)
    grants: list[str]
    digest: str = Field(pattern="^[0-9a-f]{64}$", repr=False)
    created: int
    revoked: bool = False
    variables: dict[Name, Value] = Field(default_factory=dict, repr=False)


class State(Model):
    revision: int = Field(default=0, ge=0)
    variables: dict[Name, Value] = Field(default_factory=dict, repr=False)
    clients: dict[str, Client] = Field(default_factory=dict)


def derive(password, header):
    if type(password) is not str or not 1 <= len(password) <= 1024:
        raise Error("invalid_password")
    return argon2id.kdf(
        Aead.KEY_SIZE,
        password.encode(),
        header[len(MAGIC) :],
        opslimit=argon2id.OPSLIMIT_MODERATE,
        memlimit=argon2id.MEMLIMIT_MODERATE,
    )


class Vault:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, exist_ok=True)
        st = directory.lstat()
        if directory.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Error("unsafe_directory")
        self.path = directory / "vault.bin"
        self.marker = directory / "initialized"
        self.generation = 0
        self.lock()
        self.writer = asyncio.Lock()

    def lock(self):
        self.generation += 1
        self.state = self.key = self.header = None

    def status(self):
        if self.state is not None:
            return "unlocked"
        if os.path.lexists(self.path):
            return "locked"
        return "recovery" if self.marker.exists() else "setup"

    async def _derive(self, password, header):
        generation = self.generation
        key = await asyncio.to_thread(derive, password, header)
        if self.generation != generation:
            raise Error("locked")
        return key

    async def open(self, password, create=False):
        async with self.writer:
            if self.status() != ("setup" if create else "locked"):
                raise Error("wrong_state")
            if create:
                header = MAGIC + secrets.token_bytes(argon2id.SALTBYTES)
                key = await self._derive(password, header)
                self._save(State(), header, key, True)
                return
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
                blob = f.read(MAX + 1)
            header = blob[:HEADER]
            if not HEADER + Aead.NONCE_SIZE + Aead.MACBYTES <= len(
                blob
            ) <= MAX or not header.startswith(MAGIC):
                raise Error("unlock_failed")
            key = await self._derive(password, header)
            try:
                state = State.model_validate_json(
                    Aead(key).decrypt(blob[HEADER:], header)
                )
            except Exception:
                raise Error("unlock_failed") from None
            self.marker.touch(mode=0o600, exist_ok=True)
            self.state, self.header, self.key = state, header, key

    async def edit(self, revision, mutation, rotation=None):
        async with self.writer:
            if self.state is None:
                raise Error("locked")
            if type(revision) is not int or revision != self.state.revision:
                raise Error("conflict")
            candidate = self.state.model_copy(deep=True)
            result = mutation(candidate)
            candidate.revision += 1
            header, key = self.header, self.key
            if rotation:
                old, new = rotation
                if not hmac.compare_digest(await self._derive(old, header), key):
                    raise Error("unlock_failed")
                header = MAGIC + secrets.token_bytes(argon2id.SALTBYTES)
                key = await self._derive(new, header)
            self._save(State.model_validate(candidate.model_dump()), header, key)
            return result

    def _save(self, state, header, key, create=False):
        blob = header + Aead(key).encrypt(state.model_dump_json().encode(), header)
        if len(blob) > MAX:
            raise Error("too_large")
        fd, path = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            if create:
                os.link(path, self.path)
            else:
                os.replace(path, self.path)
            try:
                self.marker.touch(mode=0o600, exist_ok=True)
                directory = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                self.lock()
                raise
        finally:
            Path(path).unlink(missing_ok=True)
        self.state, self.header, self.key = state, header, key
