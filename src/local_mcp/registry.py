import importlib.util
import inspect
import re
import sys
from dataclasses import dataclass
from types import MappingProxyType
from typing import get_type_hints

from pydantic import BaseModel, ConfigDict, TypeAdapter, create_model

from .tools_api import ToolContext
from .vault import Error, Name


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
            outputSchema=self.output.model_json_schema(),
        )


def definition(fn):
    requires, origin = fn.__tool__
    if origin is not None and not re.fullmatch(r"https://[a-zA-Z0-9.-]+", origin):
        raise ValueError()
    TypeAdapter(tuple[Name, ...]).validate_python(requires, strict=True)
    if not inspect.iscoroutinefunction(fn) or not inspect.getdoc(fn):
        raise ValueError()
    hints = get_type_hints(fn, include_extras=True)
    ctx, *params = inspect.signature(fn).parameters.values()
    if (
        ctx.name != "ctx"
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
    result = Definition(fn, requires, origin, inputs, hints["return"])
    result.schema()
    return result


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
        try:
            if production:
                trusted(path)
            if path.is_symlink() or not re.fullmatch("[a-z][a-z0-9_]{0,63}", path.stem):
                raise ValueError()
            spec = importlib.util.spec_from_file_location(
                "_local_tool_" + path.stem, path
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            (fn,) = [
                v
                for v in vars(module).values()
                if inspect.isfunction(v) and hasattr(v, "__tool__")
            ]
            if fn.__module__ != module.__name__ or fn.__name__ != path.stem:
                raise ValueError()
            registry[path.stem] = definition(fn)
        except Exception:
            raise Error("invalid_tool") from None
    return MappingProxyType(registry)
