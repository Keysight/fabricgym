"""Sink configuration checks, credential resolution and pre-start preflights.

Every sink problem found before the workload starts is an error
(docs/site/contributing/design/otel-collection.md#sinks); only mid-run sink failures warn.
"""

from __future__ import annotations

import re
import socket
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.settings import OtelSinkSettings
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._infrastructure.telemetry.otel.schema import (
    SIGNAL_TABLES,
    SIGNALS,
    SPOOL_RECEIVER,
    columns,
)

_ENV_REF = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
# A config key is secret-bearing when its final segment (split on "_" and "-",
# case-insensitive) is one of these; so client_secret, access_token, X-API-Key
# and a bare ``key`` under ``api`` are all covered.
_SECRET_SEGMENTS = frozenset(
    {"password", "passwd", "token", "secret", "key", "apikey", "authorization"}
)
# Known non-secret keys that would otherwise false-positive (loadbalancing exporter).
_NON_SECRET_KEYS = frozenset({"routing_key"})
# A secret value is exactly one env reference, optionally behind an auth scheme word.
_SECRET_VALUE = re.compile(r"(?:[A-Za-z]+ )?\$\{env:[A-Za-z_][A-Za-z0-9_]*\}")


def _is_secret_key(key: str) -> bool:
    key = re.sub(r"\[\d+\]$", "", key).lower()
    if key in _NON_SECRET_KEYS:
        return False
    return re.split(r"[_-]", key)[-1] in _SECRET_SEGMENTS


# Component ids the rendered collector config owns (durable spool writers/readers).
RESERVED_COMPONENT_IDS = frozenset(
    f"{prefix}/{signal}" for prefix in ("file", SPOOL_RECEIVER) for signal in SIGNALS
)

_CLICKHOUSE_TABLE_KEYS = (
    "logs_table_name",
    "traces_table_name",
    "metrics_table_name",
    "metrics_tables",
)


class OtelConfigError(TelemetryError):
    """A sink or collector configuration problem, found before the workload starts."""


def _walk(value: Any, path: str = "") -> Iterator[tuple[str, str, Any]]:
    """(dotted path, last key, leaf value) for every leaf in a nested config."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, path.rsplit(".", 1)[-1], value


def check_sink_config(sink: OtelSinkSettings) -> None:
    problems: list[str] = []
    if f"{sink.exporter}/{sink.name}" in RESERVED_COMPONENT_IDS:
        problems.append(
            f"{sink.exporter}/{sink.name} collides with a collector component "
            "FabricGym owns; rename the sink"
        )
    for path, key, value in _walk(sink.config):
        refs = _ENV_REF.findall(value) if isinstance(value, str) else []
        for var in refs:
            if var not in sink.env:
                problems.append(f"config.{path}: ${{env:{var}}} is not declared in env")
        if _is_secret_key(key) and not (isinstance(value, str) and _SECRET_VALUE.fullmatch(value)):
            problems.append(
                f"config.{path}: inline secret; reference a credential via env and ${{env:VAR}}"
            )
    if sink.exporter == "clickhouse":
        if sink.config.get("create_schema", True) is not False:
            problems.append(
                "clickhouse sinks need create_schema: false; apply FabricGym's tables with "
                "`fabricgym telemetry otel ddl`"
            )
        if sink.config.get("json"):
            problems.append("clickhouse json: true writes a different schema; remove it")
        if any(k in sink.config for k in _CLICKHOUSE_TABLE_KEYS):
            problems.append(
                "clickhouse table names are fixed by FabricGym's schema; remove "
                + ", ".join(k for k in _CLICKHOUSE_TABLE_KEYS if k in sink.config)
            )
        if sink.schema_check is None:
            problems.append("clickhouse sinks need schema_check: http://<host>:8123")
    if sink.schema_check is not None and sink.exporter not in SCHEMA_CHECKS:
        problems.append(f"schema_check is set but exporter {sink.exporter!r} has no schema check")
    if problems:
        raise OtelConfigError(f"OTLP sink {sink.name!r}: " + "; ".join(problems))


def resolve_sink_env(
    sink_list: Iterable[OtelSinkSettings], credential_store: CredentialStore | None
) -> dict[str, str]:
    env: dict[str, str] = {}
    origin: dict[str, str] = {}
    for sink in sink_list:
        for var, ref in sink.env.items():
            if credential_store is None:
                raise OtelConfigError(
                    f"OTLP sink {sink.name!r} needs a credential store for env {var}"
                )
            entry, field = ref.split(".", 1)
            if entry not in credential_store:
                raise OtelConfigError(f"OTLP sink {sink.name!r}: credential {entry!r} is missing")
            value = getattr(credential_store[entry], field, None)
            if not isinstance(value, str):
                raise OtelConfigError(
                    f"OTLP sink {sink.name!r}: credential {entry!r} has no field {field!r}"
                )
            if var in env and origin[var] != ref:
                raise OtelConfigError(
                    f"env {var} is declared by two sinks with different credentials"
                )
            env[var], origin[var] = value, ref
    return env


def tcp_preflight(sink: OtelSinkSettings, timeout: float = 3.0) -> None:
    host, _, port = sink.preflight.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return
    except OSError as exc:
        raise OtelConfigError(
            f"OTLP sink {sink.name!r} is unreachable at {sink.preflight}: {exc}"
        ) from exc


def _expand(value: Any, env: Mapping[str, str]) -> str:
    return _ENV_REF.sub(lambda m: env.get(m.group(1), ""), str(value))


_COLUMNS_SQL = (
    "SELECT table, name, type FROM system.columns "
    "WHERE database = {db:String} AND default_kind NOT IN ('MATERIALIZED', 'ALIAS', 'EPHEMERAL') FORMAT TabSeparated"
)


def check_clickhouse_schema(
    sink: OtelSinkSettings,
    env: Mapping[str, str],
    *,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
) -> None:
    """The sink database must hold FabricGym's tables, exact names and types."""
    if sink.schema_check is None:
        raise OtelConfigError(f"OTLP sink {sink.name!r}: schema_check URL is not set")
    database = str(sink.config.get("database", "default"))
    url = f"{sink.schema_check.rstrip('/')}/?param_db={urllib.parse.quote(database)}"
    request = urllib.request.Request(
        url,
        data=_COLUMNS_SQL.encode(),
        headers={
            "X-ClickHouse-User": _expand(sink.config.get("username", "default"), env),
            "X-ClickHouse-Key": _expand(sink.config.get("password", ""), env),
        },
    )
    try:
        with urlopen(request, timeout=10) as response:
            body = response.read().decode()
    except OSError as exc:
        raise OtelConfigError(
            f"OTLP sink {sink.name!r}: schema check failed at {url}: {exc}"
        ) from exc
    found: dict[str, dict[str, str]] = {}
    for line in body.splitlines():
        if line:
            table, name, ch_type = line.split("\t")
            found.setdefault(table, {})[name] = ch_type
    problems: list[str] = []
    for signal in sink.signals:
        for table in SIGNAL_TABLES[signal]:
            have = found.get(table)
            if have is None:
                problems.append(f"{table}: missing")
                continue
            expected = {col.name for col in columns(table)}
            problems.extend(
                f"{table}.{name}: unexpected column" for name in have if name not in expected
            )
            for col in columns(table):
                actual = have.get(col.name)
                if actual is None:
                    problems.append(f"{table}.{col.name}: missing column")
                elif actual != col.ch_type:
                    problems.append(f"{table}.{col.name}: expected {col.ch_type}, found {actual}")
    if problems:
        raise OtelConfigError(
            f"OTLP sink {sink.name!r}: database {database!r} does not hold FabricGym's schema:\n  "
            + "\n  ".join(problems)
            + f"\nApply it with: fabricgym telemetry otel ddl --database {database}"
        )


SCHEMA_CHECKS: dict[str, Callable[[OtelSinkSettings, Mapping[str, str]], None]] = {
    "clickhouse": check_clickhouse_schema,
}


def run_preflights(sink_list: Iterable[OtelSinkSettings], env: Mapping[str, str]) -> None:
    for sink in sink_list:
        tcp_preflight(sink)
        if sink.schema_check is not None:
            SCHEMA_CHECKS[sink.exporter](sink, env)
