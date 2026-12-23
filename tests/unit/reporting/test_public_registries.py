"""The registries ``generate()`` and ``check()`` take are importable from the public surface."""

import inspect

import pytest

from fabricgym import reporting


@pytest.mark.unit
@pytest.mark.parametrize("func", [reporting.generate, reporting.check])
def test_generate_registry_params_are_public_types(func) -> None:
    params = inspect.signature(func).parameters
    assert isinstance(params["role_registry"].default, reporting.RoleRegistry)
    assert isinstance(params["source_registry"].default, reporting.SourceRegistry)


@pytest.mark.unit
def test_defaults_are_the_registries_the_functions_default_to() -> None:
    params = inspect.signature(reporting.generate).parameters
    assert params["role_registry"].default is reporting.default_role_registry
    assert params["source_registry"].default is reporting.default_source_registry
