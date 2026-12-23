"""Turn a workload's output into a run's manifest blocks."""

from collections.abc import Mapping
from typing import Any

import structlog

from fabricgym._domain.results import PluginArtifact, RunResults, WorkloadMetrics
from fabricgym._domain.workloads.registry import WorkloadDefinition

logger = structlog.get_logger(__name__)


def _run_namespaces(results: RunResults) -> set[str]:
    """Plugin namespaces present in a run's results.

    Every key of ``artifacts["plugins"]``, plus the ``<vendor>.<name>`` prefix of each
    ``plugin_artifacts`` key. Keys with fewer than three dot-segments are malformed and
    ignored.
    """
    namespaces: set[str] = set()
    plugins = results.artifacts.get("plugins")
    if isinstance(plugins, dict):
        namespaces.update(str(k) for k in plugins)
    for key in results.plugin_artifacts:
        parts = key.split(".")
        if len(parts) >= 3:
            namespaces.add(".".join(parts[:2]))
    return namespaces


def apply_workload_output(
    results: RunResults,
    *,
    metrics: WorkloadMetrics,
    manifest_artifacts: Mapping[str, Any],
    workload: WorkloadDefinition | None,
    workload_kind: str,
) -> None:
    """Fold a workload's metrics artifacts and manifest entries into ``results``.

    Slugs in ``metrics.artifacts`` are qualified as ``<workload.qualified_name>.<slug>``
    into ``results.plugin_artifacts``, carrying the spec's name and show flag. A slug
    with no matching ``ArtifactSpec`` (or any slug when ``workload`` is None) is
    dropped with a ``plugin_artifact_undeclared`` warning: the contract is "declare
    what you emit". ``manifest_artifacts`` merge into ``results.artifacts`` (the
    ``"plugins"`` dict merges one level deep, other keys are set flat), and
    ``results.plugin_owners`` records who owns each namespace the run touched.
    """
    plugin_metric_artifacts = getattr(metrics, "artifacts", None) or {}
    if plugin_metric_artifacts:
        spec_by_slug = {spec.slug: spec for spec in workload.artifacts} if workload else {}
        qualified_prefix = workload.qualified_name if workload else None

        for local_slug, value in plugin_metric_artifacts.items():
            spec = spec_by_slug.get(local_slug)
            if spec is None or qualified_prefix is None:
                logger.warning(
                    "plugin_artifact_undeclared",
                    workload=workload_kind,
                    slug=local_slug,
                    reason="no matching ArtifactSpec on WorkloadDefinition",
                )
                continue
            qualified = f"{qualified_prefix}.{spec.slug}"
            results.plugin_artifacts[qualified] = PluginArtifact(
                value=value,
                name=spec.name,
                show_in_results_show=spec.show_in_results_show,
            )

    # Plugins write under {"plugins": {"<ns>": {...}}}; flat path entries (rare for
    # plugins) are also accepted.
    for key, value in manifest_artifacts.items():
        if key == "plugins" and isinstance(value, dict):
            existing = results.artifacts.setdefault("plugins", {})
            existing.update(value)
        else:
            results.artifacts[key] = value

    # Record who owns each plugin namespace this run touched.
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._infrastructure.plugin_packages import namespace_owners

    namespaces = _run_namespaces(results)
    owners = namespace_owners(namespaces)
    if any(owner is None for owner in owners.values()):
        # Only the CLI discovers workloads before a run; a Python-API run
        # (trials.run) may not have. Discovery is idempotent and cheap once done,
        # and only runs here when a namespace is still unresolved, so a run with no
        # plugin data never pays for importing every plugin.
        default_registry.discover_plugins()
        owners = namespace_owners(namespaces)
    results.plugin_owners = owners
