"""Diagnosis helpers for the gnmi telemetry source.

Used by the managed and the attached gnmi source alike (`GnmiReadings`);
parameterized by prometheus_url and container name instead of reading
settings / hardcoding "fabricgym-gnmic".
"""

import re
import subprocess

import structlog

logger = structlog.get_logger(__name__)

# Data families only. gnmic_* operational self-metrics are deliberately
# excluded: they stay fresh as long as Prometheus scrapes the container,
# even when every DUT subscription is dead, so they must not satisfy a
# "data is flowing" gate.
DATA_SERIES_REGEX = "gnmi_interface_.*|fabricgym_iface_.*|fabricgym_pfc_.*|fabricgym_queue_.*"


def newest_sample_age_seconds(prometheus_url: str) -> float | None:
    """Age of the newest data-family sample, or None when no series match.

    Uses timestamp() rather than presence because Prometheus answers
    instant queries with samples up to the ~5-minute staleness window —
    a collector that died 3 minutes ago still "has data" by count().

    The label_replace() wrapper is load-bearing: timestamp() drops
    __name__ from its result, so a multi-name regex selector collapses
    sibling metrics with identical labels (in_octets vs out_octets on
    the same interface) into duplicate labelsets and Prometheus rejects
    the whole query with "vector cannot contain metrics with the same
    labelset". Copying __name__ into a regular label first keeps every
    series distinct. (Found live on the first attached-mode run — fakes
    in the unit tests can't catch PromQL evaluation semantics.)
    """
    from fabricgym._infrastructure.telemetry import prometheus as _prom

    client = _prom.PrometheusClient(url=prometheus_url)
    query = (
        "time() - max(timestamp(label_replace("
        f'{{__name__=~"{DATA_SERIES_REGEX}"}}, "mname", "$1", "__name__", "(.*)")))'
    )
    try:
        results = client.query_instant(query)
    except _prom.PrometheusError as e:
        logger.debug("newest_sample_age_query_failed", error=str(e))
        return None
    if not results:
        return None
    try:
        return float(results[0].value[1])
    except (ValueError, IndexError, TypeError):
        return None


def diagnose_telemetry(prometheus_url: str) -> str:
    """Explain why the gnmi source's nodes have no fresh data.

    The strict preflight only matches the canonical metric names
    (`fabricgym_iface_*`, `gnmi_interface_*`, `fabricgym_pfc_*`,
    `fabricgym_queue_*`). Two very different root causes both surface as
    "no data": gnmic isn't producing series at all (TLS error,
    subscription failure, Prometheus scrape broken), versus gnmic IS
    producing series under raw schema names because a rename processor
    is no-op'ing (e.g. value-key regex doesn't match this SONiC build's
    YANG path).

    Queries Prometheus for any series carrying gnmic's signature
    ``subscription_name`` label and reports the count plus a few
    sample ``__name__`` values, so the operator can tell which
    category they're in.
    """
    from fabricgym._infrastructure.telemetry import prometheus as _prom

    client = _prom.PrometheusClient(url=prometheus_url)

    try:
        count_results = client.query_instant('count({subscription_name=~".+"})')
    except _prom.PrometheusError as e:
        return f"could not query Prometheus for diagnostic: {e}"

    count = 0
    if count_results:
        try:
            count = int(float(count_results[0].value[1]))
        except (ValueError, IndexError, TypeError):
            count = 0

    if count == 0:
        return (
            "Prometheus has no gnmic-emitted series at all — check the "
            "gnmic logs below for subscription/TLS errors."
        )

    # Pull up to 5 distinct metric names so the operator can compare
    # what gnmic *is* producing against what the strict preflight expects.
    sample_names: list[str] = []
    try:
        sample_results = client.query_instant(
            'topk(5, count by (__name__) ({subscription_name=~".+"}))'
        )
        for r in sample_results:
            name = r.metric.get("__name__", "")
            if name and name not in sample_names:
                sample_names.append(name)
    except _prom.PrometheusError:
        pass

    data_series_pattern = re.compile(f"^(?:{DATA_SERIES_REGEX})$")
    if any(data_series_pattern.match(name) for name in sample_names):
        # Names already match the canonical schema, so the preflight gate
        # failed on freshness rather than naming — report the observed age.
        age = newest_sample_age_seconds(prometheus_url)
        age_note = f"{age:.0f}s" if age is not None else "unknown"
        return (
            f"Prometheus has {count} gnmic-emitted series matching the "
            f"canonical names, but the newest sample is {age_note} old — "
            "the samples may simply be stale. A DUT reboot reassigns SAI "
            "OIDs, leaving the collector subscribed to dead ones; "
            "regenerate the collector config (attached mode: "
            "GnmicAdapter.refresh())."
        )

    sample_block = "\n  ".join(sample_names) if sample_names else "(no sample names available)"
    return (
        f"Prometheus has {count} gnmic-emitted series, but none match the "
        "strict preflight regex. Likely a rename-pipeline mismatch — "
        "the switch is emitting under raw schema names rather than the "
        "canonical fabricgym_* / gnmi_interface_* names. If names DO match, "
        "the samples may simply be stale — a DUT reboot reassigns SAI OIDs, "
        "leaving the collector subscribed to dead ones; regenerate the "
        "collector config (attached mode: GnmicAdapter.refresh()).\n"
        f"Sample of raw names actually present:\n  {sample_block}"
    )


def recent_gnmic_logs(container_name: str, lines: int = 30) -> str:
    """Return the tail of the gnmic container's logs for diagnostic
    messages. Falls back to a placeholder when docker is unreachable
    so callers can still raise their primary error.

    ``lines`` bounds the *physical* line count of the returned string,
    not the docker log-entry count. gnmic emits its full subscribe
    request body as a single log entry containing thousands of embedded
    newlines; without this trim the pre-flight error message becomes
    unreadable. The actual failure ("retry in 10s. err=rpc error...")
    always shows up in the tail because subscription errors come *after*
    the request was logged."""
    try:
        # Fetch a larger window than `lines` so we still have useful
        # content after splitting embedded newlines apart.
        result = subprocess.run(
            ["docker", "logs", "--tail", str(max(lines * 4, 100)), container_name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as e:
        return f"(could not fetch {container_name} logs: {e})"

    # gnmic writes to stderr; some images also flush to stdout.
    combined = (result.stderr or "") + (result.stdout or "")
    if not combined.strip():
        return f"(no recent {container_name} logs)"

    # Cap individual lines — gnmic emits the full Prometheus output config
    # (with every event-processor name) as one ~100KB log line, which
    # Rich's terminal-width wrap turns into hundreds of visual rows and
    # buries the actual failure.
    max_line_chars = 500
    suffix = " …[truncated]"
    budget = max_line_chars - len(suffix)
    truncated = [
        line if len(line) <= max_line_chars else line[:budget] + suffix
        for line in combined.splitlines()[-lines:]
    ]
    return "\n".join(truncated)
