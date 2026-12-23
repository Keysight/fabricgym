"""Tests for the shared validator result value types.

These moved here with ``ValidationResult`` and ``CheckDetail`` themselves,
which outlived the per-methodology compliance validator whose module they
happened to live in. ``FabricValidator`` still reports through them, and
its own stubs all return ``valid=True`` -- so without these, ``merge``'s
``valid and other.valid`` conjunction and its error concatenation would
have no test exercising a failing operand at all.
"""

from fabricgym._validation.results import ValidationResult


class TestValidationResult:
    """Tests for ValidationResult dataclass."""

    def test_valid_result(self):
        result = ValidationResult(valid=True)
        assert result.valid
        assert result.errors == []
        assert result.warnings == []

    def test_invalid_result(self):
        result = ValidationResult(valid=False, errors=["missing field"])
        assert not result.valid
        assert len(result.errors) == 1

    def test_merge_both_valid(self):
        r1 = ValidationResult(valid=True, warnings=["w1"])
        r2 = ValidationResult(valid=True, warnings=["w2"])
        merged = r1.merge(r2)
        assert merged.valid
        assert merged.warnings == ["w1", "w2"]

    def test_merge_one_invalid(self):
        r1 = ValidationResult(valid=True)
        r2 = ValidationResult(valid=False, errors=["bad"])
        merged = r1.merge(r2)
        assert not merged.valid
        assert merged.errors == ["bad"]
