"""Tests for ProgressLevel / ProgressEvent — the on-the-wire data type
plugins emit when reporting workload progress. The broker / renderer
treat these as opaque; what matters here is that bad shapes are caught
at construction so a malformed event can't reach the renderer."""

from __future__ import annotations

import pytest

from fabricgym._domain.workloads.progress import ProgressEvent, ProgressLevel


@pytest.mark.unit
class TestProgressLevel:
    def test_constructs_with_required_fields(self) -> None:
        lv = ProgressLevel(label="size", current=3, total=5)
        assert lv.label == "size"
        assert lv.current == 3
        assert lv.total == 5
        assert lv.detail is None

    def test_constructs_with_optional_detail(self) -> None:
        lv = ProgressLevel(label="size", current=3, total=5, detail="8 MB")
        assert lv.detail == "8 MB"

    def test_is_frozen(self) -> None:
        lv = ProgressLevel(label="size", current=3, total=5)
        with pytest.raises(AttributeError):
            lv.current = 4  # type: ignore[misc]


@pytest.mark.unit
class TestProgressEvent:
    def test_constructs_with_single_level(self) -> None:
        ev = ProgressEvent(levels=(ProgressLevel("iter", 1, 10),))
        assert len(ev.levels) == 1

    def test_constructs_with_multiple_levels(self) -> None:
        ev = ProgressEvent(
            levels=(
                ProgressLevel("size", 3, 5, "8 MB"),
                ProgressLevel("iter", 7, 20),
            )
        )
        assert len(ev.levels) == 2
        assert ev.levels[0].label == "size"
        assert ev.levels[1].label == "iter"

    def test_rejects_empty_levels(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            ProgressEvent(levels=())

    def test_rejects_current_greater_than_total(self) -> None:
        with pytest.raises(ValueError, match="out of bounds"):
            ProgressEvent(levels=(ProgressLevel("iter", 11, 10),))

    def test_rejects_negative_current(self) -> None:
        with pytest.raises(ValueError, match="out of bounds"):
            ProgressEvent(levels=(ProgressLevel("iter", -1, 10),))

    def test_rejects_total_less_than_one(self) -> None:
        with pytest.raises(ValueError, match="out of bounds"):
            ProgressEvent(levels=(ProgressLevel("iter", 1, 0),))

    def test_accepts_current_equal_zero(self) -> None:
        # current=0 represents "this work unit started, nothing done
        # yet". Plugins use this for the initial state of a level —
        # e.g., iteration 0/20 means iterations are planned but the
        # first one hasn't completed.
        ev = ProgressEvent(levels=(ProgressLevel("iter", 0, 10),))
        assert ev.levels[0].current == 0

    def test_accepts_current_equal_total(self) -> None:
        ev = ProgressEvent(levels=(ProgressLevel("iter", 10, 10),))
        assert ev.levels[0].current == 10

    def test_of_constructor_from_triples(self) -> None:
        ev = ProgressEvent.of(("size", 3, 5), ("iter", 7, 20))
        assert ev.levels[0] == ProgressLevel("size", 3, 5)
        assert ev.levels[1] == ProgressLevel("iter", 7, 20)

    def test_of_constructor_with_detail(self) -> None:
        ev = ProgressEvent.of(("size", 3, 5, "8 MB"), ("iter", 7, 20))
        assert ev.levels[0].detail == "8 MB"
        assert ev.levels[1].detail is None
