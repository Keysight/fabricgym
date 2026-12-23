"""
Telemetry domain model - Configuration for metrics collection.

Defines a run's telemetry settings: Prometheus and its scrape interval.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TelemetryConfig(BaseModel):
    """
    Telemetry configuration with sensible defaults.

    Example:
        ```python
        from fabricgym.telemetry import TelemetryConfig

        minimal = TelemetryConfig(enabled=True)
        remote = TelemetryConfig(
            enabled=True,
            prometheus_url="http://remote-host:9090",
            scrape_interval_sec=5,
        )
        ```

    Since: v1.0.0
    """

    enabled: bool = Field(True, description="Enable telemetry collection")

    fresh_start: bool = Field(
        False, description="Force restart of telemetry stack (clears metrics history)"
    )

    # Prometheus
    prometheus_url: str = Field(
        "http://localhost:9090", pattern=r"^https?://", description="Prometheus server URL"
    )

    scrape_interval_sec: int = Field(
        1, ge=1, le=60, description="Prometheus scrape interval in seconds"
    )

    @field_validator("prometheus_url")
    @classmethod
    def url_must_be_valid(cls, v: str) -> str:
        """Validate URL format."""
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v.rstrip("/")  # Remove trailing slash

    def validate_config(self) -> list[str]:
        """
        Additional validation logic.

        Returns:
            List of error messages (empty if valid)
        """
        errors = []

        if self.enabled and not self.prometheus_url:
            errors.append("Prometheus URL required when telemetry enabled")

        return errors

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "enabled": True,
                "prometheus_url": "http://localhost:9090",
                "scrape_interval_sec": 1,
            }
        }
    )
