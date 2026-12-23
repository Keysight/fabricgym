"""``yaml.safe_load``, parsed by libyaml when PyYAML was built with it.

PyYAML's own parser is pure Python: a megabyte deployed topology takes it most of
a second, libyaml about a tenth of that, with the same result. Without libyaml
the result is still the same, only slower, so that is not an error.
"""

from __future__ import annotations

from typing import IO, Any

import yaml


def _loader() -> type[yaml.SafeLoader]:
    """libyaml's safe loader when PyYAML has it, else PyYAML's own."""
    return getattr(yaml, "CSafeLoader", yaml.SafeLoader)


LOADER = _loader()


def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """What ``yaml.safe_load(stream)`` returns, and the same ``yaml.YAMLError`` on bad YAML."""
    return yaml.load(stream, Loader=LOADER)  # noqa: S506 - LOADER is a safe loader
