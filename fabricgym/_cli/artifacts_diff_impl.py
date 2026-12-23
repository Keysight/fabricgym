"""Implementation of `fabricgym artifacts diff` — generic plugin dispatch."""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import pandas as pd

from fabricgym._domain.visualization import DiffSpec
from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry
from fabricgym._reporting.data.io import read_artifact, read_artifact_columns
from fabricgym._reporting.data.loaders import RunDataLoader


def compute_diff(
    path_a: Path,
    path_b: Path,
    *,
    metric: str,
    by_extra: str | None = None,
) -> pd.DataFrame:
    """Return a per-group delta DataFrame between two runs of the same plugin.

    Walks the plugin's ``diff_specs``; the first DiffSpec whose source_key
    contains ``metric`` is used. Columns: ``label, value_a, value_b, delta,
    pct_change``.

    When ``by_extra`` is provided, the slug is resolved against the chosen
    DiffSpec's ``extra_groupings`` map and the resolved column is appended
    to ``group_by`` (giving per-(base × extra) deltas). Unknown slugs raise
    ``ValueError`` listing the valid slugs.

    Multi-trial runs (e.g., sweeps that emit multiple manifest-level
    trials) currently diff only the first trial in each run; a
    ``UserWarning`` is emitted when that path is taken.
    """
    defn_a = _resolve_definition(path_a)
    defn_b = _resolve_definition(path_b)
    if defn_a.qualified_name != defn_b.qualified_name:
        raise ValueError(
            f"runs must be from the same plugin: "
            f"{defn_a.qualified_name!r} vs {defn_b.qualified_name!r}"
        )
    defn = defn_a

    spec = _find_diff_spec(defn, path_a, metric)
    extra_column = _resolve_by_extra(spec, by_extra) if by_extra else None

    loader_a = RunDataLoader(path_a)
    loader_b = RunDataLoader(path_b)
    df_a = _load_table(loader_a, defn, spec)
    df_b = _load_table(loader_b, defn, spec)

    grouped_a = _group_and_label(df_a, spec, metric, by_extra, extra_column)
    grouped_b = _group_and_label(df_b, spec, metric, by_extra, extra_column)

    merged = grouped_a.merge(grouped_b, on="label", how="outer", suffixes=("_a", "_b")).fillna(0)
    merged["delta"] = merged["value_b"] - merged["value_a"]
    merged["pct_change"] = merged.apply(
        lambda r: (r["delta"] / r["value_a"] * 100.0) if r["value_a"] else float("nan"),
        axis=1,
    )
    return merged.sort_values("label").reset_index(drop=True)


def _resolve_by_extra(spec: DiffSpec, slug: str) -> str:
    """Map a user-typed --by-extra slug to a DataFrame column."""
    if slug not in spec.extra_groupings:
        valid = sorted(spec.extra_groupings.keys()) or ["(none declared)"]
        raise ValueError(
            f"unknown --by-extra {slug!r} for source_key={spec.source_key!r}. "
            f"Valid: {', '.join(valid)}"
        )
    return spec.extra_groupings[slug]


def list_extras(path: Path) -> dict[str, dict[str, str]]:
    """Return the extra-groupings matrix for a run's resolved plugin.

    Shape: ``{source_key: {slug: column}}``. Useful for ``--list-extras``
    discovery before running an actual diff.
    """
    defn = _resolve_definition(path)
    return {spec.source_key: dict(spec.extra_groupings) for spec in defn.diff_specs}


def _resolve_definition(path: Path) -> WorkloadDefinition:
    manifest = json.loads((path / "manifest.json").read_text())
    workload_name = (manifest.get("tags") or {}).get("workload")
    if not workload_name:
        raise ValueError(f"run at {path} has no tags.workload")
    try:
        return default_registry.get(workload_name)
    except (KeyError, ValueError):
        # Lazily load entry-point-registered plugins so the CLI works
        # without callers having to wire discovery themselves.
        default_registry.discover_plugins()
        try:
            return default_registry.get(workload_name)
        except (KeyError, ValueError) as e:
            raise ValueError(f"run at {path} uses unregistered workload {workload_name!r}") from e


def _find_diff_spec(defn: WorkloadDefinition, path: Path, metric: str) -> DiffSpec:
    loader = RunDataLoader(path)
    trials = loader.plugin_artifact_paths(defn.qualified_name)
    if not trials:
        raise ValueError(f"run at {path} has no plugin artifacts")

    if len(trials) > 1:
        other_tags = [t.get("tag") for t in trials[1:]]
        warnings.warn(
            f"run at {path} has {len(trials)} trials; diffing only the first "
            f"({trials[0].get('tag')!r}). Other trial tags: {other_tags}. "
            "Per-trial selection is not yet supported.",
            UserWarning,
            stacklevel=3,
        )

    first_trial = trials[0]
    for spec in defn.diff_specs:
        rel = first_trial["files"].get(spec.source_key)
        if not rel:
            continue
        # Peek at header without loading whole file (format-dispatched).
        if metric in read_artifact_columns(path / rel):
            return spec

    raise ValueError(
        f"metric {metric!r} not found in any DiffSpec for "
        f"{defn.qualified_name}; available diff_specs: "
        f"{[s.source_key for s in defn.diff_specs]}"
    )


def _load_table(loader: RunDataLoader, defn: WorkloadDefinition, spec: DiffSpec) -> pd.DataFrame:
    trials = loader.plugin_artifact_paths(defn.qualified_name)
    rel = trials[0]["files"][spec.source_key]
    return read_artifact(loader.run_path / rel)


def _group_and_label(
    df: pd.DataFrame,
    spec: DiffSpec,
    metric: str,
    by_extra: str | None = None,
    extra_column: str | None = None,
) -> pd.DataFrame:
    group_by = list(spec.group_by)
    if extra_column is not None:
        if extra_column not in df.columns:
            raise ValueError(
                f"extra grouping column {extra_column!r} (from --by-extra "
                f"{by_extra!r}) not in source table; available: "
                f"{sorted(df.columns)}"
            )
        group_by = [*group_by, extra_column]

    grouped = df.groupby(group_by, as_index=False)[metric].agg(spec.agg)

    if extra_column is not None:
        # Append the extra dimension to each row's label so the rendered
        # output distinguishes (base, extra) combinations.
        def _label(row: pd.Series) -> str:
            base = spec.label_template.format_map(row.to_dict())
            return f"{base} ({by_extra}={row[extra_column]})"

        grouped["label"] = grouped.apply(_label, axis=1)
    else:
        grouped["label"] = grouped.apply(
            lambda r: spec.label_template.format_map(r.to_dict()),
            axis=1,
        )
    return grouped.rename(columns={metric: "value"})[["label", "value"]]


def render_extras(extras: dict[str, dict[str, str]], *, as_json: bool) -> str:
    """Format the output of ``list_extras`` for the CLI."""
    if as_json:
        return json.dumps(extras, indent=2)
    if not extras or not any(extras.values()):
        return "No --by-extra slugs declared by this plugin."
    lines = []
    for source_key, mapping in sorted(extras.items()):
        lines.append(f"{source_key}:")
        if not mapping:
            lines.append("  (none)")
            continue
        for slug, col in sorted(mapping.items()):
            lines.append(f"  {slug:<24} → {col}")
    return "\n".join(lines)


def render_diff(diff: pd.DataFrame, *, metric: str, ids: tuple[int, int], as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "metric": metric,
                "run_a": ids[0],
                "run_b": ids[1],
                "rows": diff.to_dict(orient="records"),
            },
            indent=2,
        )
    id_a, id_b = ids
    header = (
        f"{'label':<32} {f'{metric} (A:{id_a})':>18} "
        f"{f'{metric} (B:{id_b})':>18} {'Δ':>10} {'%':>8}"
    )
    lines = [header, "-" * len(header)]
    for row in diff.itertuples(index=False):
        pct = "" if pd.isna(row.pct_change) else f"{row.pct_change:+.1f}%"
        lines.append(
            f"{str(row.label):<32} {row.value_a:>18} {row.value_b:>18} {row.delta:>+10} {pct:>8}"
        )
    return "\n".join(lines)
