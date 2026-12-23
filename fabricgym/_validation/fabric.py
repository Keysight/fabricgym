"""Pre-flight network fabric configuration validation."""

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._validation.results import CheckDetail, ValidationResult


def _not_implemented(check_name: str, reason: str) -> ValidationResult:
    """Build a stub result that signals the check did not actually run.

    The `checks` entry records passed=False with severity=warning so any
    caller inspecting the structured result can distinguish "implemented
    and passed" from "not yet implemented". `valid` stays True so the CLI
    gate doesn't treat missing implementations as a hard failure.
    """
    return ValidationResult(
        valid=True,
        warnings=[reason],
        checks=[
            CheckDetail(
                name=check_name,
                passed=False,
                detail=reason,
                severity="warning",
            )
        ],
    )


class FabricValidator:
    """
    Validate fabric configuration before experiment execution.

    Checks MTU consistency, link speed uniformity, and PFC/ECN
    configuration where detectable from topology config.
    """

    RDMA_MIN_MTU = 9000

    def validate(
        self,
        topology: DeployedTopology,
        check_pfc: bool = False,
    ) -> ValidationResult:
        """
        Run all pre-flight fabric checks.

        Args:
            topology: DeployedTopology to validate.
            check_pfc: Whether to check PFC configuration.

        Returns:
            Combined ValidationResult from all checks.
        """
        result = self.check_mtu_consistency(topology)
        result = result.merge(self.check_link_speeds(topology))
        if check_pfc:
            result = result.merge(self.check_pfc_configuration(topology))
        return result

    def check_mtu_consistency(self, topology: DeployedTopology) -> ValidationResult:
        """Check MTU consistency across fabric nodes."""
        return _not_implemented(
            "MTU consistency (NOT_IMPLEMENTED)",
            "MTU validation requires runtime discovery (not yet available from DeployedTopology)",
        )

    def check_link_speeds(self, topology: DeployedTopology) -> ValidationResult:
        """Check link speed uniformity across the fabric."""
        return _not_implemented(
            "Link speed uniformity (NOT_IMPLEMENTED)",
            "Link speed validation requires runtime discovery (not yet available from DeployedTopology)",
        )

    def check_pfc_configuration(self, topology: DeployedTopology) -> ValidationResult:
        """Check Priority Flow Control configuration for lossless fabrics."""
        return _not_implemented(
            "PFC configuration (NOT_IMPLEMENTED)",
            "PFC validation requires runtime discovery (not yet available from DeployedTopology)",
        )
