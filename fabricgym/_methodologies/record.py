"""The experiment record: `experiments/<name>/experiment.yaml` (docs/site/contributing/design/experiments.md#record)."""

from __future__ import annotations

import copy
import hashlib
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Union, get_args, get_origin

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic_core import to_jsonable_python

from fabricgym._methodologies.registry import (
    MethodologyRegistry,
    UnknownMethodologyError,
    default_methodology_registry,
    load_methodology,
)
from fabricgym._methodologies.values import (
    Methodology,
    MethodologyError,
    check_tag_value,
    refuse_tags_flag,
)
from fabricgym._utils.atomic import atomic_write_text
from fabricgym._utils.paths import absolutize_paths

RECORD_FILE = "experiment.yaml"


class RecordError(ValueError):
    """An experiment record is missing, invalid or locked; the message names the field or the experiment.

    Since: v1.0.0
    """


def _check_name(value: str) -> str:
    try:
        check_tag_value("experiment", value)
    except MethodologyError as exc:
        raise ValueError(str(exc)) from None
    # `fabricgym run --tags` stores these typed, so the runs would never read back
    if value.lower() in ("true", "false"):
        raise ValueError(f"{value!r}: `fabricgym run --tags` reads it as a boolean")
    if not value or value in (".", "..") or Path(value).name != value or "\\" in value:
        raise ValueError(
            f"{value!r}: it is also a directory name, so it must be a single directory name"
        )
    try:
        float(value)
    except ValueError:
        return value
    raise ValueError(f"{value!r}: `fabricgym run --tags` reads it as a number")


class ExperimentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    methodology: str
    experiment: str
    target: str
    run_args: list[str] = []
    preset: str | None = None
    impairments: list[dict[str, Any]] = []
    created: datetime
    params: dict[str, Any]
    requested: dict[str, Any] | None = None

    @field_validator("experiment")
    @classmethod
    def _name(cls, value: str) -> str:
        return _check_name(value)

    @field_validator("run_args")
    @classmethod
    def _no_tags(cls, value: list[str]) -> list[str]:
        refuse_tags_flag("run_args", value)
        return value


@dataclass(frozen=True)
class LoadedExperiment:
    directory: Path
    """`<results root>/experiments/<name>`."""
    record: ExperimentRecord
    methodology: Methodology
    params: BaseModel
    """`record.params`, validated: an instance of the methodology's `params` model."""
    text: str
    """The record file's text, as written or read."""
    sha256: str
    """The hex SHA-256 of `text` (UTF-8)."""

    @property
    def name(self) -> str:
        return self.record.experiment


def experiment_dir(root: Path, name: str) -> Path:
    return root / "experiments" / name


def _errors(exc: ValidationError, prefix: str) -> str:
    return "; ".join(
        f"{'.'.join([prefix, *map(str, e['loc'])]).strip('.') or 'record'}: {e['msg']}"
        for e in exc.errors()
    )


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    datetime,
    lambda dumper, value: dumper.represent_scalar(
        "tag:yaml.org,2002:timestamp", value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    ),
)


def _render(record: ExperimentRecord) -> str:
    # key order is the design's example
    data = record.model_dump(mode="python", exclude_none=True)
    if not data["impairments"]:
        del data["impairments"]  # a record without any reads and renders as it always did
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def _holds_model(annotation: Any) -> bool:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return True
    return any(_holds_model(arg) for arg in get_args(annotation) if arg is not Ellipsis)


def _unknown_keys(value: Any, annotation: Any, path: str) -> list[str]:
    """Dotted paths of keys in `value` that the model `annotation` has no field for, whatever its `extra` setting."""
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is Annotated:
        return _unknown_keys(value, args[0], path)
    if origin is Union or origin is types.UnionType:
        arms = [arg for arg in args if arg is not type(None)]
        if value is None or not arms:
            return []
        found = [_unknown_keys(value, arg, path) for arg in arms]
        # an arm that is not a model or a container of models takes the value as it is
        if any(not f or not _holds_model(arm) for f, arm in zip(found, arms, strict=True)):
            return []
        return found[0]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if not isinstance(value, dict):
            return []
        fields = {}
        for name, field in annotation.model_fields.items():
            for key in (name, field.alias):
                if key:
                    fields[key] = field
        out: list[str] = []
        for key, item in value.items():
            if key in fields:
                out += _unknown_keys(item, fields[key].annotation, f"{path}.{key}")
            else:
                out.append(f"{path}.{key}: unknown parameter")
        return out
    if origin in (list, set, frozenset) and isinstance(value, list):
        return (
            [e for i, v in enumerate(value) for e in _unknown_keys(v, args[0], f"{path}.{i}")]
            if args
            else []
        )
    if origin is tuple and isinstance(value, list) and args:
        elems = [args[0]] * len(value) if len(args) == 2 and args[1] is Ellipsis else list(args)
        return [
            e
            for i, (v, a) in enumerate(zip(value, elems, strict=True))
            for e in _unknown_keys(v, a, f"{path}.{i}")
        ]
    if origin is dict and isinstance(value, dict) and len(args) == 2:
        return [e for k, v in value.items() for e in _unknown_keys(v, args[1], f"{path}.{k}")]
    return []


def _validate_params(methodology: Methodology, params: dict[str, Any]) -> BaseModel:
    """Validate `params` against the methodology's model; every error, unknown keys included, names its dotted path."""
    unknown = _unknown_keys(params, methodology.params, "params")
    if unknown:
        raise RecordError("; ".join(unknown))
    try:
        validated: BaseModel = methodology.params.model_validate(params)
    except ValidationError as exc:
        raise RecordError(_errors(exc, "params")) from None
    return validated


def _loaded(
    directory: Path, record: ExperimentRecord, methodology: Methodology, text: str
) -> LoadedExperiment:
    try:
        params = _validate_params(methodology, record.params)
    except RecordError as exc:
        raise RecordError(f"{directory.name}: {exc}") from None
    return LoadedExperiment(
        directory, record, methodology, params, text, hashlib.sha256(text.encode()).hexdigest()
    )


def record_defaults(methodology: Methodology) -> dict[str, Any]:
    return {
        name: to_jsonable_python(field.get_default(call_default_factory=True))
        for name, field in methodology.params.model_fields.items()
        if not field.is_required()
    }


def _merge(base: dict[str, Any], over: dict[str, Any]) -> None:
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def _set_flag(params: dict[str, Any], flag: str) -> None:
    key, sep, text = flag.partition("=")
    if not sep or not key:
        raise RecordError(f"--param {flag!r}: expected key=value")
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RecordError(f"--param {flag!r}: value is not YAML: {exc}") from None
    *parents, last = key.split(".")
    node = params
    for part in parents:
        child = node.get(part)
        if child is None:
            # An optional nested model left at None: start it empty, so the
            # model's own defaults fill the rest when it validates.
            child = node[part] = {}
        if not isinstance(child, dict):
            raise RecordError(f"--param {flag!r}: {part!r} is not a mapping")
        node = child
    node[last] = value


def read_impairments_file(path: Path) -> list[dict[str, Any]]:
    """The impairment documents of a `{impairments: [...]}` YAML file (the shape `fabricgym run --impairments` takes); raises `RecordError` if it is unreadable or has no such list."""
    try:
        data = yaml.safe_load(Path(path).read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise RecordError(f"--impairments {path}: {exc}") from None
    listed = data.get("impairments") if isinstance(data, dict) else None
    if not isinstance(listed, list) or not all(isinstance(i, dict) for i in listed):
        raise RecordError(
            f"--impairments {path}: expected a mapping with an `impairments` list of mappings"
        )
    return listed


def build_record(
    methodology_id: str,
    *,
    name: str,
    target: str,
    param_flags: Sequence[str] = (),
    params_file: Path | None = None,
    run_args: Sequence[str] = (),
    impairments: Sequence[Mapping[str, Any]] | None = None,
    preset: str | None = None,
    params: Mapping[str, Any] | None = None,
    root: Path,
    cwd: Path,
    now: datetime | None = None,
    registry: MethodologyRegistry = default_methodology_registry,
    existing_ok: bool = False,
) -> LoadedExperiment:
    """Build a record in memory, writing nothing; raises `RecordError` for a bad name, parameter or an existing record.

    `preset` names one of the methodology's presets: its params go over the
    defaults (a params file and flags then override them) and its impairments
    are recorded unless `impairments` is given. `impairments` is the record's
    impairment documents: `None` means not given, so the preset's apply; any
    sequence, even an empty one, replaces them. `params` is merged where a
    params file is, for a caller holding them in memory (an embedder).
    `existing_ok` builds even when the record exists, for a caller that
    compares the two (a non-empty directory without a record still refuses).
    """
    try:
        methodology = load_methodology(methodology_id, registry)
    except UnknownMethodologyError as exc:
        raise RecordError(f"methodology: {exc}") from None
    try:
        _check_name(name)
    except ValueError as exc:
        raise RecordError(f"experiment: {exc}") from None
    directory = experiment_dir(root, name)
    exists = (directory / RECORD_FILE).exists()
    if exists and not existing_ok:
        raise RecordError(
            f"experiment {name!r} already exists in {root}; a changed experiment takes a new name"
        )
    if not exists and directory.is_dir() and any(directory.iterdir()):
        raise RecordError(
            f"experiment {name!r} has no record but {directory} is not empty (its old event "
            "log would attach to the new record); pick a new name or remove the directory"
        )

    chosen = None
    if preset is not None:
        chosen = next((p for p in methodology.presets if p.name == preset), None)
        if chosen is None:
            have = ", ".join(p.name for p in methodology.presets) or None
            raise RecordError(
                f"--preset {preset}: methodology {methodology.id} has no such preset; "
                f"it has{': ' + have if have else ' none'}"
            )
    values = record_defaults(methodology)
    if chosen is not None:
        _merge(values, copy.deepcopy(dict(chosen.params)))
    if impairments is None:
        impairments = chosen.impairments if chosen is not None else ()
    if params_file is not None:
        try:
            data = yaml.safe_load(Path(params_file).read_text())
        except (OSError, yaml.YAMLError) as exc:
            raise RecordError(f"--params {params_file}: {exc}") from None
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise RecordError(f"--params {params_file}: expected a mapping of parameters")
        _merge(values, data)
    if params is not None:
        _merge(values, copy.deepcopy(dict(params)))
    for flag in param_flags:
        _set_flag(values, flag)
    validated = _validate_params(methodology, values)
    validated = absolutize_paths(validated, cwd)

    candidate = cwd / target
    if not Path(target).is_absolute() and candidate.is_file():
        target = str(candidate)
    try:
        record = ExperimentRecord(
            methodology=methodology.id,
            experiment=name,
            target=target,
            run_args=list(run_args),
            preset=preset,
            impairments=[to_jsonable_python(dict(i)) for i in impairments or ()],
            created=(now or datetime.now(UTC)).replace(microsecond=0),
            params=validated.model_dump(mode="json"),
        )
    except ValidationError as exc:
        raise RecordError(_errors(exc, "")) from None
    return _loaded(directory, record, methodology, _render(record))


def write_bare_record(
    root: Path,
    name: str,
    methodology_id: str,
    *,
    target: str,
    now: datetime | None = None,
    params: Mapping[str, Any] | None = None,
    preset: str | None = None,
    impairments: Sequence[Mapping[str, Any]] = (),
) -> Path:
    """Write a record for a methodology id (parameterless unless given) and return its directory.

    Backs `fabricgym.testing.write_experiment_record`; not for CLI use. The
    methodology need not be installed and the params are unvalidated. Raises
    `RecordError` for a bad name, an existing record or a non-empty directory with no record.
    """
    try:
        record = ExperimentRecord(
            methodology=methodology_id,
            experiment=name,
            target=target,
            created=(now or datetime.now(UTC)).replace(microsecond=0),
            params=dict(params or {}),
            preset=preset,
            impairments=[dict(i) for i in impairments],
        )
    except ValidationError as exc:
        raise RecordError(_errors(exc, "")) from None
    directory = experiment_dir(root, name)
    path = directory / RECORD_FILE
    if path.exists():
        raise RecordError(f"experiment {name!r} already exists in {root}")
    if directory.is_dir() and any(directory.iterdir()):
        raise RecordError(
            f"experiment {name!r} has no record but {directory} is not empty (its old event "
            "log would attach to the new record); pick a new name or remove the directory"
        )
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, _render(record))
    return directory


def _reread(loaded: LoadedExperiment) -> LoadedExperiment:
    text = (loaded.directory / RECORD_FILE).read_text()
    record = ExperimentRecord.model_validate(yaml.safe_load(text))
    return _loaded(loaded.directory, record, loaded.methodology, text)


def write_record(loaded: LoadedExperiment) -> LoadedExperiment:
    """Write `experiment.yaml` for a built record and return it re-read; raises `RecordError` if one exists."""
    path = loaded.directory / RECORD_FILE
    if path.exists():
        raise RecordError(
            f"experiment {loaded.name!r} already exists in {loaded.directory.parent.parent}"
        )
    loaded.directory.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, loaded.text)
    return _reread(loaded)


def load_record(
    root: Path, name: str, *, registry: MethodologyRegistry = default_methodology_registry
) -> LoadedExperiment:
    """Read and validate an experiment's record; raises `RecordError` if it is missing or invalid."""
    directory = experiment_dir(root, name)
    path = directory / RECORD_FILE
    if not path.is_file():
        raise RecordError(
            f"no experiment {name!r} in {root}; create it with `fabricgym experiment create`"
        )
    text = path.read_text()
    try:
        record = ExperimentRecord.model_validate(yaml.safe_load(text))
    except yaml.YAMLError as exc:
        raise RecordError(f"{path}: not YAML: {exc}") from None
    except ValidationError as exc:
        raise RecordError(f"{path}: {_errors(exc, '')}") from None
    if record.experiment != name:
        raise RecordError(f"{path}: experiment is {record.experiment!r}, not {name!r}")
    try:
        methodology = load_methodology(record.methodology, registry)
    except UnknownMethodologyError as exc:
        raise RecordError(f"{path}: methodology: {exc}") from None
    return _loaded(directory, record, methodology, text)


def freeze(loaded: LoadedExperiment, resolved: BaseModel) -> LoadedExperiment:
    """Write the resolved params into the record, keeping the operator's own under `requested`; returns it re-read."""
    frozen = resolved.model_dump(mode="json")
    update: dict[str, Any] = {"params": frozen}
    if frozen != loaded.record.params and loaded.record.requested is None:
        update["requested"] = loaded.record.params
    record = loaded.record.model_copy(update=update)
    atomic_write_text(loaded.directory / RECORD_FILE, _render(record))
    return _reread(loaded)


def record_schema(methodology: Methodology) -> dict[str, Any]:
    """The JSON schema of an experiment record (``experiment.yaml``) for a methodology.

    The record's own keys, with ``params`` checked against the methodology's
    parameter model, so an editor can check a record as it is typed.
    ``created`` is a YAML timestamp, which a YAML loader reads as a date, so
    the schema states no type for it. ``fabricgym experiment validate``
    remains the full check: it also checks the target and the plan.

    Args:
        methodology: The methodology the record names.

    Returns:
        A JSON schema (draft 2020-12), a new dict on each call.

    Since: v1.0.0
    """
    schema = ExperimentRecord.model_json_schema()
    params = methodology.params.model_json_schema()
    defs = {**schema.get("$defs", {}), **params.pop("$defs", {})}
    schema["properties"]["params"] = params
    schema["properties"]["created"] = {
        "title": "Created",
        "description": "When `fabricgym experiment create` wrote the record.",
    }
    schema["additionalProperties"] = False
    if defs:
        schema["$defs"] = defs
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return schema
