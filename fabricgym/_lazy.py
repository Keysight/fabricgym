"""PEP 562 lazy re-export helper for the public namespace shims."""

from collections.abc import Callable
from importlib import import_module
from typing import Any

ExportMap = dict[str, "str | tuple[str, str]"]


def lazy_exports(
    module_globals: dict[str, Any], exports: ExportMap
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    module_name = module_globals["__name__"]

    def __getattr__(name: str) -> Any:
        try:
            target = exports[name]
        except KeyError:
            raise AttributeError(f"module {module_name!r} has no attribute {name!r}") from None
        source, attr = target if isinstance(target, tuple) else (target, name)
        value = getattr(import_module(source), attr)
        module_globals[name] = value  # cache for subsequent access
        return value

    def __dir__() -> list[str]:
        return sorted(set(module_globals) | set(exports))

    return __getattr__, __dir__
