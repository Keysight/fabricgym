import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabricgym._methodologies import registry as reg
from fabricgym._utils import plugin_namespaces
from tests.unit.methodologies.helpers import make_methodology


def test_register_get_and_duplicate():
    r = reg.MethodologyRegistry()
    e = make_methodology()
    r.register(e)
    assert r.get("test.exp") is e and r.names() == ["test.exp"]
    with pytest.raises(ValueError):
        r.register(make_methodology())
    with pytest.raises(reg.UnknownMethodologyError, match="test.exp"):
        r.get("nope")


@pytest.fixture(autouse=True)
def _fresh_namespaces():
    plugin_namespaces.reset_namespace_table()
    yield
    plugin_namespaces.reset_namespace_table()


def test_discover_loads_and_skips_bad_entry_points(monkeypatch, caplog):
    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("fabricgym-demo", "good")])
    plugin_namespaces.reset_namespace_table()
    good = make_methodology(id="good.exp")
    eps = [
        SimpleNamespace(
            name="good", load=lambda: good, dist=SimpleNamespace(name="fabricgym-demo")
        ),
        SimpleNamespace(name="wrong", load=lambda: "not a methodology", dist=None),
        SimpleNamespace(
            name="broken", load=lambda: (_ for _ in ()).throw(ImportError("x")), dist=None
        ),
    ]
    monkeypatch.setattr(
        "fabricgym._reporting.discovery.entry_points",
        lambda group: eps if group == reg.METHODOLOGIES_GROUP else [],
    )
    r = reg.MethodologyRegistry()
    with caplog.at_level(logging.WARNING):
        reg.discover(r)
        reg.discover(r)  # idempotent
    assert r.names() == ["good.exp"]
    assert r.origins == {"good.exp": "fabricgym-demo"}  # the distribution that published it
    assert "wrong" in caplog.text and "broken" in caplog.text


def test_methodology_source_is_the_file_of_the_entry_points_module():
    import fabricgym._methodologies.link_failure.definition as definition

    r = reg.MethodologyRegistry()
    reg.discover(r)
    assert reg.methodology_source("fabricgym.link_failure", r) == Path(definition.__file__)


def test_methodology_source_is_none_for_a_hand_registered_methodology():
    r = reg.MethodologyRegistry()
    r.register(make_methodology())
    assert reg.methodology_source("test.exp", r) is None


def test_methodology_source_refuses_an_unknown_id():
    with pytest.raises(reg.UnknownMethodologyError):
        reg.methodology_source("nope", reg.MethodologyRegistry())
