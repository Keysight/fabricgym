from __future__ import annotations

import re
import string
from collections.abc import Mapping, Sequence
from typing import Any

from fabricgym._domain.fabric.errors import TemplateResolutionError

DEPLOY_TIME_VARS = frozenset({"ip", "prefix_len", "peer_ip"})


class _PartialFormatter(string.Formatter):
    """Format known keys, preserve unknown keys as {key} literals."""

    def __init__(self, allowed_unresolved: frozenset[str]) -> None:
        self._allowed = allowed_unresolved

    def get_value(self, key: int | str, args: Sequence[Any], kwargs: Mapping[str, Any]) -> Any:
        if isinstance(key, int):
            return args[key]
        if key not in kwargs:
            if key in self._allowed:
                return f"{{{key}}}"
            raise TemplateResolutionError(
                f"Unknown template variable '{{{key}}}'. "
                f"Known deploy-time variables: {sorted(self._allowed)}"
            )
        return kwargs[key]


class TemplateResolver:
    def __init__(self) -> None:
        self._formatter = _PartialFormatter(DEPLOY_TIME_VARS)

    def resolve_build_time(self, template: str, values: dict[str, str | int]) -> str:
        """Resolve build-time variables using regex substitution.

        Only ``{key}`` patterns where *key* is alphanumeric are considered.
        Literal braces (for BIRD/FRR config syntax, JSON, etc.) pass through
        unchanged as long as they don't match the ``{word}`` pattern.
        """

        def _replace(m: re.Match[str]) -> str:
            key = m.group(1)
            if key in values:
                return str(values[key])
            if key in DEPLOY_TIME_VARS:
                return m.group(0)  # preserve deploy-time vars
            raise TemplateResolutionError(
                f"Unknown template variable '{{{key}}}'. "
                f"Known deploy-time variables: {sorted(DEPLOY_TIME_VARS)}"
            )

        return re.sub(r"\{(\w+)\}", _replace, template)

    def resolve_deploy_time(self, template: str, values: dict[str, str | int]) -> str:
        """Resolve deploy-time variables, leaving non-variable braces intact.

        Unlike ``str.format_map`` which raises on unknown keys, this only
        replaces known *values* keys and passes everything else through
        unchanged.  This allows templates to contain literal braces (e.g.,
        for BIRD or FRR config syntax) without escaping.
        """
        import re as _re

        def _replace(m: _re.Match[str]) -> str:
            key = m.group(1)
            if key in values:
                return str(values[key])
            return m.group(0)  # leave {unknown} as-is

        return _re.sub(r"\{(\w+)\}", _replace, template)

    def validate_unresolved(self, template: str) -> None:
        unresolved = set(re.findall(r"\{(\w+)\}", template))
        illegal = unresolved - DEPLOY_TIME_VARS
        if illegal:
            raise TemplateResolutionError(
                f"Build-time variable(s) still unresolved: {sorted(illegal)}. "
                f"These should have been resolved during build."
            )
