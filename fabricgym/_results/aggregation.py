"""
Aggregation functionality for FabricGym results.

Provides statistical aggregation across multiple experiment runs:
- Metric statistics (count, min, max, mean, percentiles)
- Baseline comparisons with deltas
- Filtering and selection
"""

import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .manager import ResultManager, ResultRun
from .query import ResultQuery


def safe_is_number(v: Any) -> bool:
    """Check if value is a finite number (not bool, NaN, or inf)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def coerce_numeric(v: Any) -> Optional[float]:
    """
    Attempt to coerce a value into a float for metric aggregation.

    Args:
        v: Value to coerce

    Returns:
        Float value if numeric, None otherwise
    """
    if safe_is_number(v):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            val = float(s)
            if math.isfinite(val):
                return val
        except (ValueError, OverflowError):
            return None
    return None


def nearest_rank_percentile(sorted_values: List[float], pct: float) -> float:
    """
    Calculate percentile using nearest-rank method.

    Args:
        sorted_values: Pre-sorted list of values
        pct: Percentile to calculate (0-100)

    Returns:
        Percentile value
    """
    if not sorted_values:
        return float("nan")
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = max(1, math.ceil((pct / 100.0) * len(sorted_values)))
    return sorted_values[k - 1]


def compute_stats(values: List[float]) -> Dict[str, Union[int, float]]:
    """
    Compute statistical summary of values.

    Args:
        values: List of numeric values

    Returns:
        Dictionary with count, min, max, mean, and percentiles (if >=2 values)
    """
    out: Dict[str, Union[int, float]] = {}
    if not values:
        return out

    count = len(values)
    out["count"] = count
    out["min"] = min(values)
    out["max"] = max(values)
    out["mean"] = statistics.fmean(values) if count else float("nan")

    if count >= 2:
        sv = sorted(values)
        out["p50"] = nearest_rank_percentile(sv, 50)
        out["p90"] = nearest_rank_percentile(sv, 90)
        out["p99"] = nearest_rank_percentile(sv, 99)

    return out


class RunAggregator:
    """
    Aggregates metrics across multiple experiment runs.
    """

    def __init__(self, manager: Optional[ResultManager] = None):
        """
        Initialize aggregator.

        Args:
            manager: ResultManager instance. Creates new one if not provided.
        """
        self.manager = manager or ResultManager()
        self.query = ResultQuery(self.manager)

    def _load_manifest(self, run: ResultRun) -> Optional[Dict[str, Any]]:
        """Load manifest.json for a run."""
        manifest_path = run.path / "manifest.json"
        if not manifest_path.exists():
            return None
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest: Dict[str, Any] = json.load(f)
            return manifest
        except Exception:
            return None

    def _extract_metrics(self, manifest: Dict[str, Any]) -> Dict[str, float]:
        """Extract numeric metrics from manifest."""
        metrics: Dict[str, float] = {}
        metrics_obj = manifest.get("metrics", {})
        if not isinstance(metrics_obj, dict):
            return metrics

        for key, value in metrics_obj.items():
            numeric_val = coerce_numeric(value)
            if numeric_val is not None:
                metrics[key] = numeric_val

        return metrics

    def _get_validation_status(self, run: ResultRun) -> str:
        """Get validation status from validation_result.json."""
        validation_file = run.path / "validation_result.json"
        if validation_file.exists():
            try:
                with open(validation_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return str(data.get("status", "UNKNOWN"))
            except Exception:
                pass
        return "UNKNOWN"

    def aggregate_runs(
        self,
        runs: List[ResultRun],
        baseline_index: int = 0,
    ) -> Dict[str, Any]:
        """
        Aggregate metrics across multiple runs.

        Args:
            runs: List of ResultRun instances to aggregate
            baseline_index: Index of run to use as baseline for delta calculations

        Returns:
            Dictionary containing aggregation results
        """
        if not runs:
            return {
                "schema_version": "0.1.0",
                "generated_utc": datetime.now(timezone.utc).isoformat(),
                "member_count": 0,
                "metrics": {},
                "members": [],
            }

        # Collect metrics from all runs
        members = []
        member_metrics: List[Dict[str, float]] = []
        metric_values: Dict[str, List[float]] = {}

        for run in runs:
            manifest = self._load_manifest(run)
            if not manifest:
                continue

            metrics = self._extract_metrics(manifest)
            validation_status = self._get_validation_status(run)

            member_info = {
                "path": str(run.path),
                "experiment": run.get_all_tags().get("experiment"),
                "timestamp": run.metadata.get("timestamp_local"),
                "git_sha": run.metadata.get("git_sha"),
                "validation_status": validation_status,
                "metrics": metrics,
            }
            members.append(member_info)
            member_metrics.append(metrics)

            # Collect metric values for aggregation
            for key, value in metrics.items():
                if key not in metric_values:
                    metric_values[key] = []
                metric_values[key].append(value)

        # Compute aggregate statistics
        aggregated_metrics = {}
        for key, values in metric_values.items():
            aggregated_metrics[key] = compute_stats(values)

        # Compute baseline deltas if applicable
        baseline_metrics = None
        if 0 <= baseline_index < len(members):
            baseline_metrics = member_metrics[baseline_index]

        if baseline_metrics:
            for key in aggregated_metrics:
                baseline_val = baseline_metrics.get(key)
                if baseline_val is not None and baseline_val != 0:
                    stats = aggregated_metrics[key]
                    if "mean" in stats:
                        delta_abs = stats["mean"] - baseline_val
                        delta_pct = (delta_abs / baseline_val) * 100
                        stats["baseline_delta_abs"] = delta_abs
                        stats["baseline_delta_pct"] = delta_pct

        # Build aggregation output
        result = {
            "schema_version": "0.1.0",
            "generated_utc": datetime.now(timezone.utc).isoformat(),
            "member_count": len(members),
            "baseline_index": baseline_index if baseline_metrics else None,
            "metrics": aggregated_metrics,
            "members": members,
        }

        return result

    def save_aggregation(
        self,
        aggregation: Dict[str, Any],
        output_path: Optional[Path] = None,
    ) -> Path:
        """
        Save aggregation results to a JSON file.

        Args:
            aggregation: Aggregation results dictionary
            output_path: Path to save to. Auto-generates if not provided.

        Returns:
            Path where aggregation was saved
        """
        if output_path is None:
            # Generate filename: agg_<timestamp>_<sha>.json
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            git_sha = self.manager._get_git_sha(short=True)[:6]
            filename = f"agg_{timestamp}_{git_sha}.json"
            output_path = self.manager.results_root / "aggregations" / filename

        output_path.parent.mkdir(parents=True, exist_ok=True)

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(aggregation, f, indent=2, sort_keys=True)
            f.write("\n")

        return output_path
