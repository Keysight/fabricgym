"""
The results tree on disk (private).

Provides centralized management of experiment result directories and metadata.
Public run reading goes through ``fabricgym.runs`` and the ``fabricgym results``
commands; nothing here is a promise.

Standard library only, apart from one lazy import of the installation to find the
results root when none is given, so the telemetry exporter can mount this
subpackage alone.

Features:
- Flat organization: results/runs/<timestamp>/ (experiment lives in manifest tags)
- Aggregations stored in: results/aggregations/
- Timestamps aligned with local machine clock (YYYY-MM-DDTHH:MM:SS format)
- Metadata tracking (git SHA, timestamps, etc.) in JSON
- Prometheus timestamp recording for time-range queries
- Clean API for creating, reading, and querying results
- Metric aggregation across multiple runs
"""

from .aggregation import RunAggregator
from .manager import ResultManager, ResultRun
from .protection import ProtectionManager
from .query import ResultQuery
from .run_scope import RunScope

__all__ = [
    "ResultManager",
    "ResultRun",
    "ResultQuery",
    "RunAggregator",
    "ProtectionManager",
    "RunScope",
]
