"""Workload Registry — central definition of workload types and their capabilities.

Workloads register via Python entry points (group: fabricgym.workloads).
Built-in and third-party workloads use the same mechanism.
"""

from __future__ import annotations

import importlib.metadata
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Final

from pydantic import BaseModel

from fabricgym._domain.telemetry_sources import TELEMETRY_SOURCES, TelemetryDeclarationError
from fabricgym._domain.visualization import ChartSpec, DiffSpec
from fabricgym._utils.plugin_namespaces import ProblemSink, registration_allowed

if TYPE_CHECKING:
    from fabricgym._domain.workloads.runtime import RuntimeContext
    from fabricgym._infrastructure.workloads.protocols import WorkloadRunner

logger = logging.getLogger(__name__)

_UNSET = object()  # Sentinel for "no override"
ENTRY_POINT_GROUP = "fabricgym.workloads"


class WorkloadCategory(str, Enum):
    """Abstract workload categories that runners can provide.

    Since: v1.0.0
    """

    COLLECTIVE = "collective"
    """Collective communication among many ranks (all-reduce, all-to-all,
    ...); subtypes name the collectives."""
    BANDWIDTH = "bandwidth"
    """Point-to-point throughput between endpoint pairs."""
    INCAST = "incast"
    """Many senders converging on one receiver."""
    BISECTION = "bisection"
    """One half of the endpoints sending to the other half at once."""


@dataclass(frozen=True)
class WorkloadCapability:
    """What a runner can produce.

    Listed on [`WorkloadDefinition.provides`][fabricgym.workloads.WorkloadDefinition]
    so the registry can answer "which runners can do category X, subtype
    Y" (``WorkloadRegistry.runners_for``) without knowing runners by name.
    It describes, it does not configure: the runner still reads its own
    params to pick what to run.

    Since: v1.0.0
    """

    category: WorkloadCategory
    """The kind of traffic pattern the runner produces."""
    subtypes: frozenset[str] | None = None
    """Specific variants supported within ``category``, in the runner's
    own names (e.g. ``{"ring_allreduce", "all_to_all"}``). None means every
    subtype matches; an empty set means none does."""

    def matches(self, category: WorkloadCategory, subtype: str | None = None) -> bool:
        """Check if this capability matches the query."""
        if self.category != category:
            return False
        if subtype is None:
            return True
        if self.subtypes is None:
            return True  # None means "all subtypes"
        return subtype in self.subtypes


@dataclass
class WorkloadParam:
    """A CLI parameter for a workload.

    Each one becomes an option on the workload's ``fabricgym run``
    subcommand. Whatever the user passes reaches the runner through
    ``Workload.extra[<vendor.name>][<name>]``, the same key a programmatic
    caller sets, so the runner reads one place for both.

    Since: v1.0.0
    """

    name: str
    """Parameter name in snake_case, e.g. ``"iteration_delay"``. The CLI
    flag is the name with dashes (``--iteration-delay``), and the value is
    stored under this name in ``Workload.extra``."""
    type: type
    """Value type: ``str``, ``int``, ``float``, ``bool`` or ``dict``. A
    ``bool`` becomes a ``--name/--no-name`` toggle; a ``dict`` takes the
    path of a YAML file that must hold a mapping, loaded before the runner
    sees it. Any other type is read as a string."""
    default: Any
    """Value used when the flag is not passed, or ``...`` (Ellipsis) to
    make the flag required. A default of None lets the runner tell an
    unpassed flag from one passed at its usual value."""
    help: str
    """Help text shown for the flag in ``fabricgym run <workload> --help``."""
    choices: list[str] | None = None
    """Allowed values; when set the CLI rejects anything else and the value
    arrives as a string whatever ``type`` says (except for ``bool``, which
    stays a toggle and ignores ``choices``). None accepts any value of
    ``type``."""


@dataclass(frozen=True)
class ArtifactSpec:
    """Declarative metadata for an artifact a workload plugin emits.

    Plugins list these on their ``WorkloadDefinition`` so fabricgym can
    serialize the metadata into the manifest at write time and the CLI
    (e.g. ``results show``) can render the artifact generically without
    hardcoding per-plugin keys.

    Since: v1.0.0
    """

    slug: str
    """Local slug the plugin uses as the key in ``metrics.artifacts``.
    fabricgym qualifies this with the workload's ``vendor.name`` when
    emitting into the manifest (e.g. plugin slug ``session_uuid`` ->
    ``acme.trafficgen.session_uuid``)."""
    name: str
    """Human-readable label rendered next to the value."""
    show_in_results_show: bool = False
    """When True, ``results show`` renders this artifact as
    ``<name>: <value>`` if the manifest carries it. False still records it
    in the manifest, for reports and tools to read."""


@dataclass
class ParamOverride:
    """Override shared parameter behavior for a specific workload.

    Every ``fabricgym run`` subcommand gets the same shared options; a
    workload adjusts them through
    [`WorkloadDefinition.shared_overrides`][fabricgym.workloads.WorkloadDefinition],
    keyed by option name. Only ``"topology"`` and ``"message_sizes"`` are
    honoured today: ``topology`` takes ``required``, ``hidden`` and
    ``default``, ``message_sizes`` takes ``hidden`` (an incast workload,
    which has no message sizes, hides it) and ``default`` (a string such as
    ``"64,128"``). Overrides for any other key are ignored.

    Since: v1.0.0
    """

    required: bool | None = None
    """Whether the option is required, overriding the workload's own rule
    (for ``topology``, ``requires_topology``). None keeps that rule."""
    hidden: bool = False
    """Drop the option from the subcommand entirely, so it neither appears
    in help nor can be passed."""
    default: Any = _UNSET
    """Replacement default for the option when it is shown; the sentinel
    keeps the original (no topology, message sizes ``"256"``)."""


TRAFFIC_GENERATOR: Final = "traffic-generator"
"""The endpoint class a [`Drive`][fabricgym.workloads.Drive] names to mean
"any traffic generator": it matches a chassis whose kind is an emulator NOS
core recognises (today ``keysight-aresone``) and an installed NOS plugin
provides. A workload that drives one specific NOS names that NOS instead.

Since: v1.0.0
"""


@dataclass(frozen=True)
class Drive:
    """One kind of endpoint a workload can drive traffic from.

    Listed on [`WorkloadDefinition.drives`][fabricgym.workloads.WorkloadDefinition]
    so lab tooling can tell which workloads a given fabric can run. A
    workload driven from Linux hosts declares ``Drive("linux-host")``; one
    that drives any emulator chassis core recognises declares ``Drive(TRAFFIC_GENERATOR)``
    ([`TRAFFIC_GENERATOR`][fabricgym.workloads.TRAFFIC_GENERATOR]); one
    that only works on some platforms names them in ``platforms``.

    Since: v1.0.0
    """

    endpoint: str
    """A NOS name (such as ``"sonic"``), ``"linux-host"``, or
    [`TRAFFIC_GENERATOR`][fabricgym.workloads.TRAFFIC_GENERATOR]."""
    platforms: frozenset[str] | None = None
    """Platform names the workload can drive this endpoint on. None means
    any platform."""


@dataclass(frozen=True)
class TrafficVerdict:
    """Whether a run put traffic on the fabric, and why that was decided.

    Returned by a workload's ``traffic_check`` and by
    [`traffic_flowed`][fabricgym.workloads.traffic_flowed].

    Since: v1.0.0
    """

    flowed: bool
    """True when the run's metrics show traffic."""
    reason: str
    """One line naming the value the verdict rests on."""


@dataclass(frozen=True)
class SiteSettings:
    """The site-config block a workload reads, and the model that validates it.

    Declared on [`WorkloadDefinition.site_settings`][fabricgym.workloads.WorkloadDefinition]
    so lab tooling can check that block of the site configuration against
    ``model`` without knowing the workload by name.

    Since: v1.0.0
    """

    block: str
    """Name of the block in the site configuration."""
    model: type[BaseModel]
    """Pydantic model the block must satisfy."""


@dataclass
class WorkloadDefinition:
    """Declarative definition of a workload.

    Each workload module exports one of these as ``workload_definition``.
    The registry discovers them via entry points and uses them to
    build CLI subcommands and instantiate runners.

    Example:
        A plugin module defining a runner and its definition:

        ```python
        from fabricgym.workloads import (
            RuntimeContext,
            WorkloadCapability,
            WorkloadCategory,
            WorkloadDefinition,
            WorkloadMetrics,
            WorkloadParam,
            endpoints,
        )

        class TrafficGenRunner:
            def __init__(self, ctx: RuntimeContext) -> None:
                self._ctx = ctx

            def run(self, workload, topology) -> WorkloadMetrics:
                params = workload.extra.get("acme.trafficgen", {})
                hosts = endpoints(topology)
                ...  # drive traffic between hosts for params["duration"] seconds
                return WorkloadMetrics(jct_seconds=12.5, throughput_gbps=94.0)

        workload_definition = WorkloadDefinition(
            vendor="acme",
            name="trafficgen",
            description="Pairwise bandwidth from the Acme traffic generator",
            provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
            params=[
                WorkloadParam(name="duration", type=int, default=30, help="Seconds per trial."),
            ],
            runner_factory=TrafficGenRunner,
        )
        ```

        registered in the plugin's ``pyproject.toml``:

        ```toml
        [project.entry-points."fabricgym.workloads"]
        trafficgen = "acme_trafficgen:workload_definition"
        ```

    Since: v1.0.0
    """

    vendor: str
    """Namespace of the plugin's author, e.g. ``"acme"``. Joined with
    ``name`` into ``qualified_name``, which keys the registry, the
    manifest's ``plugins`` block and the plugin's private run directory."""
    name: str
    """Short workload name, e.g. ``"trafficgen"``. It is the ``fabricgym
    run`` subcommand when no other vendor uses it (the qualified name
    otherwise), and ``Workload.kind`` may give either form."""
    description: str
    """One line shown as the subcommand's help and in workload listings."""
    provides: list[WorkloadCapability]
    """The traffic patterns this runner can produce, for capability
    queries (``WorkloadRegistry.runners_for``). May be empty."""
    params: list[WorkloadParam]
    """Workload-specific CLI options, in the order they appear in help.
    Their values reach the runner in ``Workload.extra[qualified_name]``."""
    runner_factory: Callable[[RuntimeContext], WorkloadRunner]
    """Builds the runner for one run. Called once per run with a
    [`RuntimeContext`][fabricgym.workloads.RuntimeContext]; take what the
    runner needs from it (credentials, artifact directories, the progress
    hook) and ignore the rest."""
    requires_topology: bool = True
    """Whether ``fabricgym run`` requires ``--topology``. False makes the
    flag optional; a ``shared_overrides["topology"]`` entry with
    ``required`` set wins over this."""
    min_endpoints: int = 2
    """Fewest host endpoints the workload can run on. Experiment validation
    rejects a topology with fewer hosts; 0 accepts a topology with none."""
    is_lossless: bool = False
    """Whether the workload depends on lossless transport (RDMA / RoCEv2
    with PFC), reported by ``Workload.is_lossless()``. Declarative: nothing
    in core changes behaviour on it today."""
    requires_l3_addressing: bool = True
    """True when the runner addresses endpoints by IP and therefore needs
    a populated L3 plan in the bound topology (every IP-based workload --
    iperf3, traffic, connectivity). Set False for workloads where the
    endpoints discover/assign addressing out-of-band (e.g. a traffic
    generator that drives a hardware chassis and programs its addressing
    at runtime).
    The orchestrator refuses to launch a True-requiring workload against
    a ``source: none`` platform."""
    shared_overrides: dict[str, ParamOverride] = field(default_factory=dict)
    """Per-workload adjustments to the shared ``fabricgym run`` options, by
    option name; see [`ParamOverride`][fabricgym.workloads.ParamOverride]
    for which keys are honoured."""
    artifacts: list[ArtifactSpec] = field(default_factory=list)
    """Plugin-declared artifacts the runner promises to emit on
    ``metrics.artifacts``. The orchestrator uses this list to qualify
    slugs and serialize per-artifact metadata into the manifest's
    ``plugin_artifacts`` block; entries the plugin emits without a
    matching ``ArtifactSpec`` are dropped with a warning so the
    contract stays explicit."""

    chart_specs: list[ChartSpec] = field(default_factory=list)
    """Optional ChartSpec list. Plugins declare these to surface their per-trial
    CSV artifacts as charts in the HTML report's Section C."""

    diff_specs: list[DiffSpec] = field(default_factory=list)
    """Optional DiffSpec list. Plugins declare these to be diff-able via
    ``fabricgym artifacts diff``."""

    event_fidelity: dict[str, float] = field(default_factory=dict)
    """Per progress level label (``"iteration"``, ``"size"``...), a bound in
    seconds on how late this workload reports that boundary through
    ``ctx.progress``. Impairment triggers may anchor only on labels listed
    here. A polling plugin declares its poll interval or worse. Empty means
    lifecycle anchors only."""

    drives: tuple[Drive, ...] = ()
    """The endpoints this workload can drive traffic from, as
    [`Drive`][fabricgym.workloads.Drive]s. Empty means it declares none."""

    smoke: Mapping[str, Any] | None = None
    """The smallest run that still puts traffic on the fabric, as option
    name to value. Every key is one of this workload's ``params`` or one of
    the shared ``fabricgym run`` options (message sizes, repetitions...),
    named as ``run`` names them. None means no smoke run is declared."""

    traffic_check: Callable[[Mapping[str, Any]], TrafficVerdict] | None = None
    """Decides from a run's manifest ``metrics`` block whether traffic
    flowed. None means the default,
    [`traffic_flowed`][fabricgym.workloads.traffic_flowed]."""

    site_settings: SiteSettings | None = None
    """The site-config block this workload reads, if it has one."""

    telemetry: list[str] = field(default_factory=list)
    """Workload-scope telemetry sources this workload pushes (``otlp``); an
    expectation of every run of it. Empty declares none."""

    preflight: Callable[[], None] | None = None
    """Checks the workload can run at all, before anything deploys: that its
    vendor packages are installed, for example. ``fabricgym run`` calls it
    once, after the workload is resolved and before the topology deploys; it
    raises [`WorkloadError`][fabricgym.workloads.WorkloadError] to refuse the
    run, and the message is shown as the reason. It gets no topology and no
    run, so a check that needs either belongs in the runner. None declares
    no check."""

    @property
    def qualified_name(self) -> str:
        return f"{self.vendor}.{self.name}"


def _check_telemetry(definition: WorkloadDefinition) -> None:
    for source in definition.telemetry:
        source_def = TELEMETRY_SOURCES.get(source)
        where = f"Workload '{definition.qualified_name}'"
        if source_def is None:
            raise TelemetryDeclarationError(
                f"{where} declares unknown telemetry source '{source}'; "
                f"known sources: {', '.join(sorted(TELEMETRY_SOURCES))}"
            )
        if source_def.scope != "workload":
            raise TelemetryDeclarationError(
                f"{where} declares telemetry source '{source}', which covers a node, not a workload"
            )


class WorkloadRegistry:
    """Central registry for all workload types.

    Instance-based — create fresh instances for testing, use ``default_registry``
    singleton for production.
    """

    def __init__(self) -> None:
        self._workloads: dict[str, WorkloadDefinition] = {}
        self.load_failures: dict[str, str] = {}
        self._origins: dict[str, str | None] = {}

    def register(self, definition: WorkloadDefinition) -> None:
        """Register a workload definition.

        Raises:
            ValueError: If the same qualified name (vendor.name) already exists.
            TelemetryDeclarationError: (a ValueError) If ``telemetry`` names an
                unknown source or one that covers nodes, not a workload.
        """
        qname = definition.qualified_name
        _check_telemetry(definition)
        if qname in self._workloads:
            raise ValueError(f"Workload '{qname}' is already registered")
        self._workloads[qname] = definition

    def get(self, name: str) -> WorkloadDefinition:
        """Get a workload by short name (if unique) or qualified name.

        Raises:
            KeyError: If the workload is not found.
            ValueError: If the short name is ambiguous (multiple vendors).
        """
        if name in self._workloads:
            return self._workloads[name]

        matches = [d for d in self._workloads.values() if d.name == name]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            qualified = [d.qualified_name for d in matches]
            raise ValueError(
                f"Ambiguous workload '{name}'. Multiple vendors provide it: "
                f"{', '.join(qualified)}. Use the qualified name."
            )
        raise KeyError(f"Workload '{name}' not found")

    def all(self) -> list[WorkloadDefinition]:
        """Return all registered workload definitions."""
        return list(self._workloads.values())

    def runners_for(
        self,
        category: WorkloadCategory,
        subtype: str | None = None,
    ) -> list[WorkloadDefinition]:
        """Find runners that provide a given capability."""
        results = []
        for defn in self._workloads.values():
            for cap in defn.provides:
                if cap.matches(category, subtype):
                    results.append(defn)
                    break
        return results

    def name_collisions(self) -> dict[str, list[WorkloadDefinition]]:
        """Return short names that map to multiple vendors."""
        by_name: dict[str, list[WorkloadDefinition]] = {}
        for defn in self._workloads.values():
            by_name.setdefault(defn.name, []).append(defn)
        return {name: defns for name, defns in by_name.items() if len(defns) > 1}

    def cli_names(self) -> dict[str, WorkloadDefinition]:
        """Return the mapping of CLI command names to definitions.

        Uses short names when unique, qualified names when ambiguous.
        """
        collisions = self.name_collisions()
        result = {}
        for defn in self._workloads.values():
            if defn.name in collisions:
                result[defn.qualified_name] = defn
            else:
                result[defn.name] = defn
        return result

    def distribution_of(self, qualified_name: str) -> str | None:
        """Name of the distribution that provided a discovered workload.

        None for workloads registered by hand, entry points with no
        distribution metadata, and unknown names.
        """
        return self._origins.get(qualified_name)

    def discover_plugins(self, problems: ProblemSink | None = None) -> None:
        """Load workloads from entry points (built-in and third-party).

        ``problems``, when given, is told ``(entry_point, reason)`` for each skip.
        """
        eps = importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)
        for ep in eps:
            try:
                defn = ep.load()
                if not isinstance(defn, WorkloadDefinition):
                    if problems is not None:
                        problems(
                            ep, f"published {type(defn).__name__}, expected WorkloadDefinition"
                        )
                    logger.warning(
                        "Workload plugin '%s' did not return a WorkloadDefinition, skipping",
                        ep.name,
                    )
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
                if self._workloads.get(defn.qualified_name) is defn:
                    # Same entry point re-loaded in this process (e.g. a second
                    # discover_plugins() call) returns the same module-level
                    # `definition` object. Re-registering it is not a real
                    # collision -- skip silently rather than logging a
                    # spurious warning and polluting load_failures.
                    logger.debug(
                        "Workload plugin '%s' already registered, skipping re-discovery",
                        ep.name,
                    )
                    # The definition may have been registered by hand before
                    # discovery; it is still this entry point's object, so it
                    # still came from this distribution.
                    dist = getattr(ep, "dist", None)
                    self._origins.setdefault(defn.qualified_name, dist.name if dist else None)
                    continue
                self.register(defn)
                dist = getattr(ep, "dist", None)
                self._origins[defn.qualified_name] = dist.name if dist else None
            except ValueError as e:
                logger.warning("Workload plugin '%s': %s", ep.name, e)
                self.load_failures[ep.name] = str(e)
                if problems is not None:
                    problems(ep, str(e))
            except Exception as e:
                logger.warning(
                    "Failed to load workload plugin '%s'",
                    ep.name,
                    exc_info=True,
                )
                self.load_failures[ep.name] = str(e)
                if problems is not None:
                    problems(ep, f"failed to load: {e}")

    def clear(self) -> None:
        """Clear all registered workloads. For testing only."""
        self._workloads.clear()
        self.load_failures.clear()
        self._origins.clear()


# Module-level singleton for production use
default_registry = WorkloadRegistry()
