"""Shared helpers for the report generators.

Every generator builds loaders the same way, embeds Plotly figures the
same way, escapes the same HTML, and needs the same fabric/interface
color maps. Keep that machinery here so a change only has to land in one
place.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import plotly.graph_objects as go

if TYPE_CHECKING:
    import pandas as pd

from fabricgym._reporting import prepare as data_mod
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.render.core.themes import stable_color_map

# ---------------------------------------------------------------------------
# HTML primitives
# ---------------------------------------------------------------------------


# Page script: for every Plotly chart tagged meta="legendSingleSelect", make a
# plain legend single-click isolate the clicked series (always — never the
# native toggleothers "restore all" round-trip), and Ctrl/Cmd-click add/remove
# one. Inactive for any chart without the sentinel.
LEGEND_SINGLE_SELECT_JS = """<script>
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll(".plotly-graph-div").forEach(function (gd) {
    if (!gd.layout || gd.layout.meta !== "legendSingleSelect" || !gd.on) return;
    gd.on("plotly_legendclick", function (d) {
      var idx = d.curveNumber;
      var ev = d.event || {};
      if (ev.ctrlKey || ev.metaKey) {
        var cur = gd.data[idx].visible;
        Plotly.restyle(gd, { visible: cur === true ? "legendonly" : true }, [idx]);
      } else {
        var vis = [];
        for (var j = 0; j < gd.data.length; j++) vis.push(j === idx ? true : "legendonly");
        Plotly.restyle(gd, { visible: vis });
      }
      return false;
    });
    gd.on("plotly_legenddoubleclick", function () { return false; });
  });
});
</script>"""
"""Page script making a legend single-click isolate one series.

Lives here rather than in the emitter because more than one document
embeds it — ``html.py`` and the workload-diagnostics report — and two
copies would drift.
"""


def escape_html(text: str) -> str:
    """Escape HTML special characters in arbitrary text."""
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def plot_element_id(name: str) -> str:
    """The HTML element id a figure named ``name`` is rendered under.

    Its own function because two callers need to agree on it: ``fig_to_html``
    writes it, and the report layer checks up front that no two elements
    fold onto one id. Space and slash are the characters folded, so two
    names differing only in those would otherwise silently share an id.
    """
    return f"plot-{name}".replace(" ", "-").replace("/", "-")


def fig_to_html(
    name: str,
    title: str,
    fig: go.Figure,
    interactive: bool,
    intro_html: str = "",
) -> str:
    """Render a Plotly figure as a ``<div class="plot">`` snippet.

    ``name`` controls the div_id / img alt and is sanitized for the
    attribute context; ``title`` is the user-facing ``<h4>`` text and is
    HTML-escaped before interpolation (stored-XSS guard: callers can
    pass user-controlled values like topology names). ``intro_html`` is
    pre-rendered, already-escaped HTML inserted between the title and the
    chart (e.g. the What/Why talking point).
    """
    safe_title = escape_html(title)
    # Escape ``name`` before using it in the div_id / alt — both are
    # rendered inside HTML attributes, and ``name`` is typically user-
    # controlled (topology name from manifest). Apply the space/slash
    # cleanup *before* escaping so the result is a clean attribute value.
    safe_div_id = escape_html(plot_element_id(name))
    safe_alt = escape_html(name)
    if interactive:
        chart_html = fig.to_html(
            full_html=False,
            include_plotlyjs=False,
            div_id=safe_div_id,
        )
        return f'<div class="plot"><h4>{safe_title}</h4>{intro_html}{chart_html}</div>'
    img_bytes = fig.to_image(format="png", scale=2)
    img_b64 = base64.b64encode(img_bytes).decode("utf-8")
    return (
        f'<div class="plot"><h4>{safe_title}</h4>{intro_html}'
        f'<img src="data:image/png;base64,{img_b64}" alt="{safe_alt}"></div>'
    )


# ---------------------------------------------------------------------------
# Loader construction
# ---------------------------------------------------------------------------


def build_loaders(
    manifests: list[dict],
    manifest_paths: Optional[Sequence[Path]] = None,
) -> list[RunDataLoader]:
    """Build one ``RunDataLoader`` per manifest, threading the manifest's
    parent directory when ``manifest_paths`` is provided so sibling
    parquet files (timeseries.parquet, metrics.parquet) resolve."""
    loaders: list[RunDataLoader] = []
    for i, manifest in enumerate(manifests):
        if manifest_paths and i < len(manifest_paths):
            run_dir = manifest_paths[i].parent
            loader = RunDataLoader.from_manifest(manifest, run_path=run_dir)
        else:
            loader = RunDataLoader.from_manifest(manifest)
        loaders.append(loader)
    return loaders


def dedupe_topology_names(loaders: list[RunDataLoader]) -> None:
    """Disambiguate same-named topologies by appending the run dir.

    Mutates loaders in place via the private ``_topology_name_override``
    attribute, as every report generator has since the
    comparison-of-same-fabric workflow was added. No-op when every
    topology name is already unique.

    Reads ``topology_base_name()`` — the raw manifest name, never
    overridden — for both the collision count and the override it writes,
    which is what makes this idempotent. ``topology_name()`` returns the
    override once one is set, so counting or rebuilding from it appended a
    second suffix on every subsequent call (``clos-8h (run)`` becoming
    ``clos-8h (run) (run)``) and grew the name without bound. Callers that
    happen to call this exactly once per report were unaffected, which is
    why the defect stayed latent; deriving from the base name instead makes
    repeated calls produce byte-identical overrides, so a caller need not
    track whether the pass has already run.
    """
    counts: dict[str, int] = {}
    for loader in loaders:
        name = loader.topology_base_name()
        counts[name] = counts.get(name, 0) + 1
    if not any(v > 1 for v in counts.values()):
        return
    for loader in loaders:
        base = loader.topology_base_name()
        run_label = loader.run_path.name
        loader._topology_name_override = f"{base} ({run_label})"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Plugin diagnostics
# ---------------------------------------------------------------------------


def build_plugin_diagnostic_figs(
    manifests: Sequence[dict],
    loaders: Sequence[RunDataLoader],
) -> list[tuple[str, list[tuple[str, str, str, go.Figure]]]]:
    """Per-fabric plugin diagnostic figures from registered chart specs.

    Any registered workload with ``chart_specs`` and per-trial artifacts
    contributes; zero per-plugin code here. Returns
    ``[(fabric_name, [(fig_id, title, kind, fig), ...]), ...]`` with one
    entry per fabric that produced at least one figure; ``kind`` is the
    ChartSpec discriminator (cdf/heatmap/scatter/...).
    """
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._reporting.data.io import read_artifact
    from fabricgym._reporting.render.chart_renderer import render_chart

    # Entry-point-registered workload plugins must be loaded or runs tagged
    # with a plugin workload silently render nothing even when the plugin is
    # installed. discover_plugins is idempotent.
    default_registry.discover_plugins()

    sections: list[tuple[str, list[tuple[str, str, str, go.Figure]]]] = []
    for i, loader in enumerate(loaders):
        workload_name = (manifests[i].get("tags") or {}).get("workload")
        if not workload_name:
            continue
        try:
            defn = default_registry.get(workload_name)
        except (KeyError, ValueError):
            continue
        if not defn.chart_specs:
            continue
        trials = loader.plugin_artifact_paths(defn.qualified_name)
        if not trials:
            continue

        table_cache: dict[Path, pd.DataFrame] = {}
        figs: list[tuple[str, str, str, go.Figure]] = []
        for trial in trials:
            # Suffix each fig_id with the spec's position so two specs of
            # the same kind (e.g. two CdfSpecs on different source_keys)
            # produce distinct div IDs.
            for spec_idx, spec in enumerate(defn.chart_specs):
                rel = trial["files"].get(spec.source_key)
                if not rel:
                    continue
                full = loader.run_path / rel
                if full not in table_cache:
                    table_cache[full] = read_artifact(full)
                fig = render_chart(spec, table_cache[full])
                fig_id = f"plugin_{defn.qualified_name}_{spec.kind}_{spec_idx}_{trial['tag']}"
                figs.append((fig_id, spec.title, spec.kind, fig))

        if figs:
            fabric_name = loader.topology_name() or f"fabric_{i}"
            sections.append((fabric_name, figs))

    return sections


# ---------------------------------------------------------------------------
# Color maps
# ---------------------------------------------------------------------------


def build_fabric_color_map(
    loaders: list[RunDataLoader], palette: list[str] | None = None
) -> dict[str, str]:
    """Stable fabric_name → color map built from the unfiltered loader
    list. Pass the result into every comparison plot so a fabric that
    drops out of one prepare step keeps its color in the others.

    ``palette`` overrides the default QUALITATIVE_PALETTE when provided.
    """
    return stable_color_map((loader.topology_name() for loader in loaders), palette=palette)


def build_interface_color_map(
    loaders: list[RunDataLoader], palette: list[str] | None = None
) -> dict[str, str]:
    """Stable interface_label → color map spanning every loader.

    Driven off ``prepare_ingress_utilization`` because that's the
    canonical labeled-interface dataset (it applies the
    ``leaf0→host0`` peer-aware labeling). Loaders that don't yield
    ingress data simply contribute no entries.

    ``palette`` overrides the default QUALITATIVE_PALETTE when provided.
    """
    keys: list[str] = []
    for loader in loaders:
        ingress = data_mod.prepare_ingress_utilization(loader)
        if ingress is None:
            continue
        for iface in sorted(ingress.df["interface"].unique()):
            keys.append(str(iface))
    return stable_color_map(keys, palette=palette)
