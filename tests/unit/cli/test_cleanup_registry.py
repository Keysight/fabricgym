"""Tests for the CleanupAction registry primitives."""

import pytest

from fabricgym._cli import _cleanup_registry as reg


@pytest.fixture(autouse=True)
def reset_registry():
    """Each test gets a clean registry."""
    saved = list(reg._REGISTRY)
    reg._REGISTRY.clear()
    yield
    reg._REGISTRY.clear()
    reg._REGISTRY.extend(saved)


def test_register_cleanup_returns_function_unchanged():
    @reg.register_cleanup(name="x", summary="X cleanup")
    def my_handler():
        return "ran"

    assert my_handler() == "ran"  # decorator does not mutate behavior


def test_register_cleanup_appends_to_registry():
    @reg.register_cleanup(name="x", summary="X cleanup")
    def my_handler():
        pass

    actions = reg.all_cleanup_actions()
    assert len(actions) == 1
    assert actions[0].name == "x"
    assert actions[0].summary == "X cleanup"
    assert actions[0].handler is my_handler


def test_register_cleanup_supports_depends_on():
    @reg.register_cleanup(name="a", summary="A")
    def a():
        pass

    @reg.register_cleanup(name="b", summary="B", depends_on=["a"])
    def b():
        pass

    by_name = {act.name: act for act in reg.all_cleanup_actions()}
    assert by_name["b"].depends_on == ("a",)
    assert by_name["a"].depends_on == ()


def test_duplicate_name_raises():
    @reg.register_cleanup(name="dup", summary="first")
    def first():
        pass

    with pytest.raises(ValueError, match="already registered"):

        @reg.register_cleanup(name="dup", summary="second")
        def second():
            pass
