"""The NOS definition and its entry-point registry (``fabricgym.nos``)."""

from __future__ import annotations

import functools
import importlib.metadata
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from packaging.utils import canonicalize_name

from fabricgym._utils.plugin_namespaces import (
    CORE_PACKAGE,
    ProblemSink,
    namespace_table,
    registration_allowed,
)

if TYPE_CHECKING:
    from fabricgym._infrastructure.fabric.nos_adapter import NOSAdapter
    from fabricgym._infrastructure.telemetry.gnmi_profile import GnmiProfile

logger = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "fabricgym.nos"


@dataclass(frozen=True)
class DriverCapabilities:
    """What a NOS driver can do beyond the baseline every driver provides.

    A driver exposes one as its ``capabilities`` attribute. Core reads it to
    decide, at build time, whether a fabric's settings can be honored on a
    kind. A kind with no driver has none of these.

    Since: v1.0.0
    """

    desired_state: bool = False
    """True when the driver reads live state and applies a diff against the
    desired state, rather than only writing configuration."""
    bundles: bool = False
    """True when the driver can bind several links into one logical
    bundle (a link aggregation group)."""
    strict: bool = False
    """True when the driver can converge the device to exactly the desired
    state, removing what the desired state does not name."""
    qos_vocabularies: frozenset[str] = frozenset()
    """The names of the QoS profile vocabularies the driver can apply, such as
    ``roce-lossless``; empty when it applies none."""
    counter_poll_ranges_ms: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    """The counter polling intervals the driver accepts, in milliseconds: each
    group name (``port_ms``, ``queue_watermark_ms``, ``pg_watermark_ms``) maps
    to its inclusive ``(min, max)``. Empty when the driver sets none; a group
    absent from the mapping cannot be set."""


@dataclass(frozen=True)
class ProfileRow:
    """One default-profile rule for a kind: which profile a role and preset get.

    A NOS lists rows in its definition; when a fabric node names no profile,
    core picks the row whose kind, role and preset match the node and fabric.

    Since: v1.0.0
    """

    kind: str
    """The ``nos:`` value the row applies to: a fabric node's ``nos``. It must
    be one of the definition's own NOS names (``nos_names``, or ``kind`` when
    that is empty), its ``kind`` or one of its ``aliases``."""
    role: str
    """The node role the row applies to, such as ``leaf`` or ``spine``."""
    presets: frozenset[str]
    """The presets the row applies to; the row matches when the fabric's
    preset is in this set."""
    profile: str
    """The name of the profile to use when the row matches."""


@dataclass(frozen=True)
class ClabImportRule:
    """One rule mapping a containerlab node kind to a FabricGym NOS kind.

    Importing a containerlab topology tries a NOS's rules in turn, the ones
    that name an image first, and uses the first that matches a node.

    Since: v1.0.0
    """

    clab_kind: str
    """The containerlab ``kind`` the rule matches."""
    nos: str
    """The FabricGym NOS to use for a matching node: one of the definition's
    own NOS names, its ``kind`` or one of its ``aliases``."""
    image_contains: str | None = None
    """When set, the rule matches only a node whose image name contains this
    text. A rule with ``image_contains`` is tried before one without."""


@dataclass
class NosDefinition:
    """Declarative definition of a network operating system, exported by a NOS plugin.

    A plugin exposes one under the ``fabricgym.nos`` entry point group. Core
    resolves a fabric node's ``kind`` through the registered definitions, so
    it holds no list of NOS kinds of its own. A definition with no ``driver``
    names a kind core knows but cannot deploy to.

    Example:
        A plugin's definition, registered in its ``pyproject.toml`` under
        ``[project.entry-points."fabricgym.nos"]``:

        ```python {.illustrative}
        from fabricgym.fabric import NosDefinition

        NOS_DEFINITION = NosDefinition(
            vendor="acme",
            name="acmeos",
            kind="acmeos",
            driver=AcmeDriver,  # () -> NOSAdapter
        )
        ```

    Since: v1.0.0
    """

    vendor: str
    """The publishing plugin's namespace; with ``name`` it forms
    ``qualified_name``."""
    name: str
    """The definition's name within its vendor, such as ``sonic``."""
    kind: str
    """The ``nos:`` value a fabric node uses to select this NOS."""
    nos_names: frozenset[str] = frozenset()
    """The names this NOS reports about itself (for example in a discovered
    inventory) that map to ``kind``; empty means ``{kind}``."""
    aliases: frozenset[str] = frozenset()
    """Further ``kind`` values that select the same NOS."""
    driver: Callable[[], NOSAdapter] | None = None
    """Builds the driver, or None for a kind core knows but cannot deploy to."""
    profile_rows: tuple[ProfileRow, ...] = ()
    """The NOS's default-profile rules."""
    kind_mappings: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(default_factory=dict)
    """Deployer (a platform's ``deployer:``, such as ``containerlab`` or
    ``physical``), then kind, then the raw platform kind-mapping entry the NOS
    contributes to every platform that deployer realizes. Keyed by deployer,
    not platform name: a platform's name is a lab's label for its file."""
    clab_import: tuple[ClabImportRule, ...] = ()
    """Rules for importing a containerlab topology that uses this NOS."""
    telemetry: GnmiProfile | None = None
    """The NOS's gNMI telemetry profile; None when FabricGym does not collect
    from it, and then a site ``gnmi:`` block on one of its nodes fails the
    build."""
    shipped_files: Callable[[], Mapping[str, Path]] | None = None
    """Returns workspace files the NOS ships, as workspace-relative path to
    source file; None when it ships none."""
    kind_capabilities: Mapping[str, DriverCapabilities] = field(default_factory=dict)
    """Per-kind override of the driver's capabilities, for an alias that shares
    the driver but not its capabilities; every key must be one of ``kinds``."""

    def __post_init__(self) -> None:
        unknown = sorted(set(self.kind_capabilities) - self.kinds)
        if unknown:
            raise ValueError(
                f"NOS '{self.qualified_name}' overrides capabilities for kind "
                f"'{unknown[0]}', which it does not serve"
            )
        for deployer, by_kind in sorted(self.kind_mappings.items()):
            foreign = sorted(set(by_kind) - self.kinds)
            if foreign:
                raise ValueError(
                    f"NOS '{self.qualified_name}' contributes a '{deployer}' kind mapping "
                    f"for kind '{foreign[0]}', which it does not serve"
                )
        own = self.kinds | self.nos_tokens
        for row in self.profile_rows:
            if row.kind not in own:
                raise ValueError(
                    f"NOS '{self.qualified_name}' has a default-profile row for "
                    f"'{row.kind}', which is not one of its own kinds or NOS names"
                )
        for rule in self.clab_import:
            if rule.nos not in own:
                raise ValueError(
                    f"NOS '{self.qualified_name}' has a containerlab import rule "
                    f"naming '{rule.nos}', which is not one of its own kinds or NOS names"
                )

    @property
    def qualified_name(self) -> str:
        """``vendor.name``: the key the registry stores the definition under."""
        return f"{self.vendor}.{self.name}"

    @property
    def kinds(self) -> frozenset[str]:
        """Every kind value that selects this NOS: ``kind`` and its aliases."""
        return frozenset({self.kind}) | self.aliases

    @property
    def nos_tokens(self) -> frozenset[str]:
        """Every NOS name that resolves to this definition: ``nos_names`` (or
        ``{kind}`` when empty) and its aliases, each of which names itself."""
        return (self.nos_names or frozenset({self.kind})) | self.aliases

    def claims(self) -> frozenset[tuple[str, str]]:
        """What this definition claims in the registry, as (what, value) pairs.

        Two registered definitions may not share one: a kind or alias, a NOS
        name, a default-profile row's (NOS name, role, presets), or a
        containerlab import rule's (containerlab kind, image text).
        """
        rows = {
            ("default-profile row", repr((r.kind, r.role, sorted(r.presets))))
            for r in self.profile_rows
        }
        rules = {
            ("containerlab import rule", repr((r.clab_kind, r.image_contains)))
            for r in self.clab_import
        }
        return frozenset(
            {("kind", repr(k)) for k in self.kinds}
            | {("NOS name", repr(n)) for n in self.nos_tokens}
            | rows
            | rules
        )


class UnknownNosKind(ValueError):
    """No installed NOS plugin serves a kind.

    The message names the kind and the installed NOS plugins (their qualified
    names), unless the raiser words it for its own context. It is a
    ``ValueError`` so callers that handled the earlier unknown-kind error
    keep working.

    Since: v1.0.0
    """

    def __init__(self, kind: str, installed: list[str], message: str | None = None) -> None:
        self.kind = kind
        """The kind (or NOS name) no installed plugin serves."""
        self.installed = installed
        """Qualified names of the installed NOS definitions."""
        super().__init__(
            message
            or (
                f"kind '{kind}' is not served by any installed NOS plugin "
                f"(installed: {', '.join(installed) or 'none'})"
            )
        )


def package_kind_mappings(package: str) -> dict[str, dict[str, dict[str, Any]]]:
    """Read a NOS package's platform kind mappings from its ``data/kind_mappings.yaml``.

    The file maps deployer (``containerlab``, ``physical``, ...), then kind, to
    the raw kind-mapping entry, the shape `NosDefinition.kind_mappings` takes.
    An empty file reads as no mappings.

    Args:
        package: The importable package that holds the ``data/`` directory,
            usually the calling module's ``__name__``.

    Example:
        ```python {.illustrative}
        from fabricgym.fabric import NosDefinition, package_kind_mappings

        NOS_DEFINITION = NosDefinition(
            vendor="acme", name="acmeos", kind="acmeos",
            kind_mappings=package_kind_mappings(__name__),
        )
        ```

    Since: v1.0.0
    """
    text = files(package).joinpath("data", "kind_mappings.yaml").read_text(encoding="utf-8")
    mappings: dict[str, dict[str, dict[str, Any]]] | None = yaml.safe_load(text)
    return mappings or {}


def package_shipped_files(package: str, layout: Mapping[str, str]) -> dict[str, Path]:
    """The files a NOS package ships into the workspace, for `NosDefinition.shipped_files`.

    Every file directly under ``data/<directory>`` of the package lands in the
    workspace directory ``layout`` maps that directory to, under its own name.

    Args:
        package: The importable package that holds the ``data/`` directory,
            usually the calling module's ``__name__``.
        layout: Package data directory (under ``data/``) to workspace-relative
            directory, such as ``{"profiles": "fabric/profiles"}``.

    Returns:
        Workspace-relative path to source file.

    Since: v1.0.0
    """
    data = Path(str(files(package).joinpath("data")))
    return {
        f"{workspace_dir}/{path.name}": path
        for sub, workspace_dir in layout.items()
        for path in sorted((data / sub).iterdir())
        if path.is_file()
    }


def _is_core(package: str | None) -> bool:
    """Whether a definition comes from core's own distribution (or has no distribution)."""
    return package is None or canonicalize_name(package) == CORE_PACKAGE


class NosRegistry:
    """Instance-based NOS registry; ``default_nos_registry()`` for production."""

    def __init__(self) -> None:
        self._defs: dict[str, NosDefinition] = {}
        self._by_kind: dict[str, NosDefinition] = {}
        self._packages: dict[str, str | None] = {}
        self._claims: dict[tuple[str, str], NosDefinition] = {}
        self.load_failures: dict[str, str] = {}

    @staticmethod
    def _label(defn: NosDefinition, package: str | None) -> str:
        return f"{package or '(no package)'} ({defn.qualified_name})"

    def register(self, defn: NosDefinition, package: str | None = None) -> None:
        """Add a definition; a claim already taken raises ``ValueError``.

        A claim is a kind or alias, a NOS name, a default-profile row or a
        containerlab import rule (``NosDefinition.claims``). Core's own
        definition keeps its claims: registering one whose claims an outside
        definition holds removes that definition (recorded in
        ``load_failures``). Any other clash refuses the newcomer, naming both
        packages.
        """
        q = defn.qualified_name
        if q in self._defs:
            raise ValueError(f"NOS '{q}' is already registered")
        clashes = {key: self._claims[key] for key in sorted(defn.claims()) if key in self._claims}
        if clashes:
            holders = list({id(h): h for h in clashes.values()}.values())
            (what, value), holder = next(iter(clashes.items()))
            names = sorted(
                [
                    self._label(holder, self._packages[holder.qualified_name]),
                    self._label(defn, package),
                ]
            )
            message = f"NOS {what} {value} is claimed by more than one plugin: {', '.join(names)}"
            outsiders_only = all(not _is_core(self._packages[h.qualified_name]) for h in holders)
            if not (_is_core(package) and outsiders_only):
                raise ValueError(message)
            logger.error("%s; kept by core", message)
            for h in holders:
                self.load_failures[h.qualified_name] = f"{message}; kept by core"
                self._unregister(h)
        self._defs[q] = defn
        self._packages[q] = package
        for k in defn.kinds:
            self._by_kind[k] = defn
        for key in defn.claims():
            self._claims[key] = defn

    def _unregister(self, defn: NosDefinition) -> None:
        q = defn.qualified_name
        del self._defs[q]
        del self._packages[q]
        self._by_kind = {k: d for k, d in self._by_kind.items() if d is not defn}
        self._claims = {k: d for k, d in self._claims.items() if d is not defn}

    def discover_plugins(self, problems: ProblemSink | None = None) -> None:
        """Register every ``fabricgym.nos`` entry point.

        A plugin that fails to load is recorded in ``load_failures`` and
        skipped, as is one whose package may not use the definition's vendor
        namespace. When definitions make the same claim (a kind or alias, a
        NOS name, a default-profile row or a containerlab import rule; see
        ``NosDefinition.claims``), core's own definition keeps it and an
        outside claimant is refused; between two outside plugins both are
        refused. One error names every package.

        ``problems``, when given, is told ``(entry_point, reason)`` for each skip.
        """

        def report(ep: object, reason: str) -> None:
            if problems is not None:
                problems(ep, reason)

        candidates: list[tuple[str, str | None, NosDefinition]] = []
        entry_point_of: dict[int, object] = {}
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            try:
                defn = ep.load()
                if not isinstance(defn, NosDefinition):
                    logger.warning("NOS plugin '%s' is not a NosDefinition", ep.name)
                    report(ep, f"published {type(defn).__name__}, expected NosDefinition")
                    continue
                dist = getattr(ep, "dist", None)
                package = dist.name if dist else None
                if not registration_allowed(
                    package, defn.qualified_name, logger, problems=problems, entry_point=ep
                ):
                    reason = namespace_table().check(package, defn.qualified_name)
                    self.load_failures[ep.name] = reason or "refused registration"
                    continue
                if self._defs.get(defn.qualified_name) is defn:
                    continue
                candidates.append((ep.name, package, defn))
                entry_point_of[id(defn)] = ep
            except Exception as exc:  # a broken plugin must not break every run
                logger.warning("Failed to load NOS plugin '%s': %s", ep.name, exc)
                self.load_failures[ep.name] = str(exc)
                report(ep, f"failed to load: {exc}")

        claims: dict[tuple[str, str], list[tuple[str, str | None, NosDefinition]]] = {}
        for key, existing in self._claims.items():
            claims.setdefault(key, []).append(
                (existing.qualified_name, self._packages.get(existing.qualified_name), existing)
            )
        for item in candidates:
            for key in item[2].claims():
                claims.setdefault(key, []).append(item)

        refused: set[int] = set()
        for (what, value), claimants in sorted(claims.items()):
            if len(claimants) < 2:
                continue
            core = [c for c in claimants if _is_core(c[1])]
            # Core's own definition keeps its kinds; an outsider claiming one
            # is refused. Two core claimants, or none, refuse every claimant.
            losers = claimants if len(core) != 1 else [c for c in claimants if c is not core[0]]
            names = ", ".join(sorted(self._label(d, p) for _, p, d in claimants))
            outcome = "kept by core" if len(core) == 1 else "none registered"
            message = f"NOS {what} {value} is claimed by more than one plugin: {names}; {outcome}"
            logger.error(message)
            for ep_name, _, d in losers:
                refused.add(id(d))
                self.load_failures[ep_name] = message
                if id(d) in entry_point_of:
                    report(entry_point_of[id(d)], message)
        for ep_name, package, defn in candidates:
            if id(defn) in refused:
                continue
            try:
                self.register(defn, package)
            except Exception as exc:
                logger.warning("Failed to register NOS plugin '%s': %s", ep_name, exc)
                self.load_failures[ep_name] = str(exc)
                report(entry_point_of[id(defn)], str(exc))

    def definitions(self) -> list[NosDefinition]:
        """Every registered definition, ordered by qualified name."""
        return [self._defs[q] for q in sorted(self._defs)]

    def distribution_of(self, defn: NosDefinition) -> str | None:
        """Name of the distribution that registered ``defn``; None when it has none."""
        return self._packages.get(defn.qualified_name)

    def is_core(self, defn: NosDefinition) -> bool:
        """Whether ``defn`` was registered from core's own distribution."""
        return _is_core(self._packages.get(defn.qualified_name))

    def definition_for_kind(self, kind: str) -> NosDefinition:
        """The definition serving ``kind`` (a kind or alias); raises ``UnknownNosKind``."""
        defn = self._by_kind.get(kind)
        if defn is None:
            raise UnknownNosKind(kind, sorted(self._defs))
        return defn

    def kind_for_nos_name(self, nos: str) -> str:
        """The kind whose NOS reports itself as ``nos`` (an alias reports
        itself); raises ``UnknownNosKind``."""
        defns = self.definitions()
        for defn in defns:
            if nos in (defn.nos_names or {defn.kind}):
                return defn.kind
        # An alias names itself: ``sonic-vm`` is a kind in its own right.
        for defn in defns:
            if nos in defn.aliases:
                return nos
        raise UnknownNosKind(nos, sorted(self._defs))

    def kind_mappings_for(self, deployer: str) -> dict[str, Mapping[str, Any]]:
        """Every definition's raw kind-mapping entries for platforms realized by
        ``deployer`` (a platform's `PlatformMapping.deployer_name`), by kind."""
        return {
            kind: entry
            for defn in self.definitions()
            for kind, entry in defn.kind_mappings.get(deployer, {}).items()
        }

    def capabilities(self, kind: str) -> DriverCapabilities:
        """The kind's capabilities: its override, else the driver's; all false with no driver.

        A driver whose ``capabilities`` is missing or not a
        ``DriverCapabilities`` raises ``TypeError`` naming the definition,
        rather than silently reading as a driver that can do nothing.
        """
        defn = self.definition_for_kind(kind)
        if defn.driver is None:
            return DriverCapabilities()
        if kind in defn.kind_capabilities:
            return defn.kind_capabilities[kind]
        caps = getattr(defn.driver(), "capabilities", None)
        if not isinstance(caps, DriverCapabilities):
            raise TypeError(
                f"NOS '{defn.qualified_name}': its driver's 'capabilities' must be a "
                f"DriverCapabilities, got {type(caps).__name__}"
            )
        return caps

    def telemetry_profile(self, kind: str) -> GnmiProfile | None:
        """The gNMI profile for ``kind`` (a kind or alias): its definition's or a
        core-registered one; None for a kind with neither.

        A kind with both raises ``ValueError`` naming the two, rather than one
        silently shadowing the other.
        """
        from fabricgym._infrastructure.telemetry.gnmi_profile import CORE_PROFILES

        core = CORE_PROFILES.get(kind)
        defn = self._by_kind.get(kind)
        own = defn.telemetry if defn is not None else None
        if core is not None and own is not None and defn is not None:
            raise ValueError(
                f"kind {kind!r} has two gNMI profiles: core's ({core.label}) and "
                f"{defn.qualified_name!r}'s ({own.label}); a NOS definition that "
                f"carries its own profile replaces core's, so core's must be removed"
            )
        return own if own is not None else core

    def telemetry_kinds(self) -> frozenset[str]:
        """Every kind and alias that has a gNMI profile."""
        from fabricgym._infrastructure.telemetry.gnmi_profile import CORE_PROFILES

        served = {k for k, d in self._by_kind.items() if d.telemetry is not None}
        return frozenset(served | set(CORE_PROFILES))

    def all_prefix_targets(self) -> frozenset[str]:
        """Every gNMI prefix target any profile's subscriptions use."""
        from fabricgym._infrastructure.telemetry.gnmi_profile import CORE_PROFILES

        profiles = [d.telemetry for d in self._defs.values() if d.telemetry is not None]
        profiles += CORE_PROFILES.values()
        return frozenset().union(*(p.prefix_targets for p in profiles))


@functools.cache
def default_nos_registry() -> NosRegistry:
    """The process-wide registry, with every installed NOS plugin discovered once."""
    registry = NosRegistry()
    registry.discover_plugins()
    return registry


def capabilities_for_kind(kind: str) -> DriverCapabilities:
    """Capabilities of ``kind``'s driver; all false for a kind no plugin serves.

    For gates that treat an unknown kind as one without the capability. Build
    refuses a kind no plugin serves before these gates run, so an unknown kind
    reaches one only from a bound built where that plugin was installed (at
    deploy or drift); the gate then refuses the capability and the driver
    lookup names the missing plugin. The process-wide registry is read at
    call time.
    """
    try:
        return default_nos_registry().capabilities(kind)
    except UnknownNosKind:
        return DriverCapabilities()
