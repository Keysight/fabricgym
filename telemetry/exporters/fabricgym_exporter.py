#!/usr/bin/env python3
"""
fabricgym_exporter

Exports latest experiment KPIs from FabricGym run artifacts as Prometheus metrics.

Metrics emitted (if present in most recent result.json or manifest.json):
  fabricgym_ideal_ratio
  fabricgym_throughput_gbps
  fabricgym_retransmits
  fabricgym_jct_seconds
  fabricgym_validation_duration_ms        # (from validation_result.json sidecar if present)
  fabricgym_validation_schema_source{source="CACHED|FILE|UNKNOWN"} 1

Selection logic:
  - Uses fabricgym._results library to find latest run
  - Parse manifest.json for metrics

Environment variables:
  FABRICGYM_RESULTS_ROOT  Results root holding runs/ (required)
  PORT                    Listen port (default: 9108)
"""

import json
import math
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# Add parent directory to path to import fabricgym._results
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))


def require_results_library():
    """Exit non-zero with a clear error when fabricgym._results is not importable.

    Without it every scrape would report no artifacts, which looks like an idle
    stack rather than a broken one.
    """
    try:
        import fabricgym._results  # noqa: F401
    except ImportError as e:
        sys.exit(
            f"fabricgym_exporter: cannot import fabricgym._results ({e}); check the /pylib/fabricgym/_results mount"
        )


def require_artifacts_root():
    """FABRICGYM_RESULTS_ROOT names the results root, whose runs/ must exist: a compose
    file that mounts the runs dir as the root would otherwise export nothing."""
    from exporter_guards import require_artifacts_root as check

    check("FABRICGYM_RESULTS_ROOT", "runs")


PORT = int(os.environ.get("PORT", "9108"))

METRIC_SPECS = [
    ("ideal_ratio", "Latest ideal ratio from artifacts"),
    ("throughput_gbps", "Latest workload throughput (Gbps)"),
    ("retransmits", "Latest workload TCP retransmits"),
    ("jct_seconds", "Job completion time (seconds)"),
]


def find_latest_manifest():
    """Find the latest run's manifest using fabricgym._results library."""
    try:
        from fabricgym._results import ResultManager

        # Pass the root: without one ResultManager resolves it through fabricgym's
        # installation config, and the container has only the results library.
        manager = ResultManager(results_root=Path(os.environ["FABRICGYM_RESULTS_ROOT"]))
        latest_run = manager.get_latest_run()
        if latest_run:
            manifest_path = latest_run.path / "manifest.json"
            if manifest_path.exists():
                return str(manifest_path)
    except Exception:
        traceback.print_exc()
    return None


def extract_metric(js, key):
    # Try root, then metrics dict
    candidates = [js.get(key), js.get("metrics", {}).get(key)]
    for val in candidates:
        if val is None:
            continue
        try:
            # Strings like "" ignored
            if isinstance(val, str) and not val.strip():
                continue
            fv = float(val)
            if math.isnan(fv) or math.isinf(fv):
                continue
            return fv
        except Exception:
            continue
    return None


def build_metrics_payload():
    mpath = find_latest_manifest()
    metrics_lines = []
    if not mpath:
        # Provide an info metric with value 0 to indicate absence
        metrics_lines.append(
            "# HELP fabricgym_artifacts_found Indicates if any artifact JSON was found (1=yes,0=no)"
        )
        metrics_lines.append("# TYPE fabricgym_artifacts_found gauge")
        metrics_lines.append("fabricgym_artifacts_found 0")
        return "\n".join(metrics_lines) + "\n"
    try:
        with open(mpath) as f:
            js = json.load(f)
    except Exception:
        tb = traceback.format_exc().replace("\n", "\\n")
        metrics_lines.append("# HELP fabricgym_exporter_error Exporter JSON parse error (1=error)")
        metrics_lines.append("# TYPE fabricgym_exporter_error gauge")
        metrics_lines.append("fabricgym_exporter_error 1")
        metrics_lines.append(f'# fabricgym_exporter_error_detail{{file="{mpath}"}}  "{tb}"')
        return "\n".join(metrics_lines) + "\n"

    metrics_lines.append(
        "# HELP fabricgym_artifacts_found Indicates if any artifact JSON was found (1=yes,0=no)"
    )
    metrics_lines.append("# TYPE fabricgym_artifacts_found gauge")
    metrics_lines.append("fabricgym_artifacts_found 1")

    for key, help_text in METRIC_SPECS:
        val = extract_metric(js, key)
        metrics_lines.append(f"# HELP fabricgym_{key} {help_text}")
        metrics_lines.append(f"# TYPE fabricgym_{key} gauge")
        if val is None:
            # Omit value -> export NaN as per Prometheus conventions (will show as NaN)
            metrics_lines.append(f"fabricgym_{key} NaN")
        else:
            metrics_lines.append(f"fabricgym_{key} {val}")

    # Provide a gauge metric with unix mtime for potential freshness checks
    try:
        mtime = os.path.getmtime(mpath)
        metrics_lines.append(
            "# HELP fabricgym_latest_artifact_mtime_seconds Unix mtime of latest artifact file"
        )
        metrics_lines.append("# TYPE fabricgym_latest_artifact_mtime_seconds gauge")
        metrics_lines.append(f"fabricgym_latest_artifact_mtime_seconds {mtime}")
    except Exception:
        pass

    # Validation duration + schema source (if validation_result.json exists with duration_ms/schema_source)
    try:
        vpath = os.path.join(os.path.dirname(mpath), "validation_result.json")
        duration_val = float("nan")
        schema_source = "UNKNOWN"
        if os.path.isfile(vpath):
            with open(vpath) as vf:
                vjs = json.load(vf)
            d = vjs.get("duration_ms")
            if isinstance(d, (int, float)) and not math.isnan(d) and not math.isinf(d):
                duration_val = float(d)
            schema_source = str(vjs.get("schema_source", "UNKNOWN")).upper()
        metrics_lines.append(
            "# HELP fabricgym_validation_duration_ms Schema validation duration in milliseconds (latest run)"
        )
        metrics_lines.append("# TYPE fabricgym_validation_duration_ms gauge")
        if math.isnan(duration_val):
            metrics_lines.append("fabricgym_validation_duration_ms NaN")
        else:
            metrics_lines.append(f"fabricgym_validation_duration_ms {duration_val}")
        # Emit schema_source as labeled gauge (always exactly one sample with value 1)
        metrics_lines.append(
            "# HELP fabricgym_validation_schema_source Source of loaded manifest schema (CACHED vs FILE vs UNKNOWN)"
        )
        metrics_lines.append("# TYPE fabricgym_validation_schema_source gauge")
        # sanitize label value (Prometheus label rules: match [a-zA-Z_][a-zA-Z0-9_]*; we allow dashes by replacing)
        safe_src = "".join(ch if ch.isalnum() else "_" for ch in schema_source)
        metrics_lines.append(f'fabricgym_validation_schema_source{{source="{safe_src}"}} 1')
    except Exception:
        metrics_lines.append(
            "# HELP fabricgym_validation_duration_ms Schema validation duration in milliseconds (latest run)"
        )
        metrics_lines.append("# TYPE fabricgym_validation_duration_ms gauge")
        metrics_lines.append("fabricgym_validation_duration_ms NaN")
        metrics_lines.append(
            "# HELP fabricgym_validation_schema_source Source of loaded manifest schema (CACHED vs FILE vs UNKNOWN)"
        )
        metrics_lines.append("# TYPE fabricgym_validation_schema_source gauge")
        metrics_lines.append('fabricgym_validation_schema_source{source="UNKNOWN"} 1')

    return "\n".join(metrics_lines) + "\n"


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        body = build_metrics_payload().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    require_results_library()
    require_artifacts_root()
    srv = HTTPServer(("0.0.0.0", PORT), H)
    print(f"fabricgym_exporter listening on :{PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
