"""Every corpus query returns identical rows under chDB over the run directory
and under ClickHouse fed by the real exporter."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fabricgym._infrastructure.telemetry.otel.sql import otel_sql_session
from tests.integration.otel.conftest import (  # noqa: F401 - pytestmark applies the markers
    ClickHouse,
    ch_sink,
    new_run_dir,
    post,
    pytestmark,
    start_collection,
)
from tests.integration.otel.otel_requests import forwarder_like_requests

pytest.importorskip("chdb")

T0 = 1_791_249_944_000_000_000
CORPUS = [
    json.loads(line)["q"]
    for line in (Path(__file__).parent / "corpus.jsonl").read_text().splitlines()
]
SUFFIX = "\nSETTINGS output_format_json_quote_64bit_integers = 1\nFORMAT JSONEachRow"


# Queries whose `hosts` column is arrayStringConcat(groupUniqArrayIf(...)).
# ClickHouse documents groupUniqArray's element order as unspecified, so only
# that column's tokens are compared as a set; every other column is exact.
UNORDERED_HOSTS = {0, 1}


def _rows(text: str, *, unordered_hosts: bool = False) -> list[str]:
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    if unordered_hosts:
        for row in rows:
            row["hosts"] = ", ".join(sorted(row["hosts"].split(", ")))
    return sorted(json.dumps(row, sort_keys=True) for row in rows)


@pytest.fixture(scope="module")
def corpus_run(
    tmp_path_factory: pytest.TempPathFactory, clickhouse: ClickHouse
) -> Iterator[tuple[Path, Any]]:
    clickhouse.apply_ddl("otel")
    run_dir = new_run_dir(tmp_path_factory.mktemp("corpus"))
    otel = start_collection(run_dir, sinks=[ch_sink(clickhouse, "otel")])
    try:
        for signal, requests in forwarder_like_requests(["case_a", "case_b", "case_c"], T0).items():
            for request in requests:
                post(otel.endpoint, signal, request)
        otel.stop()
    except BaseException:
        otel.abort()
        raise
    session = otel_sql_session([run_dir])
    yield run_dir, session
    session.close()  # chDB allows one live session per process


@pytest.mark.parametrize("index", range(len(CORPUS)))
def test_query_matches_clickhouse(
    index: int, corpus_run: tuple[Path, Any], clickhouse: ClickHouse
) -> None:
    _, session = corpus_run
    q = CORPUS[index] + SUFFIX
    unordered = index in UNORDERED_HOSTS
    ours = _rows(str(session.query(q)), unordered_hosts=unordered)
    theirs = _rows(clickhouse.query(q).decode(), unordered_hosts=unordered)
    assert ours == theirs


def test_corpus_is_not_vacuous(corpus_run: tuple[Path, Any]) -> None:
    _, session = corpus_run
    non_empty = sum(1 for q in CORPUS if str(session.query(q + SUFFIX)).strip())
    assert non_empty >= 20, (
        f"only {non_empty} of {len(CORPUS)} queries return rows; extend the fixture"
    )
