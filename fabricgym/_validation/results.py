"""The value types a validator reports its outcome in.

Held here rather than inside any one validator because they are shared:
``FabricValidator`` reports pre-flight checks in exactly the shape the
retired per-methodology compliance validator used, and these two types
lived in that validator's module only by accident of which one was
written first. A validator is a producer of these values, not their
owner.
"""

from dataclasses import dataclass, field


@dataclass
class CheckDetail:
    """A single compliance check with its outcome."""

    name: str
    passed: bool
    detail: str
    severity: str = "error"  # "error", "warning", or "info" when passed=False


@dataclass
class ValidationResult:
    """Result of a validation check."""

    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: list[CheckDetail] = field(default_factory=list)

    def merge(self, other: "ValidationResult") -> "ValidationResult":
        """Merge another ValidationResult into this one."""
        return ValidationResult(
            valid=self.valid and other.valid,
            errors=self.errors + other.errors,
            warnings=self.warnings + other.warnings,
            checks=self.checks + other.checks,
        )
