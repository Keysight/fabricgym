"""Each core handle lists exactly the columns its builder produces."""

import pytest

from fabricgym._reporting.tables import _BUILDERS, CORE_SOURCE_HANDLES, default_source_registry

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("handle", CORE_SOURCE_HANDLES, ids=str)
def test_a_core_handle_lists_its_builders_columns(handle, telemetry_run, stored_run):
    slug = str(handle).removeprefix("fabricgym.")
    built = 0
    for run in (telemetry_run, stored_run):
        frame = _BUILDERS[slug](run.loader)
        if frame is None:
            continue
        built += 1
        assert list(frame.columns) == list(handle.columns)
    assert built, f"no fixture run builds {handle}; the test would pass vacuously"


@pytest.mark.parametrize("handle", CORE_SOURCE_HANDLES, ids=str)
def test_a_core_handle_names_a_registered_source(handle):
    assert default_source_registry.get(str(handle)).name == handle


@pytest.mark.parametrize("handle", CORE_SOURCE_HANDLES, ids=str)
def test_core_sources_stay_schema_free(handle):
    # A schema here would be validated at render time; see docs/site/contributing/design/reporting.md#authoring.
    assert default_source_registry.get(str(handle)).schema is None
