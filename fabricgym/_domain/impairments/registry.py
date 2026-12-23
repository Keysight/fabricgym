"""The impairment adapter contract and its entry-point registry."""

from __future__ import annotations

import importlib.metadata
import logging
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional, Protocol

from fabricgym._utils.plugin_namespaces import ProblemSink, registration_allowed

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.spec import ImpairmentSpec

logger = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "fabricgym.impairments"


@dataclass(frozen=True)
class TargetResult:
    """One target's part of an action that spans several (a host, a link).

    An adapter that acts on several targets at once (the GPU kinds cap every
    listed host in parallel) records one of these per target in
    [`ActionRecord.per_target`][fabricgym.impairments.ActionRecord], so a
    firing's record shows which target was slow or failed. A single-target
    adapter does not use it.

    Since: v1.0.0
    """

    started_ns: int
    """Wall clock (``time.time_ns()``) when the action on this target began."""
    completed_ns: int
    """Wall clock (``time.time_ns()``) when this target acknowledged or failed."""
    ok: bool
    """False when the action on this target raised; the adapter then raises
    [`ActionFailed`][fabricgym.impairments.ActionFailed] for the whole action
    once every target has finished."""
    detail: str = ""
    """What the target reported on success, or the error text when ``ok`` is
    False."""


@dataclass(frozen=True)
class ActionRecord:
    """Wall-clock bounds (``time.time_ns``) of one adapter action.

    Every [`Impairment`][fabricgym.impairments.Impairment] action
    (``inject``, ``restore``, ``verify``) returns one. The manager stores it
    in the firing's record in ``impairments.json``, measures timing
    deviation from the inject's ``completed_ns``, and correlates the bounds
    with telemetry, which is why they are wall clock rather than monotonic.

    Since: v1.0.0
    """

    started_ns: int
    """Wall clock (``time.time_ns()``) just before the adapter acted."""
    completed_ns: int
    """Wall clock (``time.time_ns()``) once the change took effect: after the
    last target acknowledged, when the action spans several."""
    detail: str = ""
    """Free-text outcome for the record, such as ``"down"`` or
    ``"operstate up"``; empty when the adapter has nothing to add."""
    per_target: dict[str, TargetResult] = field(default_factory=dict)
    """One entry per target, keyed by target name (a host, a link), when the
    action spans several; empty for a single-target action."""

    def to_dict(self) -> dict[str, Any]:
        """The record as plain JSON-ready data, ``per_target`` included."""
        return asdict(self)


class ActionFailed(RuntimeError):
    """An adapter action failed on some of its targets; ``record`` says which.

    Raise it from ``inject()``, ``restore()`` or ``verify()`` when the action
    spans several targets and any of them failed, once every target has
    finished. The manager handles it like any other exception (a failed
    inject is restored, a failed restore keeps its ledger entry), and also
    stores ``record`` in the firing's record in ``impairments.json``, so the
    result of every target, the successful ones included, is kept. Any other
    exception records only its message.

    Since: v1.0.0
    """

    def __init__(self, message: str, record: ActionRecord) -> None:
        super().__init__(message)
        self.record = record
        """The action's bounds and one ``per_target`` entry per target,
        failures included."""


@dataclass(frozen=True)
class ImpairmentContext:
    """What an adapter factory (and preflight) gets besides the declaration.

    The impairment session builds one per run and hands the same instance to
    every declaration's ``preflight`` and ``adapter_factory``. It is the
    adapter's only window on the run: there is no clock, event stream or
    ledger in it, because adapters never decide when to act.

    Since: v1.0.0
    """

    topology: "DeployedTopology"
    """The deployed fabric the run uses; adapters resolve the declaration's
    ``target`` against its nodes and links."""
    credential_store: "Optional[CredentialStore]" = None
    """Credentials for reaching the targets (SSH to hosts, for example);
    None when the run has no store."""
    run_id: str = ""
    """The run's id. Adapters use it to name host-side artifacts that must
    outlive the process, such as a dead-man restore unit; empty outside a
    run."""
    warn: Callable[[str], None] = field(default=lambda _message: None)
    """A finding that must not fail the run; it lands in the run's warnings."""
    facts: dict[str, Any] = field(default_factory=dict)
    """One dict per session, shared by preflight and the adapters it builds
    (e.g. hostnames preflight read, for the audit)."""


class Impairment(Protocol):
    """One applied-or-not change to one target. No lifecycle logic of its own.

    Optionally ``audit(record: dict, otel) -> dict``: called once per fired
    record at ``close()``, after one ``otel.sync()``; checks the firing against
    the run's own telemetry and warns through ``ImpairmentContext.warn``.
    Never raises into the run.

    Since: v1.0.0
    """

    def prepare(self) -> None:
        """Read and remember the targets' prior state, read-only, so that
        `restore_spec()` is self-sufficient before `inject()` runs. Optional;
        adapters with no prior state omit it."""
        ...

    def inject(self) -> ActionRecord:
        """Apply the change to every target.

        Raises:
            Exception: Any failure; the manager then restores every target,
                which is safe because restore is idempotent.
        """
        ...

    def restore(self) -> ActionRecord:
        """Return the targets to the prior state read before inject.

        Idempotent: recovery may call it on a target already restored.
        """
        ...

    def verify(self) -> ActionRecord:
        """Wait until the targets show their prior state again.

        Called after ``restore()``; the manager clears the ledger entry only
        when both succeed.

        Raises:
            Exception: The baseline was not reached in time.
        """
        ...

    def restore_spec(self) -> dict[str, Any]:
        """Everything needed to restore without this object, as JSON-ready data.

        The manager writes it to the fabric's ledger before ``inject()``, and
        recovery in a later process passes it to the definition's
        ``from_restore_spec``: target identity plus the prior state.
        """
        ...


@dataclass
class ImpairmentDefinition:
    """Declarative definition of an impairment kind, exported by an adapter plugin.

    A plugin exposes one per kind under the ``fabricgym.impairments`` entry
    point group, the same pattern as workload and template definitions. Core
    owns the lifecycle (when to fire, the ledger, recovery); the definition
    supplies only checks and constructors for an
    [`Impairment`][fabricgym.impairments.Impairment] that applies and undoes
    one change.

    Example:
        A plugin's definition, registered in its ``pyproject.toml`` under
        ``[project.entry-points."fabricgym.impairments"]``:

        ```python {.illustrative}
        from fabricgym.impairments import ImpairmentDefinition

        port_down = ImpairmentDefinition(
            vendor="acme",
            name="port-down",
            description="Shut a switch port, then bring it back up.",
            actuation_fidelity_s=0.5,
            verify_timeout_s=10.0,
            validate=validate_port,  # (spec, topology) -> list of errors
            adapter_factory=PortDown.from_spec,  # (spec, ctx) -> Impairment
            from_restore_spec=PortDown.from_restore_spec,  # (dict, creds) -> Impairment
        )
        ```

    Since: v1.0.0
    """

    vendor: str
    """The publishing plugin's namespace; with ``name`` it forms
    ``qualified_name``."""
    name: str
    """The ``kind:`` users write in a declaration, such as ``clab-link``. A
    declaration may also use the qualified ``vendor.name`` form when two
    vendors register the same name."""
    description: str
    """One sentence on what the kind changes and how it undoes it."""
    actuation_fidelity_s: float
    """Bound in seconds from an ``inject()`` or ``restore()`` call to the
    effect being in place. Validation rejects a trigger whose tolerance is
    smaller than this plus its anchor's fidelity, and a periodic trigger
    whose ``period - hold`` gap is shorter than this."""
    verify_timeout_s: float
    """How long ``verify()`` may take to see the baseline, in seconds.
    Declarative: core does not read it, so the adapter must enforce its own
    timeout; derive both from one constant so they cannot drift apart."""
    validate: Callable[["ImpairmentSpec", "DeployedTopology"], list[str]]
    """Offline check of a declaration's ``target`` and ``params`` against the
    topology; returns error strings, empty when valid. Must not touch the
    fabric."""
    adapter_factory: Callable[["ImpairmentSpec", ImpairmentContext], Impairment]
    """Builds the adapter for one declaration at session start."""
    from_restore_spec: Callable[[dict[str, Any], "Optional[CredentialStore]"], Impairment]
    """Rebuilds an adapter from a ledger entry's ``restore_spec`` alone, so
    ``fabricgym impairments recover`` can restore and verify in a later
    process with no spec or topology."""
    preflight: Optional[Callable[["ImpairmentSpec", ImpairmentContext], list[str]]] = None
    """Read-only checks against the live targets; never changes anything."""

    @property
    def qualified_name(self) -> str:
        """``vendor.name``: the key the registry stores the definition under."""
        return f"{self.vendor}.{self.name}"


class ImpairmentRegistry:
    """Instance-based registry; ``default_registry`` for production."""

    def __init__(self) -> None:
        self._defs: dict[str, ImpairmentDefinition] = {}
        self.load_failures: dict[str, str] = {}

    def register(self, definition: ImpairmentDefinition) -> None:
        q = definition.qualified_name
        if q in self._defs:
            raise ValueError(f"Impairment '{q}' is already registered")
        self._defs[q] = definition

    def get(self, kind: str) -> ImpairmentDefinition:
        if kind in self._defs:
            return self._defs[kind]
        matches = [d for d in self._defs.values() if d.name == kind]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = ", ".join(sorted(d.qualified_name for d in matches))
            raise ValueError(f"impairment kind '{kind}' is ambiguous: {names}")
        raise KeyError(f"no impairment kind '{kind}' is registered")

    def discover_plugins(self, problems: ProblemSink | None = None) -> None:
        """Register every ``fabricgym.impairments`` entry point.

        ``problems``, when given, is told ``(entry_point, reason)`` for each skip.
        """
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            try:
                defn = ep.load()
                if not isinstance(defn, ImpairmentDefinition):
                    if problems is not None:
                        problems(
                            ep, f"published {type(defn).__name__}, expected ImpairmentDefinition"
                        )
                    logger.warning("Impairment plugin '%s' is not an ImpairmentDefinition", ep.name)
                    continue
                ep_dist = getattr(ep, "dist", None)
                if not registration_allowed(
                    ep_dist.name if ep_dist else None,
                    defn.qualified_name,
                    logger,
                    problems=problems,
                    entry_point=ep,
                ):
                    continue
                if self._defs.get(defn.qualified_name) is defn:
                    continue
                self.register(defn)
            except Exception as exc:  # a broken plugin must not break every run
                logger.warning("Failed to load impairment plugin '%s': %s", ep.name, exc)
                self.load_failures[ep.name] = str(exc)
                if problems is not None:
                    problems(ep, f"failed to load: {exc}")


default_registry = ImpairmentRegistry()
