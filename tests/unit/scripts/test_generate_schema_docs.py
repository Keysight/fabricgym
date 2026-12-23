"""The fabric schemas render to a complete field reference.

The docs site's configuration pages are rendered from the committed schemas
in fabric/schemas/. Every field must reach them with a description, and no
raw schema construct may leak into a row.
"""

from __future__ import annotations

import re

import pytest
from fabricgym_docs.schema_page import render_fabric_files


@pytest.fixture(scope="module")
def generated_docs() -> str:
    result: str = render_fabric_files()
    return result


def test_every_field_row_has_a_description_and_no_raw_schema_artifacts(
    generated_docs: str,
) -> None:
    table_rows = [line for line in generated_docs.splitlines() if line.startswith("| `")]
    assert table_rows, "expected at least one field row in the generated docs"
    # Split on unescaped pipes only -- rendered union types use an escaped
    # "\|" separator so they don't get mistaken for table-cell boundaries.
    unescaped_pipe = re.compile(r"(?<!\\)\|")
    for row in table_rows:
        cells = [c.strip() for c in unescaped_pipe.split(row.strip("|"))]
        assert len(cells) == 4, f"malformed table row: {row!r}"
        _field, _type, _default, description = cells
        assert description, f"field row missing a description: {row!r}"
        assert "$ref" not in row, f"unresolved $ref leaked into row: {row!r}"
        assert "{...}" not in row, f"raw schema artifact leaked into row: {row!r}"
