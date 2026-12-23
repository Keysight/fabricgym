"""Telemetry sessions and collector configuration (harness embedders).

Canonical import style: ``from fabricgym import telemetry``.

Two kinds of telemetry, from two directions:

- **Switch counters, collected while a run happens.**
  [`TelemetrySession`][fabricgym.telemetry.TelemetrySession] wraps a run:
  it checks the stack, starts collection from every node for each
  telemetry source the node declares, proves each node's data is fresh and
  tears down on every exit. The stack is
  either one FabricGym starts itself or one already provisioned;
  [`CollectorSettings`][fabricgym.telemetry.CollectorSettings] chooses which, and
  [`TelemetryConfig`][fabricgym.telemetry.TelemetryConfig] is a run's
  telemetry configuration.
  [`build_gnmic_config`][fabricgym.telemetry.build_gnmic_config] returns
  the collector config without starting anything. A missing stack raises
  [`TelemetryUnavailableError`][fabricgym.telemetry.TelemetryUnavailableError],
  which a caller may treat as a skip;
  [`TelemetryError`][fabricgym.telemetry.TelemetryError] is a collection
  that failed. Each NOS definition says how its switches are collected from
  with a [`GnmiProfile`][fabricgym.telemetry.GnmiProfile]; a profile with
  its own config builder receives a
  [`GnmiBuildContext`][fabricgym.telemetry.GnmiBuildContext]. The profile
  maps the NOS's counters onto core's metric vocabulary,
  [`METRIC_NAMES`][fabricgym.telemetry.METRIC_NAMES], the only names reports
  read.
- **OpenTelemetry, read back from a finished run.** A run with OTLP
  collection keeps its metrics, logs and spans as tables in the run
  directory. [`read_otel_table`][fabricgym.telemetry.read_otel_table]
  loads one, [`attribute_columns`][fabricgym.telemetry.attribute_columns]
  lifts attributes out of its map columns, and
  [`otel_sql_session`][fabricgym.telemetry.otel_sql_session] queries
  several runs at once with SQL. While the run is live, a workload reaches
  its collector through [`OtelRun`][fabricgym.telemetry.OtelRun].
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_EXPORTS: ExportMap = {
    "TelemetryConfig": "fabricgym._domain.telemetry",
    "CollectorSettings": "fabricgym._config.settings",
    "TelemetryError": "fabricgym._application.exceptions",
    "TelemetrySession": "fabricgym._application.telemetry_session",
    "TelemetryUnavailableError": "fabricgym._application.telemetry_session",
    "GnmicCollectorConfig": "fabricgym._infrastructure.telemetry.gnmic_models",
    "GnmicSubscription": "fabricgym._infrastructure.telemetry.gnmic_models",
    "GnmicTarget": "fabricgym._infrastructure.telemetry.gnmic_models",
    "build_gnmic_config": "fabricgym._infrastructure.telemetry.gnmic",
    "GnmiBuildContext": "fabricgym._infrastructure.telemetry.gnmi_profile",
    "GnmiProfile": "fabricgym._infrastructure.telemetry.gnmi_profile",
    "METRIC_NAMES": "fabricgym._domain.telemetry_metrics",
    "OtelDatapoint": "fabricgym._domain.otel",
    "OtelRun": "fabricgym._domain.otel",
    "attribute_columns": "fabricgym._infrastructure.telemetry.otel.reader",
    "read_otel_table": "fabricgym._infrastructure.telemetry.otel.reader",
    "otel_sql_session": "fabricgym._infrastructure.telemetry.otel.sql",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._application.exceptions import TelemetryError  # noqa: F401
    from fabricgym._application.telemetry_session import (  # noqa: F401
        TelemetrySession,
        TelemetryUnavailableError,
    )
    from fabricgym._config.settings import CollectorSettings  # noqa: F401
    from fabricgym._domain.otel import OtelDatapoint, OtelRun  # noqa: F401
    from fabricgym._domain.telemetry import TelemetryConfig  # noqa: F401
    from fabricgym._domain.telemetry_metrics import METRIC_NAMES  # noqa: F401
    from fabricgym._infrastructure.telemetry.gnmi_profile import (  # noqa: F401
        GnmiBuildContext,
        GnmiProfile,
    )
    from fabricgym._infrastructure.telemetry.gnmic import build_gnmic_config  # noqa: F401
    from fabricgym._infrastructure.telemetry.gnmic_models import (  # noqa: F401
        GnmicCollectorConfig,
        GnmicSubscription,
        GnmicTarget,
    )
    from fabricgym._infrastructure.telemetry.otel.reader import (  # noqa: F401
        attribute_columns,
        read_otel_table,
    )
    from fabricgym._infrastructure.telemetry.otel.sql import otel_sql_session  # noqa: F401
