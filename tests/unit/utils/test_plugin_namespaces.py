"""The table of namespaces each plugin package declares, and the prefix check on ids."""

import pytest

from fabricgym._utils import plugin_namespaces
from fabricgym._utils.plugin_namespaces import namespace_table, reset_namespace_table


@pytest.fixture(autouse=True)
def _fresh_table():
    reset_namespace_table()
    yield
    reset_namespace_table()


def _declare(monkeypatch, *declarations):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: list(declarations))


def test_ids_under_the_namespace_are_allowed(monkeypatch):
    _declare(monkeypatch, ("fabricgym-widget", "widget"))
    table = namespace_table()
    assert table.check("fabricgym-widget", "widget.ccl_sweep") is None
    assert table.check("fabricgym-widget", "widget") is None


def test_dot_boundary(monkeypatch):
    _declare(monkeypatch, ("fabricgym-widget", "widget"))
    table = namespace_table()
    for name in ("widgetx.sweep", "widget_extra.x"):
        reason = table.check("fabricgym-widget", name)
        assert reason == (
            f"package 'fabricgym-widget' owns namespace 'widget', so it may not register {name!r}"
        )


def test_undeclared_package_is_refused_everything(monkeypatch):
    _declare(monkeypatch)
    reason = namespace_table().check("acme", "acme.x")
    assert reason is not None
    assert "declares no namespace" in reason


def test_core_and_distless_entries_are_trusted(monkeypatch):
    _declare(monkeypatch)
    table = namespace_table()
    assert table.check("fabricgym", "acme.widget") is None
    assert table.check(None, "anything") is None
    assert table.namespace_of("fabricgym") == "fabricgym"
    assert table.namespace_of(None) is None


@pytest.mark.parametrize("bad", ["", "Widget", "widget..x", " widget", "fabricgym", "fabricgym.x"])
def test_malformed_or_reserved_namespaces_are_refused(monkeypatch, bad):
    _declare(monkeypatch, ("p", bad))
    table = namespace_table()
    assert "p" in table.refusals
    assert "p" not in table.namespaces
    reason = table.check("p", "widget.x")
    assert reason == (
        f"package 'p' may not register 'widget.x': its namespace declaration is refused "
        f"because it {table.refusals['p']}"
    )


def test_two_declarations_by_one_package_are_refused(monkeypatch):
    _declare(monkeypatch, ("p", "a"), ("p", "b"))
    table = namespace_table()
    assert "p" in table.refusals
    assert "p" not in table.namespaces


@pytest.mark.parametrize(("ns_a", "ns_b"), [("acme", "acme.pairs"), ("widget", "widget")])
def test_equal_or_nested_namespaces_refuse_both(monkeypatch, ns_a, ns_b):
    _declare(monkeypatch, ("a", ns_a), ("b", ns_b))
    table = namespace_table()
    assert not table.namespaces
    assert "b" in table.refusals["a"]
    assert "a" in table.refusals["b"]


def test_package_names_are_canonicalized(monkeypatch):
    _declare(monkeypatch, ("Fabricgym_WIDGET", "widget"))
    table = namespace_table()
    assert table.check("fabricgym-widget", "widget.x") is None
    assert table.namespace_of("fabricgym-widget") == "widget"


def test_declarations_read_metadata_without_loading(monkeypatch):
    class _Ep:
        group = plugin_namespaces.NAMESPACE_GROUP
        name = "widget"

        def load(self):
            raise AssertionError("entry point must not be loaded")

    class _Other:
        group = "fabricgym.workloads"
        name = "x"

        def load(self):
            raise AssertionError("entry point must not be loaded")

    class _Dist:
        metadata = {"Name": "fabricgym-widget"}
        entry_points = [_Ep(), _Other()]

    monkeypatch.setattr(plugin_namespaces.importlib.metadata, "distributions", lambda: [_Dist()])
    assert plugin_namespaces._declarations() == [("fabricgym-widget", "widget")]


def test_identical_duplicate_declarations_are_one(monkeypatch):
    _declare(monkeypatch, ("p", "widget"), ("P", "widget"))
    table = namespace_table()
    assert table.namespaces == {"p": "widget"}
    assert not table.refusals


def test_broken_distributions_are_skipped(monkeypatch):
    class _Broken:
        @property
        def metadata(self):
            raise OSError("unreadable")

    class _NoMetadata:
        metadata = None
        entry_points = []

    class _Ep:
        group = plugin_namespaces.NAMESPACE_GROUP
        name = "widget"

    class _Good:
        metadata = {"Name": "fabricgym-widget"}
        entry_points = [_Ep()]

    monkeypatch.setattr(
        plugin_namespaces.importlib.metadata,
        "distributions",
        lambda: [_Broken(), _NoMetadata(), _Good()],
    )
    assert plugin_namespaces._declarations() == [("fabricgym-widget", "widget")]
