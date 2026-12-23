"""
Prometheus client for querying metrics.

Provides type-safe interface for querying Prometheus metrics,
with support for both instant and range queries.

Replaces: scripts/query_prometheus.py
"""

import http.client
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

import structlog
from pydantic import BaseModel

logger = structlog.get_logger(__name__)

DEFAULT_PROMETHEUS_URL = "http://localhost:9090"

# Prometheus refuses any range query whose window spans more than this many
# steps, with HTTP 400 "exceeded maximum resolution of 11,000 points per
# timeseries. Try decreasing the query resolution (?step=XX)". This is the
# server's own hard limit (`web/api/v1/api.go`), not a tunable of ours — it
# cannot be raised by configuration. Verified against the pinned
# prom/prometheus:v3.5.0: a 120 s window at step=10ms is rejected, 60 s is not.
#
# At the HFT step of 10 ms that cap is 110 seconds of coverage, i.e. shorter
# than nearly every run; `query_range` therefore segments wider windows.
PROMETHEUS_MAX_RESOLUTION_POINTS = 11_000

# One step of headroom under the cap, so a rounding wobble in the seconds
# conversion on the wire can never push a segment over the server's check.
_SEGMENT_STEPS = PROMETHEUS_MAX_RESOLUTION_POINTS - 1

_DURATION_UNIT_MS = {
    "ms": 1,
    "s": 1_000,
    "m": 60_000,
    "h": 3_600_000,
    "d": 86_400_000,
    "w": 604_800_000,
    "y": 31_536_000_000,
}

# Ordered alternation: "ms" must be tried before "m".
_DURATION_TERM = re.compile(r"(\d+)(ms|s|m|h|d|w|y)")


class PrometheusError(Exception):
    """Prometheus query failed."""

    pass


def _step_to_ms(step: str) -> int:
    """Parse a Prometheus step string into whole milliseconds.

    Accepts both forms the HTTP API takes: a duration (``"10ms"``, ``"15s"``,
    ``"1h30m"``) and a bare number of seconds (``"15"``, ``"0.5"``).

    Anything else raises, rather than falling back to a default. The step is
    what sizes the segments in :meth:`PrometheusClient.query_range`; guessing
    a span for a step we cannot read would silently mis-size them and could
    put a segment back over the server's point cap — the exact failure the
    segmentation exists to prevent. A step this cannot parse is also one
    Prometheus would reject, so refusing it here only moves the error earlier
    and makes it clearer.
    """
    text = step.strip()

    # Bare seconds: the API accepts `step=15` as readily as `step=15s`.
    try:
        seconds = float(text)
    except ValueError:
        pass
    else:
        if not math.isfinite(seconds):
            raise PrometheusError(f"Unusable Prometheus step {step!r}: not a finite duration.")
        return int(round(seconds * 1000))

    total_ms = 0
    consumed = 0
    for term in _DURATION_TERM.finditer(text):
        if term.start() != consumed:
            break  # a gap means the tail is not a duration; reject below
        total_ms += int(term.group(1)) * _DURATION_UNIT_MS[term.group(2)]
        consumed = term.end()

    if not text or consumed != len(text):
        raise PrometheusError(
            f"Cannot parse Prometheus step {step!r}: expected a duration such as "
            f"'10ms', '15s' or '1m30s', or a bare number of seconds."
        )
    return total_ms


def _range_segments(start_ms: int, end_ms: int, step: str) -> list[tuple[int, int]]:
    """Split ``[start_ms, end_ms]`` into windows Prometheus will accept.

    Returns a single unchanged ``(start_ms, end_ms)`` when the window already
    fits under :data:`PROMETHEUS_MAX_RESOLUTION_POINTS` — the overwhelmingly
    common case must keep issuing exactly one request.

    Segments are laid out on the original step grid and are contiguous but
    non-overlapping: each one begins one full step after the previous one
    ended. Prometheus evaluates a range query at ``start + i*step`` and is
    inclusive of both ends, so advancing by a step both avoids re-fetching
    the shared boundary sample and keeps every segment's grid identical to
    the grid the unsegmented query would have used. No point is missed and
    none is asked for twice. (The merge in :meth:`PrometheusClient.query_range`
    still de-duplicates by timestamp; that is belt-and-braces, not the plan.)
    """
    step_ms = _step_to_ms(step)
    if step_ms <= 0:
        raise PrometheusError(
            f"Prometheus step must be positive, got {step!r}; a zero or negative "
            f"query resolution has no grid to sample."
        )

    span_ms = _SEGMENT_STEPS * step_ms
    if end_ms - start_ms <= span_ms:
        return [(start_ms, end_ms)]

    segments = []
    segment_start = start_ms
    while segment_start <= end_ms:
        segment_end = min(segment_start + span_ms, end_ms)
        segments.append((segment_start, segment_end))
        segment_start = segment_end + step_ms
    return segments


def _http_error_body(e: urllib.error.HTTPError) -> str:
    """The server's own explanation, when the failure carried an HTTP status.

    ``HTTPError`` is an ``OSError``, so it lands in the transport catch, but
    its ``str()`` is only "HTTP Error 400: Bad Request". The reason lives in
    the JSON body — "exceeded maximum resolution of 11,000 points per
    timeseries", "expanding series: context deadline exceeded" — and without
    reading it the operator is told the connection failed when in fact the
    connection worked and the server said precisely what was wrong.

    Returns "" when there is no body or it cannot be read: a diagnostic
    nicety must never be the thing that breaks the error path.
    """
    try:
        return e.read().decode("utf-8", errors="replace").strip()
    except (OSError, AttributeError, ValueError, http.client.HTTPException):
        # Each of these is reachable while we are already handling an error,
        # and anything escaping here would break the client's "everything
        # leaves as PrometheusError" contract at the worst possible moment.
        # AttributeError: an HTTPError carrying no body at all.
        # ValueError: reading a body whose underlying file is already closed.
        # HTTPException: a truncated body raises `http.client.IncompleteRead`,
        #   which subclasses HTTPException *only* — not OSError, and not
        #   ValueError either, despite several of its siblings doing so.
        return ""


def _unreadable_response(e: Exception) -> PrometheusError:
    """Turn a response-shape failure into the client's one error class.

    Separate from the raising sites so the envelope guard and the per-sample
    guards give the operator the same message: the HTTP call worked, the body
    was JSON, and it still wasn't something this client can read.
    """
    logger.error("prometheus_response_malformed", error=str(e))
    return PrometheusError(
        f"Prometheus returned a response this client cannot read "
        f"({type(e).__name__}: {e}). Expected the standard "
        f"{{'status': ..., 'data': {{'result': [...]}}}} envelope."
    )


class InstantResult(BaseModel):
    """Result from an instant Prometheus query."""

    metric: dict[str, str]
    value: tuple[float, str]  # (timestamp, value)

    @property
    def metric_name(self) -> str:
        return self.metric.get("__name__", "")

    @property
    def timestamp(self) -> float:
        return self.value[0]

    @property
    def numeric_value(self) -> float:
        return float(self.value[1])


class RangeResult(BaseModel):
    """Result from a range Prometheus query."""

    metric: dict[str, str]
    values: list[tuple[float, str]]  # [(timestamp, value), ...]

    @property
    def metric_name(self) -> str:
        return self.metric.get("__name__", "")

    @property
    def timestamps(self) -> list[float]:
        return [v[0] for v in self.values]

    @property
    def numeric_values(self) -> list[float]:
        return [float(v[1]) for v in self.values]

    @property
    def min_value(self) -> float:
        return min(self.numeric_values) if self.values else 0.0

    @property
    def max_value(self) -> float:
        return max(self.numeric_values) if self.values else 0.0

    @property
    def avg_value(self) -> float:
        vals = self.numeric_values
        return sum(vals) / len(vals) if vals else 0.0


class PrometheusClient:
    """
    Client for querying Prometheus metrics.

    Example:
        >>> client = PrometheusClient()
        >>> results = client.query_instant("up")
        >>> for r in results:
        ...     print(f"{r.metric_name}: {r.numeric_value}")

        >>> # Range query
        >>> results = client.query_range(
        ...     "rate(http_requests_total[5m])",
        ...     start_ms=1700000000000,
        ...     end_ms=1700003600000,
        ...     step="15s"
        ... )
    """

    def __init__(self, url: str = DEFAULT_PROMETHEUS_URL, timeout: int = 30):
        """
        Initialize Prometheus client.

        Args:
            url: Prometheus server URL (default: http://localhost:9090)
            timeout: Request timeout in seconds
        """
        self.url = url.rstrip("/")
        self.timeout = timeout

    def query_instant(self, query: str, time_ms: Optional[int] = None) -> list[InstantResult]:
        """
        Execute instant Prometheus query.

        Args:
            query: PromQL query string
            time_ms: Evaluation timestamp in milliseconds (default: now)

        Returns:
            List of InstantResult objects

        Raises:
            PrometheusError: If query fails
        """
        params: dict[str, str | float] = {"query": query}
        if time_ms is not None:
            params["time"] = time_ms / 1000  # Prometheus expects seconds

        url = f"{self.url}/api/v1/query?{urllib.parse.urlencode(params)}"

        logger.debug("prometheus_instant_query", query=query, time_ms=time_ms)

        try:
            results = [
                InstantResult(metric=item["metric"], value=tuple(item["value"]))
                for item in self._fetch_result(url)
            ]
        except (KeyError, TypeError, ValueError) as e:
            raise _unreadable_response(e) from e

        logger.debug("prometheus_instant_result", count=len(results))
        return results

    def query_range(
        self, query: str, start_ms: int, end_ms: int, step: str = "15s"
    ) -> list[RangeResult]:
        """
        Execute range Prometheus query.

        Windows wider than :data:`PROMETHEUS_MAX_RESOLUTION_POINTS` steps are
        split into segments, queried in time order, and merged — see
        :func:`_range_segments` for the layout and :meth:`_merge_segment` for
        the merge. Callers see one ``RangeResult`` per series either way; a
        window that already fits issues exactly one request, unchanged.

        Without this, a run longer than 110 s at the 10 ms HFT step got a 400
        from the server, which the exporter logs and skips per metric — a
        green run with an empty parquet. The same cap bites gnmic's 1 s step
        at about three hours.

        Args:
            query: PromQL query string
            start_ms: Start timestamp in milliseconds
            end_ms: End timestamp in milliseconds
            step: Query resolution step (e.g., "15s", "1m")

        Returns:
            List of RangeResult objects

        Raises:
            PrometheusError: If the step is unreadable, or any query fails
        """
        segments = _range_segments(start_ms, end_ms, step)

        if len(segments) == 1:
            return self._query_range_segment(query, start_ms, end_ms, step)

        logger.debug(
            "prometheus_range_query_segmented",
            query=query,
            start_ms=start_ms,
            end_ms=end_ms,
            step=step,
            segments=len(segments),
        )

        # Keyed by labelset so one series comes back as one RangeResult with
        # its values concatenated, not as N results sharing a labelset —
        # `_metric_frame` builds one DataFrame per result, so the latter would
        # look like duplicate series rather than fail. Insertion-ordered, so
        # the output order is the order series were first seen.
        merged: dict[str, RangeResult] = {}
        for segment_start, segment_end in segments:
            for result in self._query_range_segment(query, segment_start, segment_end, step):
                self._merge_segment(merged, result)

        results = list(merged.values())
        logger.debug("prometheus_range_result", count=len(results))
        return results

    @staticmethod
    def _merge_segment(merged: dict[str, RangeResult], result: RangeResult) -> None:
        """Fold one segment's series into the accumulated result.

        Three cases the segmentation makes real:

        *A series seen for the first time* — including one that starts or
        stops mid-window, because a port can begin or cease reporting partway
        through a run. Segments are not assumed to return the same labelsets.

        *A series already accumulated* — extend it in place.

        *A sample at or before the last one kept* — dropped, and **logged at
        warning**. Range queries are inclusive at both ends, so an overlapping
        segmentation would hand back the shared boundary sample twice. This
        layout does not overlap, so the guard should never fire; it is here so
        a duplicate cannot reach the parquet if that assumption ever stops
        holding. It is counted rather than discarded quietly for the same
        reason the segmentation exists at all: a guard whose whole job is to
        catch a broken assumption must not turn that break into silent data
        loss. If this ever warns, the layout or the ordering guarantee below
        has changed and the merge needs revisiting.

        Comparing against the last kept timestamp rather than a set of every
        timestamp seen keeps the merge O(1) in memory per series — at 10 ms
        over an hour that set would be 360,000 floats per series, times
        hundreds of series.

        Sound because Prometheus returns a matrix series in ascending
        timestamp order, and segments are queried in ascending time order, so
        the concatenation is already in time order.
        """
        key = json.dumps(result.metric, sort_keys=True)
        existing = merged.get(key)
        if existing is None:
            merged[key] = result
            return
        if not existing.values:
            existing.values.extend(result.values)
            return

        last_ts = existing.values[-1][0]
        kept = [value for value in result.values if value[0] > last_ts]
        dropped = len(result.values) - len(kept)
        if dropped:
            logger.warning(
                "prometheus_segment_samples_dropped",
                metric=result.metric.get("__name__", ""),
                dropped=dropped,
                last_kept_timestamp=last_ts,
            )
        existing.values.extend(kept)

    def _query_range_segment(
        self, query: str, start_ms: int, end_ms: int, step: str
    ) -> list[RangeResult]:
        """One `query_range` request — the whole query, or one segment of it."""
        params = {"query": query, "start": start_ms / 1000, "end": end_ms / 1000, "step": step}

        url = f"{self.url}/api/v1/query_range?{urllib.parse.urlencode(params)}"

        logger.debug(
            "prometheus_range_query", query=query, start_ms=start_ms, end_ms=end_ms, step=step
        )

        try:
            results = [
                RangeResult(metric=item["metric"], values=[tuple(v) for v in item["values"]])
                for item in self._fetch_result(url)
            ]
        except (KeyError, TypeError, ValueError) as e:
            raise _unreadable_response(e) from e

        logger.debug("prometheus_range_result", count=len(results))
        return results

    def scrape_intervals(self) -> dict[str, str]:
        """Each active scrape job's interval as Prometheus reports it, e.g. ``{"gnmic": "1s"}``.

        Read from ``/api/v1/targets``, so it reflects the configuration
        Prometheus has actually loaded, not the file on disk. A job with
        several targets reports the interval of its first one.

        Raises:
            PrometheusError: Prometheus is unreachable or the response is not
                the documented envelope.
        """
        data = self._fetch_data(f"{self.url}/api/v1/targets?state=active")
        intervals: dict[str, str] = {}
        try:
            for target in data["activeTargets"]:
                job = target["labels"]["job"]
                intervals.setdefault(job, str(target["scrapeInterval"]))
        except (KeyError, TypeError) as e:
            raise _unreadable_response(e) from e
        return intervals

    def _fetch_result(self, url: str) -> list:
        """GET a query endpoint and return the envelope's ``data.result`` list."""
        data = self._fetch_data(url)
        try:
            return list(data["result"])
        except (KeyError, TypeError, AttributeError) as e:
            raise _unreadable_response(e) from e

    def _fetch_data(self, url: str) -> dict:
        """GET an API endpoint and return the envelope's ``data`` member.

        Shared by every endpoint this client reads so they cannot drift, and so the
        client's failure contract holds in one place: **everything this client
        can fail with leaves as PrometheusError.** Callers depend on that.
        ``verification.newest_sample_age_seconds`` catches PrometheusError and
        reports "no data", which the gnmic and HFT pre-flight gates turn into
        a clear operator-facing message; anything escaping unwrapped is
        instead a raw traceback partway through a run.

        Two failures used to escape:

        *A body-read timeout.* The transport catch is ``OSError``, not
        ``urllib.error.URLError``. URLError is itself an OSError subclass, so
        this only widens the net — and the case it adds is the one that
        matters: a read that expires after the connection succeeded raises a
        bare ``TimeoutError``, which is an OSError but *not* a URLError.

        *A 200 that isn't the documented envelope* — a captive portal or proxy
        error page, a truncated body, a future API change. Indexing
        ``status`` / ``data`` / ``result`` on it raises KeyError, or TypeError
        when a member has the wrong type (``data`` as a list indexed by a
        string). Per-sample access is guarded by the callers, which know the
        shape they need.
        """
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as e:
            # Must precede the OSError catch: HTTPError is an OSError, and
            # "Failed to connect" is a lie when the server answered.
            body = _http_error_body(e)
            logger.error("prometheus_http_error", status=e.code, error=str(e), body=body)
            raise PrometheusError(
                f"Prometheus rejected the query ({e})" + (f": {body}" if body else "")
            ) from e
        except OSError as e:
            logger.error("prometheus_query_failed", error=str(e))
            raise PrometheusError(f"Failed to connect to Prometheus: {e}") from e
        except json.JSONDecodeError as e:
            logger.error("prometheus_json_parse_failed", error=str(e))
            raise PrometheusError(f"Failed to parse Prometheus response: {e}") from e

        try:
            if payload["status"] != "success":
                raise PrometheusError(f"Query failed: {payload.get('error', 'unknown error')}")
            data = payload["data"]
        except (KeyError, TypeError, AttributeError) as e:
            raise _unreadable_response(e) from e
        if not isinstance(data, dict):
            raise _unreadable_response(TypeError(f"data is {type(data).__name__}, not an object"))
        return data

    def is_available(self) -> bool:
        """
        Check if Prometheus is reachable.

        Returns:
            True if Prometheus responds to queries
        """
        try:
            self.query_instant("up")
            return True
        except PrometheusError:
            return False


# Padding on each side of the workload's timed window when exporting a run.
RUN_WINDOW_BUFFER_MS = 30_000


def get_run_timerange(run_path: Optional[Path] = None) -> tuple[int, int, int]:
    """
    Get time range for a run.

    Args:
        run_path: Specific run path (default: latest run)

    Returns:
        Tuple of (start_ms, end_ms, mid_ms)

    Raises:
        ValueError: If run not found or no timestamp
    """
    from fabricgym._results import ResultManager, ResultRun

    if run_path:
        # Read the run directory where it is. Looking its name up in the
        # default results root fails for a caller with its own root (an
        # embedding suite passing results_root to trials.run).
        if not run_path.is_dir():
            raise ValueError(f"Failed to load run from: {run_path}")
        run = ResultRun(run_path)
        run.load_metadata()
    else:
        latest = ResultManager().get_latest_run()
        if not latest:
            raise ValueError("No runs found")
        run = latest

    # Try to get precise workload timing from manifest
    manifest_path = run.path / "manifest.json"
    if manifest_path.exists():
        with open(manifest_path) as f:
            manifest = json.load(f)

        # Try multiple manifest locations for start/end times
        start_time = manifest.get("start_time")
        end_time = manifest.get("end_time")

        if not start_time or not end_time:
            # Try timing section (v3 manifest format)
            timing = manifest.get("timing", {})
            start_time = start_time or timing.get("start_time")
            end_time = end_time or timing.get("end_time")

        if not start_time or not end_time:
            # Try Ansible format (old): workload.execution.start_time
            workload_execution = manifest.get("workload", {}).get("execution", {})
            start_time = start_time or workload_execution.get("start_time")
            end_time = end_time or workload_execution.get("end_time")
    else:
        start_time = None
        end_time = None

    if start_time and end_time:
        # Use precise workload timing with 30s buffer
        start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))

        start_ms = int(start_dt.timestamp() * 1000) - RUN_WINDOW_BUFFER_MS
        end_ms = int(end_dt.timestamp() * 1000) + RUN_WINDOW_BUFFER_MS
    else:
        # Fallback: use timestamp + 10 minute window
        ts = run.metadata.get("timestamp_local", "")
        if not ts:
            raise ValueError(f"No timestamp in run metadata: {run.path}")

        # Normalize filesystem-safe timestamps (2026-02-26T22-07-15 → 2026-02-26T22:07:15)
        if "T" in ts:
            date_part, time_part = ts.split("T", 1)
            time_part = time_part.replace("-", ":", 2)
            ts = f"{date_part}T{time_part}"

        dt = datetime.fromisoformat(ts.split("+")[0])
        start_ms = int(dt.timestamp() * 1000)
        end_ms = start_ms + 600000  # 10 minutes

    mid_ms = (start_ms + end_ms) // 2

    return start_ms, end_ms, mid_ms
