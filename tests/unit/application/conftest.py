"""Shared fixtures for application-layer unit tests."""

import pytest

from tests.fabric_paths_helpers import pin, pinned_paths


@pytest.fixture(autouse=True)
def _library_only_fabric_paths(monkeypatch, tmp_path_factory):
    """Keep ``trials.run()`` off the developer's real fabric paths.

    ``run_trials`` resolves the impairment ledger's lab dir through
    ``load_fabric_paths()``. Without this a configured lab in
    ``config/labs.yaml`` would be read (or, with several, refused),
    and a library-only run would read the checkout's own
    ``fabric/impairments/``. The library is a fresh per-test directory with
    no labs; tests that need labs pin their own paths on top.
    """
    library = tmp_path_factory.mktemp("library") / "fabric"
    library.mkdir()
    pin(monkeypatch, pinned_paths(library))
