import io
import socket
from typing import Any

import pytest

from fabricgym._config.settings import OtelSinkSettings
from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential
from fabricgym._infrastructure.telemetry.otel import schema, sinks

pytestmark = pytest.mark.unit


def _sink(**kw: Any) -> OtelSinkSettings:
    base: dict[str, Any] = {
        "name": "kt",
        "exporter": "clickhouse",
        "signals": ["metrics"],
        "preflight": "127.0.0.1:9",
        "schema_check": "http://127.0.0.1:8123",
        "env": {"CH_PASSWORD": "ch.password"},
        "config": {
            "endpoint": "tcp://x:9000",
            "database": "otel",
            "create_schema": False,
            "password": "${env:CH_PASSWORD}",
        },
    }
    base.update(kw)
    return OtelSinkSettings(**base)


STORE = CredentialStore({"ch": PasswordCredential(username="u", password="s3cret")})


def test_valid_clickhouse_sink_passes():
    sinks.check_sink_config(_sink())


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ({"endpoint": "e", "create_schema": False, "password": "literal"}, "inline secret"),
        (
            {"endpoint": "e", "create_schema": False, "headers": {"Authorization": "Bearer abc"}},
            "inline secret",
        ),
        ({"endpoint": "e", "create_schema": False, "api_key": 42}, "inline secret"),
        ({"endpoint": "e", "create_schema": False, "password": "${env:OTHER}"}, "not declared"),
        ({"endpoint": "e"}, "create_schema: false"),
        ({"endpoint": "e", "create_schema": True}, "create_schema: false"),
        ({"endpoint": "e", "create_schema": False, "json": True}, "json"),
        ({"endpoint": "e", "create_schema": False, "logs_table_name": "x"}, "table names"),
        ({"endpoint": "e", "create_schema": False, "metrics_tables": {}}, "table names"),
    ],
)
def test_config_errors(config, match):
    with pytest.raises(sinks.OtelConfigError, match=match):
        sinks.check_sink_config(_sink(config=config))


def test_secret_with_env_reference_in_a_template_is_allowed():
    sinks.check_sink_config(
        _sink(
            exporter="otlphttp",
            schema_check=None,
            env={"TOK": "ch.password"},
            config={"headers": {"Authorization": "Bearer ${env:TOK}"}},
        )
    )


def test_clickhouse_requires_schema_check():
    with pytest.raises(sinks.OtelConfigError, match="schema_check"):
        sinks.check_sink_config(_sink(schema_check=None))


def test_schema_check_on_unregistered_exporter_is_an_error():
    with pytest.raises(sinks.OtelConfigError, match="no schema check"):
        sinks.check_sink_config(_sink(exporter="otlphttp", config={}, env={}))


def test_resolve_env_reads_credential_fields():
    assert sinks.resolve_sink_env([_sink()], STORE) == {"CH_PASSWORD": "s3cret"}


@pytest.mark.parametrize(
    ("store", "env", "match"),
    [
        (None, {"CH_PASSWORD": "ch.password"}, "credential store"),
        (STORE, {"CH_PASSWORD": "missing.password"}, "is missing"),
        (STORE, {"CH_PASSWORD": "ch.token"}, "no field"),
    ],
)
def test_resolve_env_errors(store, env, match):
    with pytest.raises(sinks.OtelConfigError, match=match):
        sinks.resolve_sink_env([_sink(env=env)], store)


def test_conflicting_env_across_sinks_is_an_error():
    store = CredentialStore(
        {
            "ch": PasswordCredential(username="u", password="a"),
            "ch2": PasswordCredential(username="u", password="b"),
        }
    )
    a = _sink(name="a")
    b = _sink(name="b", env={"CH_PASSWORD": "ch2.password"})
    with pytest.raises(sinks.OtelConfigError, match="CH_PASSWORD"):
        sinks.resolve_sink_env([a, b], store)


def test_tcp_preflight_refused_is_an_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # bound but not listening -> refused
        with pytest.raises(sinks.OtelConfigError, match="unreachable"):
            sinks.tcp_preflight(_sink(preflight=f"127.0.0.1:{port}"), timeout=1)


def test_tcp_preflight_ok():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        sinks.tcp_preflight(_sink(preflight=f"127.0.0.1:{s.getsockname()[1]}"), timeout=1)


def _tsv_for(tables, override=None):
    lines = []
    for t in tables:
        for c in schema.columns(t):
            ch_type = (override or {}).get((t, c.name), c.ch_type)
            lines.append(f"{t}\t{c.name}\t{ch_type}")
    return ("\n".join(lines) + "\n").encode()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_clickhouse_schema_check_passes_on_exact_schema():
    seen = {}

    def urlopen(req, timeout):
        seen["url"], seen["headers"] = req.full_url, dict(req.header_items())
        return _Resp(_tsv_for(schema.SIGNAL_TABLES["metrics"]))

    sinks.check_clickhouse_schema(_sink(), {"CH_PASSWORD": "s3cret"}, urlopen=urlopen)
    assert "param_db=otel" in seen["url"]
    assert seen["headers"]["X-clickhouse-key"] == "s3cret"


def test_clickhouse_schema_check_reports_second_precision_and_missing_tables():
    body = _tsv_for(["otel_metrics_gauge"], {("otel_metrics_gauge", "TimeUnix"): "DateTime"})

    def urlopen(req, timeout):
        return _Resp(body)

    with pytest.raises(sinks.OtelConfigError) as err:
        sinks.check_clickhouse_schema(_sink(), {"CH_PASSWORD": "x"}, urlopen=urlopen)
    text = str(err.value)
    assert "otel_metrics_gauge.TimeUnix: expected DateTime64(9), found DateTime" in text
    assert "otel_metrics_sum: missing" in text
    assert "fabricgym telemetry otel ddl --database otel" in text


@pytest.mark.parametrize(
    "config",
    [
        {"client_secret": "x"},
        {"access_token": "x"},
        {"auth_token": "x"},
        {"api": {"key": "x"}},
        {"headers": {"X-API-Key": "x"}},
        {"password": "s3cret${env:CH_PASSWORD}"},
        {"password": "Bearer ${env:CH_PASSWORD} extra"},
    ],
)
def test_inline_secrets_under_common_keys_are_rejected(config):
    config = {"endpoint": "e", "create_schema": False, **config}
    with pytest.raises(sinks.OtelConfigError, match="inline secret") as err:
        sinks.check_sink_config(_sink(config=config))
    assert "s3cret" not in str(err.value)


@pytest.mark.parametrize(
    "config",
    [
        {"password": "${env:CH_PASSWORD}"},
        {"headers": {"Authorization": "Bearer ${env:CH_PASSWORD}"}},
        {"routing_key": "traceID"},
    ],
)
def test_env_referenced_secrets_and_known_non_secret_keys_are_accepted(config):
    config = {"endpoint": "e", "create_schema": False, **config}
    sinks.check_sink_config(_sink(config=config))


def test_clickhouse_schema_check_rejects_unexpected_column_but_allows_extra_tables():
    body = (
        _tsv_for(schema.SIGNAL_TABLES["metrics"])
        + b"otel_metrics_gauge\tExtra\tString\nother_table\tc\tString\n"
    )

    def urlopen(req, timeout):
        return _Resp(body)

    with pytest.raises(sinks.OtelConfigError) as err:
        sinks.check_clickhouse_schema(_sink(), {"CH_PASSWORD": "x"}, urlopen=urlopen)
    assert "otel_metrics_gauge.Extra: unexpected column" in str(err.value)
    assert "other_table" not in str(err.value)


@pytest.mark.parametrize(
    ("exporter", "name"),
    [("file", "metrics"), ("file", "logs"), ("file", "traces"), ("otlp_json_file", "traces")],
)
def test_sink_colliding_with_reserved_component_is_an_error(exporter, name):
    with pytest.raises(sinks.OtelConfigError, match=f"{exporter}/{name} collides"):
        sinks.check_sink_config(
            _sink(name=name, exporter=exporter, config={}, env={}, schema_check=None)
        )
