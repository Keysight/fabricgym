"""The site-files contract: SITE_FILES_GROUP replies checked by site_files_problem."""

from __future__ import annotations

from typing import Any

import pytest

from fabricgym.methodologies import SITE_FILES_GROUP, SITE_FILES_SCHEMA, site_files_problem

pytestmark = pytest.mark.unit


def entry(path: str, kind: str = "kt-config") -> dict[str, Any]:
    return {"path": path, "kind": kind, "label": "c", "origin": "authored", "schema": None}


def reply(files: list[dict[str, Any]], block_schema: Any = None) -> dict[str, Any]:
    return {"format": 1, "files": files, "block_schema": block_schema}


def test_group_and_schema_are_published():
    assert SITE_FILES_GROUP == "fabricgym.site_files"
    assert SITE_FILES_SCHEMA["properties"]["files"]["maxItems"] == 100


def test_a_valid_reply_has_no_problem():
    good = reply(
        [entry("/abs/c.yaml"), {**entry("/abs/t.xml", "kt-topology"), "extra": 1}],
        {"type": "object"},
    )
    assert site_files_problem(good, "kt") is None


@pytest.mark.parametrize(
    ("bad", "says"),
    [
        ("not a dict", "reply"),
        ({"format": 2, "files": [], "block_schema": None}, "format"),
        ({"format": 1, "block_schema": None}, "files"),
        ({"format": 1, "files": [{"path": "/x"}], "block_schema": None}, "files/0"),
        (reply([entry("rel/c.yaml")]), "not absolute"),
        (reply([{**entry("/abs/c.yaml"), "origin": "other"}]), "origin"),
        (reply([entry("/abs/c.yaml", kind="other-config")]), "kt-<id>"),
        (reply([entry("/abs/c.yaml", kind="kt-")]), "kt-<id>"),
        (reply([entry("/abs/nul\0byte.yaml")]), "cannot be resolved"),
        (reply([{**entry("/abs/c.yaml"), "schema": {"type": 5}}]), "not a valid JSON Schema"),
        (reply([], {"type": 5}), "not a valid JSON Schema"),
        (reply([entry(f"/abs/{i}.yaml") for i in range(101)]), "files"),
    ],
    ids=[
        "notdict",
        "format",
        "nofiles",
        "shortentry",
        "relative",
        "origin",
        "kindprefix",
        "emptykindid",
        "nulpath",
        "badfileschema",
        "badblockschema",
        "toomany",
    ],
)
def test_each_break_of_the_contract_is_named(bad: Any, says: str):
    problem = site_files_problem(bad, "kt")
    assert problem is not None and says in problem
