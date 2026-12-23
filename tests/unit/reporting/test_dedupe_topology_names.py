"""dedupe_topology_names: idempotence, and the callers that predate it.

The function derives both its collision count and the override it writes
from ``topology_base_name()`` -- the raw manifest name, never overridden --
so repeated calls produce byte-identical overrides. Reading
``topology_name()`` instead appended a second suffix on every subsequent
call and grew the display name without bound; callers that happened to call
it exactly once per report never noticed, which is why the defect stayed
latent.
"""

import json
from pathlib import Path

import pytest

from fabricgym._reporting._common import build_loaders, dedupe_topology_names
from fabricgym._reporting.data.loaders import RunDataLoader

pytestmark = pytest.mark.unit


def _loader(tmp_path: Path, name: str, topology: str) -> RunDataLoader:
    run_dir = tmp_path / name
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps({"topology": {"name": topology}}))
    return RunDataLoader(run_dir)


def test_same_named_topologies_are_disambiguated_by_run_dir(tmp_path):
    loaders = [
        _loader(tmp_path, "run-a", "clos-8h"),
        _loader(tmp_path, "run-b", "clos-8h"),
    ]
    dedupe_topology_names(loaders)
    assert [loader.topology_name() for loader in loaders] == [
        "clos-8h (run-a)",
        "clos-8h (run-b)",
    ]


def test_unique_names_are_left_alone(tmp_path):
    loaders = [
        _loader(tmp_path, "run-a", "clos-8h"),
        _loader(tmp_path, "run-b", "flat-4h"),
    ]
    dedupe_topology_names(loaders)
    assert [loader.topology_name() for loader in loaders] == ["clos-8h", "flat-4h"]


def test_repeated_calls_are_byte_identical(tmp_path):
    """The idempotence guarantee, pinned where it lives rather than only
    through `check()`.

    This case passed even before the fix, and that is exactly why the
    defect stayed latent: once the first pass makes the names unique, the
    counting pass finds no collision and returns early. The growth is only
    observable when disambiguation cannot succeed -- see
    `test_repeated_calls_are_stable_even_when_directories_collide`, which
    is the test that actually fails if this reverts to `topology_name()`.
    """
    loaders = [
        _loader(tmp_path, "run-a", "clos-8h"),
        _loader(tmp_path, "run-b", "clos-8h"),
    ]
    dedupe_topology_names(loaders)
    once = [loader.topology_name() for loader in loaders]
    for _ in range(3):
        dedupe_topology_names(loaders)
    assert [loader.topology_name() for loader in loaders] == once


def test_repeated_calls_are_stable_even_when_directories_collide(tmp_path):
    """Two runs in identically-named directories cannot be disambiguated --
    the override is the same for both -- but it must still not grow. The
    caller (`resolve.check`) refuses the set for sharing a label; that
    refusal has to read the same on every call."""
    loaders = [
        _loader(tmp_path, "a/run", "clos-8h"),
        _loader(tmp_path, "b/run", "clos-8h"),
    ]
    dedupe_topology_names(loaders)
    dedupe_topology_names(loaders)
    assert [loader.topology_name() for loader in loaders] == [
        "clos-8h (run)",
        "clos-8h (run)",
    ]


def test_a_single_call_over_fresh_loaders_is_unchanged(tmp_path):
    """What the not-yet-ported callers do: `build_loaders(...)` immediately
    followed by one `dedupe_topology_names(...)`. No override is set yet, so
    `topology_name()` and `topology_base_name()` agree and switching to the
    base name cannot change their behaviour."""
    manifests = [
        {"topology": {"name": "clos-8h"}},
        {"topology": {"name": "clos-8h"}},
        {"topology": {"name": "flat-4h"}},
    ]
    paths = [
        _loader(tmp_path, name, "unused").run_path / "manifest.json"
        for name in ("run-1", "run-2", "run-3")
    ]
    loaders = build_loaders(manifests, paths)
    assert [loader.topology_name() for loader in loaders] == [
        loader.topology_base_name() for loader in loaders
    ]
    dedupe_topology_names(loaders)
    assert [loader.topology_name() for loader in loaders] == [
        "clos-8h (run-1)",
        "clos-8h (run-2)",
        "flat-4h (run-3)",
    ]
