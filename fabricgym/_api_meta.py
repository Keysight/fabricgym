"""What FabricGym promises about each public surface.

Every public namespace, every ``fabricgym.*`` entry-point group and every
CLI command has a stability and the version it was added in. The
documentation site shows both on every page, and its check fails on a
surface missing here, so a new namespace, seam or command cannot ship
without saying how far a user may rely on it.

What was released before the docs site existed is ``stable``; what was
still in development when it landed is ``experimental``, until promoted by
editing this file. An export takes its namespace's stability unless
``EXPORTS`` says otherwise, and a CLI command its nearest declared
ancestor's. An export's own version is the ``Since:`` line in its
docstring; a member without one has its parent's.
"""

from typing import Final, Literal

Stability = Literal["stable", "experimental", "deprecated"]

FIRST_DOCUMENTED: Final = "v1.0.0"

_STABLE: Final[tuple[Stability, str]] = ("stable", FIRST_DOCUMENTED)
_EXPERIMENTAL: Final[tuple[Stability, str]] = ("experimental", FIRST_DOCUMENTED)

NAMESPACES: Final[dict[str, tuple[Stability, str]]] = {
    "fabricgym.analysis": _STABLE,
    "fabricgym.fabric": _STABLE,
    "fabricgym.fabric.templates": _STABLE,
    "fabricgym.impairments": _EXPERIMENTAL,
    "fabricgym.installation": _EXPERIMENTAL,
    "fabricgym.methodologies": _EXPERIMENTAL,
    "fabricgym.reporting": _STABLE,
    "fabricgym.runs": _EXPERIMENTAL,
    "fabricgym.telemetry": _STABLE,
    "fabricgym.testing": _EXPERIMENTAL,
    "fabricgym.trials": _STABLE,
    "fabricgym.workloads": _STABLE,
}

# Exports whose stability differs from their namespace's.
EXPORTS: Final[dict[str, Stability]] = {
    "fabricgym.reporting.LEAF_SPINE_BYTES": "experimental",
    "fabricgym.analysis.interval_jfi": "experimental",
    "fabricgym.analysis.jain_index": "experimental",
    "fabricgym.analysis.overall_jfi": "experimental",
    "fabricgym.analysis.random_hashing_expectation": "experimental",
    "fabricgym.analysis.trim_window": "experimental",
    "fabricgym.fabric.NodeDesiredState": "experimental",
    "fabricgym.fabric.DesiredInterface": "experimental",
    "fabricgym.fabric.DesiredVlanMember": "experimental",
    "fabricgym.fabric.DesiredBundle": "experimental",
    "fabricgym.fabric.DesiredSvi": "experimental",
    "fabricgym.fabric.DesiredQos": "experimental",
    "fabricgym.fabric.DesiredCounterPoll": "experimental",
    "fabricgym.fabric.LiveNodeState": "experimental",
    "fabricgym.fabric.LiveRouterInterface": "experimental",
    "fabricgym.fabric.LiveBundle": "experimental",
    "fabricgym.fabric.MergeOp": "experimental",
    "fabricgym.fabric.MergeTable": "experimental",
    "fabricgym.fabric.StateDiff": "experimental",
    "fabricgym.fabric.StateConflict": "experimental",
    "fabricgym.fabric.MergeCommandPlan": "experimental",
    "fabricgym.fabric.NodeSession": "experimental",
    "fabricgym.fabric.PeerInfo": "experimental",
    "fabricgym.fabric.AdminChange": "experimental",
    "fabricgym.fabric.BgpSession": "experimental",
    "fabricgym.fabric.CounterPollIntervals": "experimental",
    "fabricgym.fabric.EcnMarking": "experimental",
    "fabricgym.fabric.NtpStatus": "experimental",
    "fabricgym.fabric.OctetReading": "experimental",
    "fabricgym.fabric.PortMtu": "experimental",
    "fabricgym.fabric.PortState": "experimental",
    "fabricgym.fabric.RoutingSummary": "experimental",
    "fabricgym.fabric.SwitchReadsDefault": "experimental",
    "fabricgym.fabric.node_driver": "experimental",
    "fabricgym.fabric.BgpIdentity": "experimental",
    "fabricgym.fabric.BgpdUnreachable": "experimental",
    "fabricgym.fabric.NotSupportedByDriver": "experimental",
    "fabricgym.fabric.AttestationResult": "experimental",
    "fabricgym.fabric.attest_full": "experimental",
    "fabricgym.fabric.port_number": "experimental",
    "fabricgym.fabric.sort_ports": "experimental",
    "fabricgym.fabric.resolve_bundles": "experimental",
    "fabricgym.fabric.parse_lldpctl_json": "experimental",
    "fabricgym.fabric.NOSAdapter": "experimental",
    "fabricgym.fabric.ManagedSSHExecutor": "experimental",
    "fabricgym.fabric.open_ssh_session": "experimental",
    "fabricgym.fabric.require_ssh": "experimental",
    "fabricgym.fabric.ClabImportRule": "experimental",
    "fabricgym.fabric.DriverCapabilities": "experimental",
    "fabricgym.fabric.NosDefinition": "experimental",
    "fabricgym.fabric.ProfileRow": "experimental",
    "fabricgym.fabric.UnknownNosKind": "experimental",
    "fabricgym.fabric.package_kind_mappings": "experimental",
    "fabricgym.fabric.package_shipped_files": "experimental",
    "fabricgym.reporting.HighlightSpec": "experimental",
    "fabricgym.reporting.Panel": "experimental",
    "fabricgym.reporting.Requires": "experimental",
    "fabricgym.reporting.Slot": "experimental",
    "fabricgym.reporting.check_panel": "experimental",
    "fabricgym.reporting.highlight": "experimental",
    "fabricgym.reporting.ChartRenderError": "experimental",
    "fabricgym.reporting.render_chart": "experimental",
    "fabricgym.reporting.FABRICGYM_TEMPLATE": "experimental",
    "fabricgym.reporting.FABRICGYM_DARK_TEMPLATE": "experimental",
    "fabricgym.reporting.QUALITATIVE_PALETTE": "experimental",
    "fabricgym.reporting.DARK_QUALITATIVE_PALETTE": "experimental",
    "fabricgym.reporting.DARK_SURFACE": "experimental",
    "fabricgym.reporting.applies": "experimental",
    "fabricgym.reporting.ReportRegistry": "experimental",
    "fabricgym.reporting.RoleRegistry": "experimental",
    "fabricgym.reporting.SourceRegistry": "experimental",
    "fabricgym.reporting.default_role_registry": "experimental",
    "fabricgym.reporting.default_source_registry": "experimental",
    "fabricgym.reporting.RenderedReport": "experimental",
    "fabricgym.reporting.rendered_reports": "experimental",
    "fabricgym.reporting.run_reports_dir": "experimental",
    "fabricgym.reporting.PanelRegistry": "experimental",
    "fabricgym.reporting.PanelOutcome": "experimental",
    "fabricgym.reporting.RunProbe": "experimental",
    "fabricgym.reporting.ProbeCache": "experimental",
    "fabricgym.reporting.eligible": "experimental",
    "fabricgym.reporting.tabs_for": "experimental",
    "fabricgym.reporting.run_panel": "experimental",
    "fabricgym.reporting.compare_frame": "experimental",
    "fabricgym.reporting.bucket_seconds": "experimental",
    "fabricgym.reporting.discover_panels": "experimental",
    "fabricgym.reporting.discover_reports": "experimental",
    "fabricgym.telemetry.GnmiBuildContext": "experimental",
    "fabricgym.telemetry.GnmiProfile": "experimental",
    "fabricgym.telemetry.METRIC_NAMES": "experimental",
    "fabricgym.telemetry.OtelDatapoint": "experimental",
    "fabricgym.telemetry.OtelRun": "experimental",
    "fabricgym.telemetry.attribute_columns": "experimental",
    "fabricgym.telemetry.otel_sql_session": "experimental",
    "fabricgym.telemetry.read_otel_table": "experimental",
    "fabricgym.workloads.HighlightSpec": "experimental",
}

ENTRY_POINT_GROUPS: Final[dict[str, tuple[Stability, str]]] = {
    "fabricgym.docs": _EXPERIMENTAL,
    "fabricgym.fabric.templates": _STABLE,
    "fabricgym.impairments": _EXPERIMENTAL,
    "fabricgym.methodologies": _EXPERIMENTAL,
    "fabricgym.nos": _EXPERIMENTAL,
    "fabricgym.panels": _EXPERIMENTAL,
    "fabricgym.reports": _STABLE,
    "fabricgym.roles": _STABLE,
    "fabricgym.setup": _EXPERIMENTAL,
    "fabricgym.site_files": _EXPERIMENTAL,
    "fabricgym.sources": _STABLE,
    "fabricgym.workloads": _STABLE,
}

# Command paths without "fabricgym"; a subcommand without an entry has its
# nearest declared ancestor's. The advanced groups --help-all lists (config,
# telemetry, version) are declared too: the docs site gives them pages.
CLI_COMMANDS: Final[dict[str, tuple[Stability, str]]] = {
    "artifacts": _STABLE,
    "cleanup": _STABLE,
    "config": _STABLE,
    "credentials": _STABLE,
    "experiment": _EXPERIMENTAL,
    "fabric": _STABLE,
    "impairments": _EXPERIMENTAL,
    "lab": _STABLE,
    "methodology": _EXPERIMENTAL,
    "plugins": _STABLE,
    "results": _STABLE,
    "run": _STABLE,
    "setup": _STABLE,
    "smoke": _STABLE,
    "telemetry": _STABLE,
    "version": _STABLE,
}


def export_stability(namespace: str, name: str) -> Stability:
    """An export's stability: its own entry in EXPORTS, else its namespace's."""
    return EXPORTS.get(f"{namespace}.{name}", NAMESPACES[namespace][0])


def command_meta(path: str) -> tuple[Stability, str] | None:
    """A command's stability and version: its own entry, else its nearest
    declared ancestor's; None for a command nothing declares."""
    parts = path.split()
    while parts:
        found = CLI_COMMANDS.get(" ".join(parts))
        if found is not None:
            return found
        parts.pop()
    return None
