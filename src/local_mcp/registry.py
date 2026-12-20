import importlib.util
import inspect
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType, UnionType
from typing import Annotated, Literal, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel, ConfigDict, TypeAdapter, create_model

from .tools_api import ToolContext
from .vault import Error, Name

TOOL_NAME = r"[a-z][a-z0-9_]{0,63}"
HOST_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"


class RegistrationError(Error):
    def __init__(self, module, reason):
        super().__init__(f"invalid_tool ({module}): {reason}")


@dataclass(frozen=True)
class Definition:
    fn: object
    requires: tuple[str, ...]
    origin: str | None
    inputs: type[BaseModel]
    output: type[BaseModel]

    def schema(self):
        return dict(
            name=self.fn.__name__,
            description=inspect.getdoc(self.fn),
            inputSchema=self.inputs.model_json_schema(),
            outputSchema=self.output.model_json_schema(mode="serialization"),
        )


def check_type(annotation, seen):
    """Only accept JSON types and closed, required model fields."""
    origin = get_origin(annotation)
    args = get_args(annotation)
    if annotation in (str, bool, int, float, type(None)) or origin is Literal:
        return
    if origin is Annotated:
        check_type(args[0], seen)
    elif origin in (UnionType, Union, list) and args:
        for arg in args:
            check_type(arg, seen)
    elif origin is dict and args and args[0] is str:
        check_type(args[1], seen)
    elif inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return
        seen.add(annotation)
        config = annotation.model_config
        if (
            config.get("extra") != "forbid"
            or config.get("strict") is not True
            or annotation.__pydantic_root_model__
        ):
            raise ValueError()
        for field in annotation.model_fields.values():
            if (
                not field.is_required()
                or field.alias
                or field.validation_alias
                or field.serialization_alias
            ):
                raise ValueError()
            check_type(field.annotation, seen)
    else:
        raise ValueError()


def check_schema(model):
    check_type(model, set())
    schema = model.model_json_schema()
    if schema != model.model_json_schema(mode="serialization"):
        raise ValueError()

    def visit(node, mapping=False):
        if isinstance(node, dict):
            if not mapping and "default" in node:
                raise ValueError()
            for key, item in node.items():
                visit(
                    item,
                    not mapping and key in ("properties", "$defs", "patternProperties"),
                )
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(schema)


def definition(fn):
    requires, origin = fn.__tool__
    if origin is not None and (
        not re.fullmatch(rf"https://{HOST_LABEL}(?:\.{HOST_LABEL})*", origin)
        or len(origin) > 261
    ):
        raise ValueError()
    TypeAdapter(tuple[Name, ...]).validate_python(requires, strict=True)
    if not inspect.iscoroutinefunction(fn) or not (inspect.getdoc(fn) or "").strip():
        raise ValueError()
    hints = get_type_hints(fn, include_extras=True)
    ctx, *params = inspect.signature(fn).parameters.values()
    if (
        ctx.name != "ctx"
        or ctx.kind not in (ctx.POSITIONAL_ONLY, ctx.POSITIONAL_OR_KEYWORD)
        or ctx.default is not ctx.empty
        or hints["ctx"] is not ToolContext
        or not issubclass(hints["return"], BaseModel)
    ):
        raise ValueError()
    fields = {}
    for p in params:
        if (
            p.kind not in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
            or p.default is not p.empty
            or p.name.startswith("_")
        ):
            raise ValueError()
        fields[p.name] = (hints[p.name], ...)
    inputs = create_model(
        fn.__name__ + "Input",
        __config__=ConfigDict(strict=True, extra="forbid"),
        **fields,
    )
    return Definition(fn, requires, origin, inputs, hints["return"])


def trusted(path):
    for item in (path, *path.parents):
        st = item.lstat()
        if item.is_symlink() or st.st_uid or st.st_mode & 0o022:
            raise Error("unsafe_path")


def discover(folder, *, production=True):
    if production:
        trusted(folder)
    registry = {}
    for path in sorted(folder.glob("*.py")):
        name = path.stem if re.fullmatch(TOOL_NAME, path.stem) else None
        if not name:
            raise RegistrationError("<invalid filename>", "invalid module name")
        reason = "unsafe module path"
        try:
            if production:
                trusted(path)
            if path.is_symlink() or not path.is_file():
                raise ValueError()
            reason = "module import or decoration failed"
            spec = importlib.util.spec_from_file_location("_local_tool_" + name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            reason = "expected exactly one decorated function"
            (fn,) = [
                v
                for v in vars(module).values()
                if inspect.isfunction(v) and hasattr(v, "__tool__")
            ]
            reason = "function must be defined here and match the filename"
            if fn.__module__ != module.__name__ or fn.__name__ != name:
                raise ValueError()
            reason = "invalid signature, description or credential declaration"
            result = definition(fn)
            reason = "invalid input schema"
            check_schema(result.inputs)
            reason = "invalid output schema"
            check_schema(result.output)
            registry[name] = result
        except (Exception, SystemExit):
            raise RegistrationError(name, reason) from None
    return MappingProxyType(registry)


if __name__ == "__main__":
    try:
        print(*discover(Path("tools"), production=False), sep="\n")
    except RegistrationError as exc:
        raise SystemExit(str(exc)) from None
