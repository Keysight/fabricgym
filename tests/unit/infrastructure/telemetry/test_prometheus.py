"""Tests for Prometheus client."""

import http.client
import io
import json
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.error import URLError

import pytest
import structlog.testing

from fabricgym._infrastructure.telemetry.prometheus import (
    DEFAULT_PROMETHEUS_URL,
    PROMETHEUS_MAX_RESOLUTION_POINTS,
    InstantResult,
    PrometheusClient,
    PrometheusError,
    RangeResult,
    _step_to_ms,
)


class TestInstantResult:
    """Tests for InstantResult model."""

    def test_instant_result_properties(self):
        """Test InstantResult property accessors."""
        result = InstantResult(
            metric={"__name__": "up", "job": "prometheus"}, value=(1700000000.0, "1")
        )

        assert result.metric_name == "up"
        assert result.timestamp == 1700000000.0
        assert result.numeric_value == 1.0

    def test_instant_result_missing_name(self):
        """Test InstantResult with missing metric name."""
        result = InstantResult(metric={"job": "prometheus"}, value=(1700000000.0, "42"))

        assert result.metric_name == ""
        assert result.numeric_value == 42.0


class TestRangeResult:
    """Tests for RangeResult model."""

    def test_range_result_properties(self):
        """Test RangeResult property accessors."""
        result = RangeResult(
            metric={"__name__": "http_requests_total", "method": "GET"},
            values=[
                (1700000000.0, "10"),
                (1700000015.0, "20"),
                (1700000030.0, "15"),
            ],
        )

        assert result.metric_name == "http_requests_total"
        assert result.timestamps == [1700000000.0, 1700000015.0, 1700000030.0]
        assert result.numeric_values == [10.0, 20.0, 15.0]
        assert result.min_value == 10.0
        assert result.max_value == 20.0
        assert result.avg_value == 15.0

    def test_range_result_empty_values(self):
        """Test RangeResult with empty values."""
        result = RangeResult(metric={"__name__": "empty_metric"}, values=[])

        assert result.min_value == 0.0
        assert result.max_value == 0.0
        assert result.avg_value == 0.0


class TestPrometheusClient:
    """Tests for PrometheusClient."""

    def test_client_default_url(self):
        """Test client uses default URL."""
        client = PrometheusClient()
        assert client.url == DEFAULT_PROMETHEUS_URL

    def test_client_custom_url(self):
        """Test client with custom URL."""
        client = PrometheusClient(url="http://custom:9090/")
        assert client.url == "http://custom:9090"  # Trailing slash removed

    @patch("urllib.request.urlopen")
    def test_query_instant_success(self, mock_urlopen):
        """Test successful instant query."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"__name__": "up", "job": "prometheus"},
                            "value": [1700000000.0, "1"],
                        }
                    ],
                },
            }
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        results = client.query_instant("up")

        assert len(results) == 1
        assert results[0].metric_name == "up"
        assert results[0].numeric_value == 1.0

    @patch("urllib.request.urlopen")
    def test_query_instant_with_time(self, mock_urlopen):
        """Test instant query with specific timestamp."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {"status": "success", "data": {"resultType": "vector", "result": []}}
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        client.query_instant("up", time_ms=1700000000000)

        # Verify URL contains time parameter
        call_url = mock_urlopen.call_args[0][0]
        assert "time=1700000000" in call_url

    @patch("urllib.request.urlopen")
    def test_query_instant_failure(self, mock_urlopen):
        """Test instant query with Prometheus error."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {"status": "error", "error": "invalid query"}
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        with pytest.raises(PrometheusError, match="invalid query"):
            client.query_instant("bad{query")

    @patch("urllib.request.urlopen")
    def test_query_instant_connection_error(self, mock_urlopen):
        """Test instant query with connection error."""
        mock_urlopen.side_effect = URLError("Connection refused")

        client = PrometheusClient()
        with pytest.raises(PrometheusError, match="Failed to connect"):
            client.query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_range_success(self, mock_urlopen):
        """Test successful range query."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [
                        {
                            "metric": {"__name__": "http_requests_total"},
                            "values": [
                                [1700000000.0, "100"],
                                [1700000015.0, "150"],
                                [1700000030.0, "200"],
                            ],
                        }
                    ],
                },
            }
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        results = client.query_range(
            "http_requests_total", start_ms=1700000000000, end_ms=1700000030000, step="15s"
        )

        assert len(results) == 1
        assert results[0].metric_name == "http_requests_total"
        assert len(results[0].values) == 3
        assert results[0].min_value == 100.0
        assert results[0].max_value == 200.0

    @patch("urllib.request.urlopen")
    def test_query_range_multiple_series(self, mock_urlopen):
        """Test range query with multiple time series."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [
                        {
                            "metric": {"__name__": "cpu", "host": "host1"},
                            "values": [[1700000000.0, "50"]],
                        },
                        {
                            "metric": {"__name__": "cpu", "host": "host2"},
                            "values": [[1700000000.0, "75"]],
                        },
                    ],
                },
            }
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        results = client.query_range("cpu", start_ms=1700000000000, end_ms=1700000030000)

        assert len(results) == 2
        assert results[0].metric["host"] == "host1"
        assert results[1].metric["host"] == "host2"

    @patch("urllib.request.urlopen")
    def test_is_available_true(self, mock_urlopen):
        """Test is_available returns True when Prometheus responds."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {"status": "success", "data": {"resultType": "vector", "result": []}}
        ).encode()
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_response

        client = PrometheusClient()
        assert client.is_available() is True

    @patch("urllib.request.urlopen")
    def test_is_available_false(self, mock_urlopen):
        """Test is_available returns False when Prometheus is down."""
        mock_urlopen.side_effect = URLError("Connection refused")

        client = PrometheusClient()
        assert client.is_available() is False


class TestPrometheusQueryErrorHandling:
    """Test error handling in Prometheus client queries."""

    @patch("urllib.request.urlopen")
    def test_query_instant_connection_error(self, mock_urlopen):
        """Test that URLError in query_instant is wrapped in PrometheusError."""
        import urllib.error

        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        client = PrometheusClient("http://localhost:9090")

        with pytest.raises(PrometheusError) as exc_info:
            client.query_instant("up")

        assert "Failed to connect to Prometheus" in str(exc_info.value)

    @patch("urllib.request.urlopen")
    def test_query_instant_json_decode_error(self, mock_urlopen):
        """Test that JSONDecodeError in query_instant is wrapped in PrometheusError."""
        mock_response = MagicMock()
        mock_response.read.return_value = b"not valid json {"
        mock_urlopen.return_value.__enter__.return_value = mock_response

        client = PrometheusClient("http://localhost:9090")

        with pytest.raises(PrometheusError) as exc_info:
            client.query_instant("up")

        assert "Failed to parse Prometheus response" in str(exc_info.value)

    @patch("urllib.request.urlopen")
    def test_query_range_connection_error(self, mock_urlopen):
        """Test that URLError in query_range is wrapped in PrometheusError."""
        import urllib.error

        mock_urlopen.side_effect = urllib.error.URLError("Network unreachable")

        client = PrometheusClient("http://localhost:9090")

        with pytest.raises(PrometheusError) as exc_info:
            client.query_range("up", start_ms=1700000000000, end_ms=1700001000000)

        assert "Failed to connect to Prometheus" in str(exc_info.value)

    @patch("urllib.request.urlopen")
    def test_query_range_json_decode_error(self, mock_urlopen):
        """Test that JSONDecodeError in query_range is wrapped in PrometheusError."""
        mock_response = MagicMock()
        mock_response.read.return_value = b"[broken json"
        mock_urlopen.return_value.__enter__.return_value = mock_response

        client = PrometheusClient("http://localhost:9090")

        with pytest.raises(PrometheusError) as exc_info:
            client.query_range("up", start_ms=1700000000000, end_ms=1700001000000)

        assert "Failed to parse Prometheus response" in str(exc_info.value)

    @patch("urllib.request.urlopen")
    def test_query_range_error_status(self, mock_urlopen):
        """Test that Prometheus error status raises PrometheusError."""
        # Response with status="error"
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps(
            {"status": "error", "error": "invalid query syntax", "errorType": "bad_data"}
        ).encode()
        mock_urlopen.return_value.__enter__.return_value = mock_response

        client = PrometheusClient("http://localhost:9090")

        with pytest.raises(PrometheusError) as exc_info:
            client.query_range("invalid[query", start_ms=1700000000000, end_ms=1700001000000)

        assert "Query failed" in str(exc_info.value)
        assert "invalid query syntax" in str(exc_info.value)


class TestPrometheusClientFailureModesAreAllPrometheusError:
    """Every way this client can fail must leave as PrometheusError.

    Callers depend on that single class: `verification.newest_sample_age_seconds`
    catches it and reports "no data", which the gnmic and HFT gates turn into a
    clear operator-facing message. Anything escaping unwrapped becomes a raw
    traceback in the middle of a run instead.

    The two escapes these tests pin are a body-read timeout (`TimeoutError` is
    an `OSError` but *not* a `URLError`) and a 200 whose JSON is not the
    documented envelope (`KeyError` / `TypeError`). Both are patched at the
    `urlopen` boundary so the client's real handling runs.
    """

    def _responds(self, mock_urlopen, payload):
        response = MagicMock()
        response.read.return_value = json.dumps(payload).encode()
        mock_urlopen.return_value.__enter__.return_value = response

    def _times_out_on_read(self, mock_urlopen):
        """Body-read timeout: the connection was made, the read expired."""
        response = MagicMock()
        response.read.side_effect = TimeoutError("The read operation timed out")
        mock_urlopen.return_value.__enter__.return_value = response

    @patch("urllib.request.urlopen")
    def test_query_instant_read_timeout(self, mock_urlopen):
        self._times_out_on_read(mock_urlopen)

        with pytest.raises(PrometheusError, match="Failed to connect to Prometheus"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_range_read_timeout(self, mock_urlopen):
        self._times_out_on_read(mock_urlopen)

        with pytest.raises(PrometheusError, match="Failed to connect to Prometheus"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700001000000
            )

    @patch("urllib.request.urlopen")
    def test_query_instant_connect_timeout(self, mock_urlopen):
        """The same catch has to cover a timeout raised by urlopen itself."""
        mock_urlopen.side_effect = TimeoutError("timed out")

        with pytest.raises(PrometheusError, match="Failed to connect to Prometheus"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_instant_200_without_status(self, mock_urlopen):
        self._responds(mock_urlopen, {"data": {"result": []}})

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_instant_200_without_result(self, mock_urlopen):
        self._responds(mock_urlopen, {"status": "success", "data": {}})

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_instant_200_with_wrong_shaped_data(self, mock_urlopen):
        """`data` as a list indexes with a string -> TypeError, not KeyError."""
        self._responds(mock_urlopen, {"status": "success", "data": []})

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_instant_200_with_unreadable_sample(self, mock_urlopen):
        """The envelope is fine; an individual sample is missing `value`."""
        self._responds(
            mock_urlopen, {"status": "success", "data": {"result": [{"metric": {"job": "x"}}]}}
        )

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_query_range_200_without_status(self, mock_urlopen):
        self._responds(mock_urlopen, {"data": {"result": []}})

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700001000000
            )

    @patch("urllib.request.urlopen")
    def test_query_range_200_without_result(self, mock_urlopen):
        self._responds(mock_urlopen, {"status": "success", "data": {}})

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700001000000
            )

    @patch("urllib.request.urlopen")
    def test_query_range_200_with_unreadable_series(self, mock_urlopen):
        self._responds(
            mock_urlopen, {"status": "success", "data": {"result": [{"metric": {"job": "x"}}]}}
        )

        with pytest.raises(PrometheusError, match="cannot read"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700001000000
            )

    @patch("urllib.request.urlopen")
    def test_is_available_is_false_on_a_read_timeout(self, mock_urlopen):
        """The payoff: a slow Prometheus is now an answer, not a traceback."""
        self._times_out_on_read(mock_urlopen)

        assert PrometheusClient("http://localhost:9090").is_available() is False

    @patch("urllib.request.urlopen")
    def test_http_error_carries_the_server_s_explanation(self, mock_urlopen):
        """An HTTPError's str() is just "HTTP Error 400: Bad Request".

        The reason lives in the body. Without reading it the operator is told
        the connection failed, when in fact the server connected and said
        exactly what was wrong.
        """
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://localhost:9090/api/v1/query_range",
            code=400,
            msg="Bad Request",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(
                json.dumps(
                    {
                        "status": "error",
                        "errorType": "bad_data",
                        "error": (
                            "exceeded maximum resolution of 11,000 points per "
                            "timeseries. Try decreasing the query resolution (?step=XX)"
                        ),
                    }
                ).encode()
            ),
        )

        with pytest.raises(PrometheusError) as exc_info:
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700001000000
            )

        assert "exceeded maximum resolution" in str(exc_info.value)
        assert "400" in str(exc_info.value)

    @patch("urllib.request.urlopen")
    def test_http_error_with_an_unreadable_body_still_raises_cleanly(self, mock_urlopen):
        """Reading the body must never be the thing that breaks the error path."""

        class Unreadable(io.BytesIO):
            def read(self, *args, **kwargs):
                raise OSError("socket closed")

        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://localhost:9090/api/v1/query",
            code=503,
            msg="Service Unavailable",
            hdrs=None,  # type: ignore[arg-type]
            fp=Unreadable(),
        )

        with pytest.raises(PrometheusError, match="503"):
            PrometheusClient("http://localhost:9090").query_instant("up")

    @patch("urllib.request.urlopen")
    def test_http_error_with_a_truncated_body_still_raises_cleanly(self, mock_urlopen):
        """`IncompleteRead` is an HTTPException/ValueError, *not* an OSError.

        A body that stops early must not escape while we are already handling
        an error — that would break the one contract this class exists for.
        """

        class Truncated(io.BytesIO):
            def read(self, *args, **kwargs):
                raise http.client.IncompleteRead(b"{partial")

        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://localhost:9090/api/v1/query",
            code=500,
            msg="Internal Server Error",
            hdrs=None,  # type: ignore[arg-type]
            fp=Truncated(),
        )

        with pytest.raises(PrometheusError, match="500"):
            PrometheusClient("http://localhost:9090").query_instant("up")


def _matrix(*series: tuple[dict[str, str], list[tuple[float, str]]]) -> dict:
    """Build a `query_range` success envelope from (labels, values) pairs."""
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": labels, "values": [[ts, value] for ts, value in values]}
                for labels, values in series
            ],
        },
    }


class TestRangeQueryChunking:
    """A window wider than Prometheus's point cap must still come back whole.

    Prometheus refuses any range query spanning more than 11,000 steps
    ("exceeded maximum resolution of 11,000 points per timeseries"). At the
    HFT step of 10 ms that is 110 seconds — shorter than almost every run.
    The client splits such a window into segments and merges the responses,
    so callers see one `RangeResult` per series exactly as they always have.

    Patched at the `urlopen` boundary so the real segmentation and merge run.
    """

    def _serves(self, mock_urlopen, payloads: list[dict]) -> None:
        """Serve one JSON payload per urlopen call, in order."""
        contexts = []
        for payload in payloads:
            response = MagicMock()
            response.read.return_value = json.dumps(payload).encode()
            context = MagicMock()
            context.__enter__.return_value = response
            context.__exit__.return_value = False
            contexts.append(context)
        mock_urlopen.side_effect = contexts

    def _requested_windows(self, mock_urlopen) -> list[tuple[float, float, str]]:
        """The (start, end, step) actually asked of the server, per call."""
        windows = []
        for call in mock_urlopen.call_args_list:
            params = urllib.parse.parse_qs(urllib.parse.urlparse(call[0][0]).query)
            windows.append((float(params["start"][0]), float(params["end"][0]), params["step"][0]))
        return windows

    @patch("urllib.request.urlopen")
    def test_under_cap_window_issues_exactly_one_request(self, mock_urlopen):
        """The common case must be untouched: one call, one unchanged result."""
        self._serves(
            mock_urlopen,
            [_matrix(({"__name__": "cpu", "host": "a"}, [(1700000000.0, "1")]))],
        )

        results = PrometheusClient("http://localhost:9090").query_range(
            "cpu", start_ms=1700000000000, end_ms=1700000060000, step="10ms"
        )

        assert mock_urlopen.call_count == 1
        assert self._requested_windows(mock_urlopen) == [(1700000000.0, 1700000060.0, "10ms")]
        assert len(results) == 1
        assert results[0].values == [(1700000000.0, "1")]

    @patch("urllib.request.urlopen")
    def test_over_cap_window_is_split_into_contiguous_segments(self, mock_urlopen):
        """A 5-minute window at 10 ms is 30,000 points — nearly 3x the cap."""
        series = {"__name__": "sai_counter", "node": "leaf-a"}
        self._serves(
            mock_urlopen,
            [
                _matrix((series, [(1700000000.0, "1")])),
                _matrix((series, [(1700000110.0, "2")])),
                _matrix((series, [(1700000220.0, "3")])),
            ],
        )

        results = PrometheusClient("http://localhost:9090").query_range(
            "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
        )

        windows = self._requested_windows(mock_urlopen)
        assert windows == [
            (1700000000.0, 1700000109.99, "10ms"),
            (1700000110.0, 1700000219.99, "10ms"),
            (1700000220.0, 1700000300.0, "10ms"),
        ]
        # Segments are contiguous on the step grid: no gap, no overlap.
        for (_, previous_end, _), (next_start, _, _) in zip(windows, windows[1:], strict=False):
            assert round(next_start - previous_end, 6) == 0.01

        # One series in, one series out — not three RangeResults sharing labels.
        assert len(results) == 1
        assert results[0].metric == series
        assert results[0].values == [
            (1700000000.0, "1"),
            (1700000110.0, "2"),
            (1700000220.0, "3"),
        ]

    @patch("urllib.request.urlopen")
    def test_no_segment_exceeds_the_point_cap(self, mock_urlopen):
        """Every segment must be a window the server will actually accept."""
        self._serves(mock_urlopen, [_matrix() for _ in range(64)])

        PrometheusClient("http://localhost:9090").query_range(
            "sai_counter", start_ms=1700000000000, end_ms=1700003600000, step="10ms"
        )

        for start_s, end_s, _ in self._requested_windows(mock_urlopen):
            steps = round((end_s - start_s) * 1000 / 10)
            assert steps <= PROMETHEUS_MAX_RESOLUTION_POINTS

    @patch("urllib.request.urlopen")
    def test_duplicated_boundary_sample_is_kept_once(self, mock_urlopen):
        """Range queries are inclusive at both ends; overlap must not double up."""
        series = {"__name__": "sai_counter", "node": "leaf-a"}
        self._serves(
            mock_urlopen,
            [
                _matrix((series, [(1700000000.0, "1"), (1700000109.99, "2")])),
                # Server repeats the shared boundary sample, then continues.
                _matrix((series, [(1700000109.99, "2"), (1700000110.0, "3")])),
                _matrix((series, [(1700000220.0, "4")])),
            ],
        )

        results = PrometheusClient("http://localhost:9090").query_range(
            "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
        )

        assert len(results) == 1
        assert results[0].values == [
            (1700000000.0, "1"),
            (1700000109.99, "2"),
            (1700000110.0, "3"),
            (1700000220.0, "4"),
        ]
        assert len(results[0].timestamps) == len(set(results[0].timestamps))

    @patch("urllib.request.urlopen")
    def test_dropping_a_sample_is_logged_not_swallowed(self, mock_urlopen):
        """The guard exists to catch the layout assumption breaking.

        If it ever fires, it must say so: a guard that quietly discarded
        samples would turn a correctness failure into missing parquet rows —
        the same silent-data-loss shape the segmentation was written to fix.
        """
        series = {"__name__": "sai_counter", "node": "leaf-a"}
        self._serves(
            mock_urlopen,
            [
                _matrix((series, [(1700000000.0, "1"), (1700000109.99, "2")])),
                _matrix((series, [(1700000109.99, "2"), (1700000110.0, "3")])),
                _matrix(),
            ],
        )

        with structlog.testing.capture_logs() as captured:
            PrometheusClient("http://localhost:9090").query_range(
                "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
            )

        dropped = [e for e in captured if e["event"] == "prometheus_segment_samples_dropped"]
        assert len(dropped) == 1
        assert dropped[0]["log_level"] == "warning"
        assert dropped[0]["dropped"] == 1
        assert dropped[0]["metric"] == "sai_counter"
        assert dropped[0]["last_kept_timestamp"] == 1700000109.99

    @patch("urllib.request.urlopen")
    def test_a_clean_merge_logs_no_drops(self, mock_urlopen):
        """The warning must be silent on the path we actually expect."""
        series = {"__name__": "sai_counter", "node": "leaf-a"}
        self._serves(
            mock_urlopen,
            [
                _matrix((series, [(1700000000.0, "1")])),
                _matrix((series, [(1700000110.0, "2")])),
                _matrix((series, [(1700000220.0, "3")])),
            ],
        )

        with structlog.testing.capture_logs() as captured:
            PrometheusClient("http://localhost:9090").query_range(
                "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
            )

        assert [e for e in captured if e["event"] == "prometheus_segment_samples_dropped"] == []

    @patch("urllib.request.urlopen")
    def test_series_present_in_only_some_segments(self, mock_urlopen):
        """A port can start or stop reporting mid-run; merge must not assume."""
        early = {"__name__": "sai_counter", "node": "leaf-a"}
        late = {"__name__": "sai_counter", "node": "leaf-b"}
        self._serves(
            mock_urlopen,
            [
                _matrix((early, [(1700000000.0, "1")])),
                _matrix(),  # nothing reported at all in this segment
                _matrix(
                    (early, [(1700000220.0, "3")]),
                    (late, [(1700000220.0, "9")]),
                ),
            ],
        )

        results = PrometheusClient("http://localhost:9090").query_range(
            "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
        )

        by_node = {r.metric["node"]: r for r in results}
        assert set(by_node) == {"leaf-a", "leaf-b"}
        assert by_node["leaf-a"].values == [(1700000000.0, "1"), (1700000220.0, "3")]
        assert by_node["leaf-b"].values == [(1700000220.0, "9")]

    @patch("urllib.request.urlopen")
    def test_labelsets_differing_only_in_one_label_stay_separate(self, mock_urlopen):
        """Merging keys on the whole labelset, not the metric name."""
        queue0 = {"__name__": "sai_counter", "node": "leaf-a", "queue": "0"}
        queue1 = {"__name__": "sai_counter", "node": "leaf-a", "queue": "1"}
        self._serves(
            mock_urlopen,
            [
                _matrix((queue0, [(1700000000.0, "1")]), (queue1, [(1700000000.0, "2")])),
                _matrix((queue1, [(1700000110.0, "3")]), (queue0, [(1700000110.0, "4")])),
                _matrix(),
            ],
        )

        results = PrometheusClient("http://localhost:9090").query_range(
            "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
        )

        assert [r.metric["queue"] for r in results] == ["0", "1"]  # first-seen order
        assert results[0].values == [(1700000000.0, "1"), (1700000110.0, "4")]
        assert results[1].values == [(1700000000.0, "2"), (1700000110.0, "3")]

    @patch("urllib.request.urlopen")
    def test_a_failing_segment_fails_the_whole_query(self, mock_urlopen):
        """Half a timeseries silently returned would be worse than an error."""
        self._serves(
            mock_urlopen,
            [
                _matrix(({"__name__": "sai_counter"}, [(1700000000.0, "1")])),
                {"status": "error", "error": "query timed out"},
            ],
        )

        with pytest.raises(PrometheusError, match="query timed out"):
            PrometheusClient("http://localhost:9090").query_range(
                "sai_counter", start_ms=1700000000000, end_ms=1700000300000, step="10ms"
            )

    @patch("urllib.request.urlopen")
    def test_one_second_step_chunks_at_three_hours(self, mock_urlopen):
        """The cap is not HFT-specific: gnmic's 1 s step hits it on long runs."""
        self._serves(mock_urlopen, [_matrix() for _ in range(8)])

        PrometheusClient("http://localhost:9090").query_range(
            "gnmic_counter", start_ms=1700000000000, end_ms=1700028800000, step="1s"
        )

        assert mock_urlopen.call_count == 3  # 8 h / (10,999 s per segment)


class TestStepParsing:
    """Chunking needs the step in milliseconds, and the step is a string."""

    @pytest.mark.parametrize(
        ("step", "expected_ms"),
        [
            ("10ms", 10),
            ("1s", 1000),
            ("15s", 15000),
            ("1m", 60000),
            ("1h", 3600000),
            ("1h30m", 5400000),
            ("1m30s", 90000),
            ("1d", 86400000),
            ("15", 15000),  # the API also accepts a bare number of seconds
            ("0.5", 500),
            (" 10ms ", 10),
        ],
    )
    def test_parses_the_forms_prometheus_accepts(self, step, expected_ms):
        assert _step_to_ms(step) == expected_ms

    @pytest.mark.parametrize("step", ["", "   ", "10 ms", "ten seconds", "10x", "s", "nan", "inf"])
    def test_refuses_what_it_cannot_read(self, step):
        """Guessing a span would silently mis-size chunking; refuse instead."""
        with pytest.raises(PrometheusError, match="step"):
            _step_to_ms(step)

    @patch("urllib.request.urlopen")
    def test_unreadable_step_fails_before_the_request(self, mock_urlopen):
        with pytest.raises(PrometheusError, match="step"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700000060000, step="every 10ms"
            )

        assert mock_urlopen.call_count == 0

    @patch("urllib.request.urlopen")
    def test_non_positive_step_fails_before_the_request(self, mock_urlopen):
        with pytest.raises(PrometheusError, match="step"):
            PrometheusClient("http://localhost:9090").query_range(
                "up", start_ms=1700000000000, end_ms=1700000060000, step="0s"
            )

        assert mock_urlopen.call_count == 0


class TestGetRunTimerange:
    """Test get_run_timerange function."""

    def test_get_timerange_with_run_path(self, tmp_path):
        """A run directory's manifest (Ansible workload.execution format) sets the window."""
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        run_path = tmp_path / "runs" / "2025-12-22T10-00-00"
        run_path.mkdir(parents=True)
        (run_path / "manifest.json").write_text(
            json.dumps(
                {
                    "workload": {
                        "execution": {
                            "start_time": "2025-12-22T10:00:00Z",
                            "end_time": "2025-12-22T10:15:00Z",
                        }
                    }
                }
            )
        )

        start, end, mid = get_run_timerange(run_path)

        assert start > 0
        assert end > start
        assert mid > start and mid < end

    @patch("fabricgym._results.ResultManager")
    @patch("pathlib.Path.exists")
    def test_get_timerange_latest_run_uses_metadata_fallback(self, mock_exists, mock_manager_class):
        """Test getting timerange from metadata when manifest doesn't have workload execution."""
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        # Mock manifest file doesn't exist (use fallback path)
        mock_exists.return_value = False

        mock_run = Mock()
        mock_run.path = Path("/results/trial-a/latest")
        mock_run.metadata = {"timestamp_local": "2025-12-22T10:00:00+00:00"}

        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        start, end, mid = get_run_timerange()

        assert start > 0
        assert end > start
        # Should use 10 minute window
        assert (end - start) == 600000  # 10 minutes in milliseconds

    @patch("fabricgym._results.ResultManager")
    @patch("pathlib.Path.exists")
    def test_get_timerange_handles_filesystem_safe_timestamp(self, mock_exists, mock_manager_class):
        """Test that filesystem-safe timestamps (hyphens) are parsed correctly."""
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        mock_exists.return_value = False

        mock_run = Mock()
        mock_run.path = Path("/results/trial-a/latest")
        # Filesystem-safe format: hyphens instead of colons in time part
        mock_run.metadata = {"timestamp_local": "2026-02-26T22-07-15"}

        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        start, end, mid = get_run_timerange()

        assert start > 0
        assert end > start
        assert (end - start) == 600000

    @patch("fabricgym._results.ResultManager")
    def test_get_timerange_raises_when_no_runs_exist(self, mock_manager_class):
        """Test ValueError when no runs found."""
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = None
        mock_manager_class.return_value = mock_manager

        with pytest.raises(ValueError) as exc_info:
            get_run_timerange()

        assert "No runs found" in str(exc_info.value)

    @patch("fabricgym._results.ResultManager")
    @patch("pathlib.Path.exists")
    def test_get_timerange_raises_when_no_timestamp_in_metadata(
        self, mock_exists, mock_manager_class
    ):
        """Test ValueError when run has no timestamp in metadata."""
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        # Mock manifest doesn't exist (fallback to metadata)
        mock_exists.return_value = False

        mock_run = Mock()
        mock_run.path = Path("/results/trial-a/run1")
        mock_run.metadata = {}  # Empty metadata - no timestamp

        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        with pytest.raises(ValueError) as exc_info:
            get_run_timerange()

        assert "No timestamp in run metadata" in str(exc_info.value)


class TestScrapeIntervals:
    """scrape_intervals reads what Prometheus actually loaded, per job."""

    @staticmethod
    def _respond(mock_urlopen, payload) -> None:
        response = MagicMock()
        response.read.return_value = json.dumps(payload).encode()
        mock_urlopen.return_value.__enter__.return_value = response

    @patch("urllib.request.urlopen")
    def test_maps_each_job_to_its_interval(self, mock_urlopen):
        self._respond(
            mock_urlopen,
            {
                "status": "success",
                "data": {
                    "activeTargets": [
                        {"labels": {"job": "gnmic"}, "scrapeInterval": "1s"},
                        {"labels": {"job": "nodes"}, "scrapeInterval": "15s"},
                    ]
                },
            },
        )
        assert PrometheusClient().scrape_intervals() == {"gnmic": "1s", "nodes": "15s"}
        assert mock_urlopen.call_args.args[0].endswith("/api/v1/targets?state=active")

    @patch("urllib.request.urlopen")
    def test_a_malformed_targets_response_is_a_prometheus_error(self, mock_urlopen):
        self._respond(mock_urlopen, {"status": "success", "data": {"activeTargets": [{}]}})
        with pytest.raises(PrometheusError):
            PrometheusClient().scrape_intervals()

    @patch("urllib.request.urlopen")
    def test_data_that_is_not_an_object_is_a_prometheus_error(self, mock_urlopen):
        self._respond(mock_urlopen, {"status": "success", "data": []})
        with pytest.raises(PrometheusError):
            PrometheusClient().scrape_intervals()


class TestGetRunTimerangeOutsideDefaultRoot:
    """A run directory passed in is read where it is, not looked up by name in
    the default results root: an embedding caller (the sonic-mgmt suite) keeps
    its runs under its own root, and the export failed with "Failed to load
    run from" because the lookup searched the workspace's results instead."""

    def test_reads_the_run_directory_it_is_given(self, tmp_path, monkeypatch):
        from fabricgym._infrastructure.telemetry.prometheus import (
            RUN_WINDOW_BUFFER_MS,
            get_run_timerange,
        )

        default_root = tmp_path / "default-results"
        (default_root / "runs").mkdir(parents=True)
        monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(default_root))

        run_dir = tmp_path / "elsewhere" / "results" / "runs" / "2026-11-02T17-55-26"
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": "2026-11-02T17-55-26",
                    "start_time": "2026-11-02T17:55:30+00:00",
                    "end_time": "2026-11-02T17:58:10+00:00",
                }
            )
        )

        start, end, _ = get_run_timerange(run_dir)

        assert start == 1793642130000 - RUN_WINDOW_BUFFER_MS
        assert end == 1793642290000 + RUN_WINDOW_BUFFER_MS

    def test_missing_run_directory_raises(self, tmp_path):
        from fabricgym._infrastructure.telemetry.prometheus import get_run_timerange

        missing = tmp_path / "results" / "runs" / "2026-11-02T17-55-26"

        with pytest.raises(ValueError, match="Failed to load run from"):
            get_run_timerange(missing)
