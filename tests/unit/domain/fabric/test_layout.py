"""The lab layout module is the single source of lab path patterns."""

import pytest

from fabricgym._domain.fabric.discovered import discovered_path
from fabricgym._domain.fabric.layout import (
    KINDS,
    bound_label,
    classify,
    kind_named,
    parse_bound_label,
)


def test_bound_label_round_trips():
    assert bound_label("clos", "local") == "clos"
    assert bound_label("clos", "lab1") == "clos@lab1"
    assert parse_bound_label("clos@lab1") == ("clos", "lab1")
    assert parse_bound_label("clos") == ("clos", "local")


def test_discovered_and_site_classify_apart():
    kind, parts = classify("sites/s1.discovered.yaml")
    assert kind.kind == "site-discovered" and parts == {"site": "s1"}
    assert classify("sites/s1.yaml")[0].kind == "site"


def test_patterns_never_overlap():
    # Overlap is impossible by construction (parts exclude "." and "@"), so
    # the order of KINDS cannot change what classifies.
    for kind in KINDS:
        for pattern in kind.patterns:
            rel = pattern.format(**dict.fromkeys(pattern.parts, "x1"))
            hits = [(k.kind, p.template) for k in KINDS for p in k.patterns if p.match(rel)]
            assert hits == [(kind.kind, pattern.template)], (rel, hits)


def test_path_round_trips_through_classify():
    bound = kind_named("bound-topology")
    for site, rel in (("local", "bound/clos.yaml"), ("lab1", "bound/clos@lab1.yaml")):
        assert bound.path(fabric="clos", site=site) == rel
        assert classify(rel) == (bound, {"fabric": "clos", "site": site})
    assert bound.path(fabric="clos") == "bound/clos.yaml"
    with pytest.raises(KeyError):
        kind_named("site").path()


def test_parse_bound_label_rejects_unparseable():
    for bad in ("a@b@c", "clos@", "@lab1", "a.b", "-x", ""):
        with pytest.raises(ValueError):
            parse_bound_label(bad)


def test_defaults_are_read_only():
    pat = kind_named("bound-topology").patterns[1]
    with pytest.raises(TypeError):
        pat.defaults["site"] = "other"  # type: ignore[index]


def test_local_bound_gets_default_site():
    kind, parts = classify("bound/clos.yaml")
    assert kind.kind == "bound-topology" and parts == {"fabric": "clos", "site": "local"}


def test_site_bound_splits_on_at():
    kind, parts = classify("bound/clos@lab1.yaml")
    assert kind.kind == "bound-topology" and parts == {"fabric": "clos", "site": "lab1"}


def test_parts_reject_separators():
    assert classify("specs/a.b.yaml") is None
    assert classify("specs/-x.yaml") is None
    assert classify("bound/a@b@c.yaml") is None


def test_discovered_path_uses_layout(tmp_path):
    assert discovered_path("s1", tmp_path) == tmp_path / "sites" / "s1.discovered.yaml"


def test_drafts_and_dotfiles_never_classify():
    assert classify("sites/.s1.yaml.viewer-draft") is None


def test_config_template_has_no_schema():
    kind, parts = classify("configs/leaf.conf.tmpl")
    assert kind.kind == "config-template" and kind.schema is None and parts == {"name": "leaf"}


def test_deployed_mirrors_bound():
    kind, parts = classify("deployed/clos@lab1.yaml")
    assert kind.kind == "deployed-topology" and parts == {"fabric": "clos", "site": "lab1"}
    kind, parts = classify("deployed/clos.yaml")
    assert kind.kind == "deployed-topology" and parts == {"fabric": "clos", "site": "local"}


def test_deployed_path_round_trips_through_classify():
    deployed = kind_named("deployed-topology")
    for site, rel in (("local", "deployed/clos.yaml"), ("lab1", "deployed/clos@lab1.yaml")):
        assert deployed.path(fabric="clos", site=site) == rel
        assert classify(rel) == (deployed, {"fabric": "clos", "site": site})


@pytest.mark.parametrize(
    ("rel", "kind", "parts"),
    [
        ("examples/link-failure-clos.yaml", "fabric-spec", {"fabric": "link-failure-clos"}),
        ("examples/sites/example-lab.yaml", "site", {"site": "example-lab"}),
    ],
)
def test_the_librarys_shipped_examples_are_specs_and_sites(rel, kind, parts):
    # Core resolves a spec name across specs/ and examples/, a site across sites/ and
    # examples/sites/, so a bound file built from an example pairs with it.
    found = classify(rel)
    assert found is not None
    assert (found[0].kind, found[1]) == (kind, parts)


def test_specs_and_sites_are_still_written_where_they_were():
    assert kind_named("fabric-spec").path(fabric="x") == "specs/x.yaml"
    assert kind_named("site").path(site="s") == "sites/s.yaml"
