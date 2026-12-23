"""Typed view of the gnmic collector configuration.

These models mirror the dict shape ``GnmicAdapter`` builds internally
(``_build_config_dict`` in ``gnmic.py``) — see ``build_gnmic_config`` for the
public entry point. They intentionally allow extra keys: the raw config
carries per-target credential/TLS fields (some dashed, e.g. ``skip-verify``)
and per-subscription gnmic knobs that aren't typed here yet.

``model_dump`` defaults to ``exclude_unset=True`` so validating a dict that
omits ``subscriptions``/``outputs`` (e.g. polling-mode configs only have
``targets``) round-trips without injecting empty defaults back in — the
equality check against ``generate_config``'s written YAML depends on this.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _ExactRoundTripModel(BaseModel):
    """Shared base: allow unknown keys, don't inject unset defaults on dump."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("exclude_unset", True)
        return super().model_dump(**kwargs)


class GnmicTarget(_ExactRoundTripModel):
    """One gnmic target; the only typed field is an optional `address`, with per-target TLS/credential fields carried as untyped extra keys.

    A value in [`GnmicCollectorConfig.targets`][fabricgym.telemetry.GnmicCollectorConfig].
    Read the untyped keys (``username``, ``insecure``, ``skip-verify``,
    ``name`` and so on) through ``model_extra`` or ``model_dump()``.

    Since: v1.0.0
    """

    address: str | None = Field(
        default=None,
        description=(
            "The device's gNMI endpoint as host:port. Set only by the physical SONiC "
            "builder, which keys targets by device name; the polling and generic "
            "builders key targets by address and leave this unset."
        ),
    )


class GnmicSubscription(_ExactRoundTripModel):
    """One gnmic subscription block: a `paths` list of gNMI paths (other per-subscription knobs pass through as untyped extra keys).

    A value in [`GnmicCollectorConfig.subscriptions`][fabricgym.telemetry.GnmicCollectorConfig];
    knobs such as ``mode``, ``sample-interval`` and ``target`` stay in
    ``model_extra``.

    Since: v1.0.0
    """

    paths: list[str] = Field(
        default_factory=list,
        description="The gNMI paths subscribed to, as gnmic writes them (an optional origin prefix, then the path).",
    )


class GnmicCollectorConfig(_ExactRoundTripModel):
    """Typed view of the gnmic collector configuration (`targets`, `subscriptions`) produced by `build_gnmic_config`; unknown keys are preserved via `extra="allow"` since per-target/per-subscription gnmic knobs aren't all typed here. Distinct from `fabric.GnmiConfig`, which is a single device's connection settings.

    Returned by [`build_gnmic_config`][], which validates the same dict the
    collector's YAML is written from, so a test can assert on what a
    topology's collector would subscribe to without starting it.
    ``model_dump()`` leaves out unset fields, so a dump equals that dict.

    Since: v1.0.0
    """

    targets: dict[str, GnmicTarget] = Field(
        default_factory=dict,
        description=(
            "The devices collected from, keyed by device name (physical SONiC) or by "
            "host:port address (every other builder)."
        ),
    )
    subscriptions: dict[str, GnmicSubscription] = Field(
        default_factory=dict,
        description=(
            "Subscriptions by name. Absent from polling-mode configs, where gNMI Get "
            "polling replaces Subscribe."
        ),
    )
