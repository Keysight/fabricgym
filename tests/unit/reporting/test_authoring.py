"""Authoring helpers: `@requirement`, the manifest view, and placement-ready factories."""

import pytest

from fabricgym._reporting.authoring import (
    ManifestView,
    RunView,
    any_run,
    finding,
    ok,
    refuse,
    requirement,
    requires_tiers,
)
from fabricgym._reporting.requirements import Outcome, Requirement, UnplacedRequirementError, custom
from fabricgym._reporting.sources import SourceSpec

pytestmark = pytest.mark.unit


class _Loader:
    def __init__(self, manifest: dict, single_tier: bool | None = None) -> None:
        self._manifest = manifest
        self._single_tier = single_tier

    def manifest(self) -> dict:
        return self._manifest

    def is_single_tier(self) -> bool | None:
        return self._single_tier

    def tier_count(self):
        # True/False stand for one tier / two; an int is a tier count.
        s = self._single_tier
        if s is None or (isinstance(s, int) and not isinstance(s, bool)):
            return s
        return 1 if s else 2


MANIFEST = ManifestView(
    {
        "metrics": {"type": "sweep", "sweep_dimension": None},
        "tags": None,
        "plugin_artifacts": {"acme.trafficgen": {"qp": "path"}},
        "listy": [1, 2],
    }
)


def test_get_walks_a_dotted_path():
    assert MANIFEST.get("metrics.type") == "sweep"


def test_get_returns_the_default_for_missing_or_none():
    assert MANIFEST.get("metrics.absent", default="d") == "d"
    assert MANIFEST.get("metrics.sweep_dimension", default="d") == "d"
    assert MANIFEST.get("tags.workload") is None


def test_has_distinguishes_present_none_from_missing():
    assert MANIFEST.has("metrics.sweep_dimension") is True
    assert MANIFEST.has("metrics.absent") is False


def test_a_tuple_path_reaches_keys_containing_dots():
    assert MANIFEST.get(("plugin_artifacts", "acme.trafficgen", "qp")) == "path"


def test_manifest_path_through_a_non_mapping_reads_as_absent():
    assert MANIFEST.get("listy.0", default="d") == "d"
    assert MANIFEST.has("metrics.type.deeper") is False


def test_run_view_exposes_the_loader_and_its_manifest():
    loader = _Loader({"a": 1})
    view = RunView(loader)
    assert view.loader is loader
    assert view.manifest.get("a") == 1


def test_the_decorator_produces_an_unplaced_run_requirement():
    @requirement("statement text")
    def check(run):
        return None

    assert isinstance(check, Requirement)
    assert (check.statement, check.kind, check.scope, check.unknown, check.quantifier) == (
        "statement text",
        "run",
        None,
        None,
        "all",
    )


def test_returning_nothing_is_satisfied_with_the_statement_as_reason():
    @requirement("the thing holds")
    def check(run):
        return None

    assert check.check(_Loader({})) == Outcome("satisfied", "the thing holds")


@pytest.mark.parametrize(
    ("helper", "status"), [(ok, "satisfied"), (refuse, "unmet"), (finding, "finding")]
)
def test_each_helper_returns_its_outcome(helper, status):
    @requirement("s")
    def check(run):
        return helper("why")

    assert check.check(_Loader({})) == Outcome(status, "why")


def test_the_check_reads_the_manifest_through_the_view():
    @requirement("s")
    def check(run):
        if run.manifest.get("tags.workload") == "traffic":
            return refuse("traffic")

    assert check.check(_Loader({"tags": {"workload": "traffic"}})).status == "unmet"
    assert check.check(_Loader({})).status == "satisfied"


def test_a_check_returning_a_non_outcome_raises_naming_the_requirement():
    @requirement("returns a bool")
    def check(run):
        return True

    with pytest.raises(TypeError, match="'returns a bool'.*bool"):
        check.check(_Loader({}))


def test_any_run_sets_the_quantifier_on_a_copy():
    base = requires_tiers(2)
    either = any_run(base)
    assert (either.quantifier, base.quantifier) == ("any", "all")


def test_requires_tiers_is_unplaced_and_reads_unknown_as_satisfied():
    tiers = requires_tiers(2, "flat fabrics have no tiers")
    assert (tiers.scope, tiers.unknown) == (None, "satisfied")
    assert tiers.check(_Loader({}, single_tier=None)).status == "satisfied"
    assert tiers.check(_Loader({}, single_tier=True)) == Outcome(
        "unmet", "flat fabrics have no tiers"
    )


def test_a_source_rejects_an_unscoped_requirement():
    unscoped = custom("s", lambda loader: Outcome("satisfied"), unknown="unmet", kind="run")
    with pytest.raises(UnplacedRequirementError, match="source 'x.y'.*'s'"):
        SourceSpec(name="x.y", builder=lambda loader: None, requirements=[unscoped])
