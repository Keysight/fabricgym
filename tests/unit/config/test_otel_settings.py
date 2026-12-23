from typing import Any

import pytest
from pydantic import ValidationError

from fabricgym._config.settings import OtelSettings, OtelSinkSettings, TelemetrySettings

pytestmark = pytest.mark.unit

GOOD: dict[str, Any] = {
    "name": "kt-lab",
    "exporter": "clickhouse",
    "signals": ["metrics", "logs"],
    "preflight": "ch.example:9000",
    "schema_check": "http://ch.example:8123",
    "env": {"CH_PASSWORD": "kt-lab-ch.password"},
    "config": {
        "endpoint": "tcp://ch.example:9000",
        "create_schema": False,
        "password": "${env:CH_PASSWORD}",
    },
}


def test_defaults():
    s = TelemetrySettings().otel
    assert (s.roll_interval_s, s.sink_drain_timeout_s, s.sync_timeout_s, s.sinks) == (
        5.0,
        30.0,
        60.0,
        [],
    )


def test_valid_sink_parses():
    assert OtelSinkSettings(**GOOD).signals == ["metrics", "logs"]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Bad Name"},
        {"signals": []},
        {"signals": ["metrics", "metrics"]},
        {"signals": ["profiles"]},
        {"preflight": "no-port"},
        {"preflight": "host:99999"},
        {"schema_check": "ch.example:8123"},
        {"env": {"lower": "a.password"}},
        {"env": {"CH_PASSWORD": "no-field"}},
        {"unknown": 1},
    ],
)
def test_invalid_envelopes_are_errors(change):
    with pytest.raises(ValidationError):
        OtelSinkSettings(**{**GOOD, **change})


def test_duplicate_sink_names_rejected():
    with pytest.raises(ValidationError, match="duplicate"):
        OtelSettings(sinks=[GOOD, GOOD])
