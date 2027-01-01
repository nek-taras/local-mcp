"""Version 2 local socket contracts shared by the daemon and both clients."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from .vault import Error, Model, Name, Value

VERSION = 2
Revision = Annotated[int, Field(ge=0)]
Uid = Annotated[int, Field(gt=0)]
Label = Annotated[str, Field(min_length=1, max_length=80)]
ClientId = Annotated[str, Field(pattern="^[0-9a-f]{24}$")]
ToolName = Annotated[str, Field(pattern="^[a-z][a-z0-9_]{0,63}$")]
Object = dict[str, JsonValue]


class Credentials(Model):
    password: str


class Edit(Model):
    revision: Revision


class ChangePassword(Edit, Credentials):
    current: str


class Delete(Edit):
    name: Name


class SetVariable(Delete):
    value: Value


class PreviewVariable(Edit):
    name: Name
    id: ClientId | None = None


class VariablePreview(Model):
    current: Value | None = Field(repr=False)
    template: Value | None = Field(repr=False)


class VariableChanges(Model):
    variables: dict[Name, Value | None] = Field(default_factory=dict)
    copy_templates: list[Name] = Field(default_factory=list)


class Create(Edit, VariableChanges):
    label: Label
    uid: Uid
    grants: list[ToolName]


class ClientEdit(Edit):
    id: ClientId


class Grants(ClientEdit, VariableChanges):
    grants: list[ToolName]


class Agent(Model):
    token: str


class Call(Agent):
    name: ToolName
    arguments: Object


class Status(Model):
    status: Literal["setup", "locked", "unlocked", "recovery"]


class Locked(Model):
    status: Literal["locked"]


class ClientInfo(Model):
    label: Label
    uid: Uid
    grants: list[ToolName]
    created: int
    revoked: bool
    variables: list[Name]


class Metadata(Model):
    status: Literal["unlocked"]
    revision: Revision
    variables: list[Name]
    agents: list[Uid]
    tools: dict[ToolName, list[Name]]
    groups: dict[ToolName, ToolName] = Field(default_factory=dict)
    descriptions: dict[ToolName, str] = Field(default_factory=dict)
    clients: dict[ClientId, ClientInfo]


class Ack(Model):
    status: Literal["unlocked"]
    revision: Revision


class Issued(Ack):
    token: str = Field(pattern=r"^lm1\.[0-9a-f]{24}\.[A-Za-z0-9_-]{43}$")


class ToolInfo(Model):
    name: ToolName
    description: str
    inputSchema: Object
    outputSchema: Object


Cursor = Annotated[str, Field(min_length=1, max_length=128)]


class Page(Model):
    cursor: Cursor | None = None


class Discovery(Agent, Page):
    pass


class ToolsPage(Model):
    tools: list[ToolInfo]
    nextCursor: Cursor | None


class MetadataPage(Model):
    chunk: str
    nextCursor: Cursor | None


ADMIN = {
    "status": (Model, Status),
    "lock": (Model, Locked),
    "initialize": (Credentials, Ack),
    "unlock": (Credentials, Ack),
    "metadata": (Page, MetadataPage),
    "preview_variable": (PreviewVariable, VariablePreview),
    "password": (ChangePassword, Ack),
    "set": (SetVariable, Ack),
    "delete": (Delete, Ack),
    "create": (Create, Issued),
    "rotate": (ClientEdit, Issued),
    "grants": (Grants, Ack),
    "revoke": (ClientEdit, Ack),
    "delete_client": (ClientEdit, Ack),
}
AGENT = {"list": (Discovery, ToolsPage), "call": (Call, Object)}
RESULTS = {op: TypeAdapter(result) for op, (_, result) in (ADMIN | AGENT).items()}


class Envelope(Model):
    version: int
    request_id: str = Field(pattern="^[0-9a-f]{32}$")


class Success(Envelope):
    result: JsonValue


class Failure(Envelope):
    error: Literal[
        "invalid_cursor",
        "invalid_input",
        "unsupported_version",
        "invalid_operation",
        "too_large",
        "locked",
        "busy",
        "retry_later",
        "wrong_state",
        "unlock_failed",
        "invalid_password",
        "client_not_found",
        "invalid_grants",
        "invalid_uid",
        "revoked",
        "conflict",
        "unauthenticated",
        "unavailable",
        "execution_failed",
        "invalid_response",
        "cancelled",
    ]


def parse_request(message, admin):
    if type(message) is not dict:
        raise Error("invalid_input")
    params = message.copy()
    version = params.pop("version", None)
    if type(version) is not int or version != VERSION:
        raise Error("unsupported_version")
    op = params.pop("op", None)
    operations = ADMIN if admin else AGENT
    if type(op) is not str or op not in operations:
        raise Error("invalid_operation")
    try:
        operations[op][0].model_validate(params)
    except ValidationError:
        raise Error("invalid_input") from None
    return op, params


def success(request_id, op, result):
    try:
        RESULTS[op].validate_python(result, strict=True)
    except ValidationError:
        raise Error("invalid_response") from None
    return dict(version=VERSION, request_id=request_id, result=result)


def failure(request_id, code):
    try:
        return Failure(version=VERSION, request_id=request_id, error=code).model_dump()
    except ValidationError:
        return dict(version=VERSION, request_id=request_id, error="invalid_input")


def unwrap(response, op):
    try:
        envelope = (
            Failure if isinstance(response, dict) and "error" in response else Success
        ).model_validate(response)
        if envelope.version != VERSION:
            raise Error("unsupported_version")
        if isinstance(envelope, Failure):
            raise Error(envelope.error)
        RESULTS[op].validate_python(envelope.result, strict=True)
        return envelope.result
    except (ValidationError, KeyError):
        raise Error("invalid_response") from None
