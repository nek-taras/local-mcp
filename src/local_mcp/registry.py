import importlib.util
import inspect
import os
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
    group: str | None

    @property
    def description(self):
        return inspect.getdoc(self.fn)

    def schema(self):
        return dict(
            name=self.fn.__name__,
            description=self.description,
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
    requires, origin, group = fn.__tool__
    if group is not None and not re.fullmatch(TOOL_NAME, group):
        raise ValueError()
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
    return Definition(fn, requires, origin, inputs, hints["return"], group)


def trusted(path):
    for item in (path, *path.parents):
        st = item.lstat()
        if item.is_symlink() or st.st_uid or st.st_mode & 0o022:
            raise Error("unsafe_path")


def checkout_tools():
    folder = os.environ.get("LOCAL_MCP_TOOLS_DIR")
    extra = (Path(folder),) if folder else ()
    return discover(Path("tools"), *extra, production=False)


def modules(folders, production):
    for folder in folders:
        if production:
            trusted(folder)
        if folder.is_symlink() or not folder.is_dir():
            raise Error("Expected a tool directory, not a symlink or missing path.")
        paths = sorted(path for path in folder.iterdir() if path.name.endswith(".py"))
        if not paths and folder != folders[0]:
            raise Error("No Python tools found in LOCAL_MCP_TOOLS_DIR.")
        yield from paths


def load_module(path, production):
    reason = "unsafe module path"
    try:
        if production:
            trusted(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError()
        reason = "module import or decoration failed"
        spec = importlib.util.spec_from_file_location("_local_tool_" + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    except (Exception, SystemExit):
        raise RegistrationError(path.stem, reason) from None


def validate_tool(module_name, fn):
    reason = "invalid signature, description or credential declaration"
    try:
        result = definition(fn)
        reason = "invalid input schema"
        check_schema(result.inputs)
        reason = "invalid output schema"
        check_schema(result.output)
        return result
    except (Exception, SystemExit):
        raise RegistrationError(module_name, f"{fn.__name__}: {reason}") from None


def discover(folder, *extra, production=True):
    registry = {}
    module_names = set()
    for path in modules((folder, *extra), production):
        name = path.stem
        if not re.fullmatch(TOOL_NAME, name):
            raise RegistrationError("<invalid filename>", "invalid module name")
        if name in module_names:
            raise RegistrationError(name, "duplicate module name")
        module_names.add(name)
        module = load_module(path, production)
        functions = [
            v
            for v in vars(module).values()
            if inspect.isfunction(v) and hasattr(v, "__tool__")
        ]
        if not functions:
            raise RegistrationError(name, "expected at least one decorated function")
        for fn in functions:
            if fn.__module__ != module.__name__:
                raise RegistrationError(name, "function must be defined here")
            if not re.fullmatch(TOOL_NAME, fn.__name__):
                raise RegistrationError(name, "invalid tool name")
            if fn.__name__ in registry:
                raise RegistrationError(name, f"duplicate tool name: {fn.__name__}")
            registry[fn.__name__] = validate_tool(name, fn)
    return MappingProxyType(registry)


if __name__ == "__main__":
    try:
        print(*checkout_tools(), sep="\n")
    except (Error, OSError) as exc:
        raise SystemExit(str(exc)) from None
