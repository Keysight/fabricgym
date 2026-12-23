"""Path helpers for validated models."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel


def _absolute(value: Any, base: Path) -> Any:
    if isinstance(value, Path):
        return value if value.is_absolute() else Path(os.path.normpath(base / value))
    if isinstance(value, BaseModel):
        return value.model_copy(
            update={
                name: _absolute(getattr(value, name), base) for name in type(value).model_fields
            }
        )
    if isinstance(value, list):
        return [_absolute(item, base) for item in value]
    if isinstance(value, tuple):
        return tuple(_absolute(item, base) for item in value)
    if isinstance(value, dict):
        return {key: _absolute(item, base) for key, item in value.items()}
    return value


def absolutize_paths[M: BaseModel](model: M, base: Path) -> M:
    """A copy of `model` with every relative `Path` value, in nested models and containers too, resolved against `base`."""
    result = _absolute(model, base)
    assert isinstance(result, type(model))
    return result


def has_path_field(model: type[BaseModel]) -> bool:
    """Whether `model` has a field typed `Path`, in nested models and containers too, so `absolutize_paths` would have something to resolve."""
    return _annotation_has_path(model, set())


def _annotation_has_path(annotation: Any, seen: set[type]) -> bool:
    if isinstance(annotation, type):
        if issubclass(annotation, Path):
            return True
        if issubclass(annotation, BaseModel):
            if annotation in seen:
                return False
            seen.add(annotation)
            return any(
                _annotation_has_path(f.annotation, seen) for f in annotation.model_fields.values()
            )
        return False
    return any(_annotation_has_path(arg, seen) for arg in get_args(annotation))
