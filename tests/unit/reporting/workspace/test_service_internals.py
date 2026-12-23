"""``open_query_service`` wiring that the public surface does not expose."""

import pytest

from fabricgym import runs
from fabricgym._reporting.roles import default_role_registry
from fabricgym._reporting.tables import default_source_registry

pytestmark = pytest.mark.unit


def test_default_registries_are_the_process_wide_ones(tmp_path):
    svc = runs.open_query_service(tmp_path)
    try:
        assert svc._workspace._sources is default_source_registry
        assert svc._workspace._roles is default_role_registry
    finally:
        svc.close()


def test_given_specs_get_fresh_registries(tmp_path):
    svc = runs.open_query_service(tmp_path, sources=(), roles=())
    try:
        assert svc._workspace._sources is not default_source_registry
        assert svc._workspace._roles is not default_role_registry
    finally:
        svc.close()
