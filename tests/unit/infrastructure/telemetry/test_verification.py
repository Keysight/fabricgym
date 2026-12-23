from fabricgym._infrastructure.telemetry import verification


class FakePromClient:
    """Returns canned answers per query substring."""

    def __init__(self, age_seconds=None, raise_error=False):
        self.age_seconds = age_seconds
        self.raise_error = raise_error

    def query_instant(self, query):
        from fabricgym._infrastructure.telemetry import prometheus as _prom

        if self.raise_error:
            raise _prom.PrometheusError("boom")
        if self.age_seconds is None:
            return []  # no matching series
        return [_prom.InstantResult(metric={}, value=(0, str(self.age_seconds)))]


def _patch_client(monkeypatch, fake):
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.prometheus.PrometheusClient",
        lambda url: fake,
    )


def test_newest_sample_age_none_when_no_series(monkeypatch):
    _patch_client(monkeypatch, FakePromClient(age_seconds=None))
    assert verification.newest_sample_age_seconds("http://x:9090") is None


def test_newest_sample_age_parses_value(monkeypatch):
    _patch_client(monkeypatch, FakePromClient(age_seconds=12.5))
    assert verification.newest_sample_age_seconds("http://x:9090") == 12.5


def test_data_series_regex_excludes_gnmic_operational():
    import re

    rx = re.compile(f"^(?:{verification.DATA_SERIES_REGEX})$")
    assert rx.match("fabricgym_iface_in_octets")
    assert rx.match("fabricgym_pfc_rx_pause")
    assert rx.match("fabricgym_queue_dropped_bytes")
    assert rx.match("gnmi_interface_in_octets")
    assert not rx.match("gnmic_subscribe_number_of_received_messages")


class FakeDiagnoseClient:
    """Dispatches canned answers based on the query shape diagnose_telemetry
    issues: the total ``subscription_name`` count, the topk sample-names
    query, and — for the "names match but stale" branch — the
    newest_sample_age_seconds freshness query."""

    def __init__(self, sample_names, count=1234, age_seconds=240.0):
        self.sample_names = sample_names
        self.count = count
        self.age_seconds = age_seconds

    def query_instant(self, query):
        from fabricgym._infrastructure.telemetry import prometheus as _prom

        if query.startswith("time() - max(timestamp("):
            return [_prom.InstantResult(metric={}, value=(0, str(self.age_seconds)))]
        if "topk" in query:
            return [
                _prom.InstantResult(metric={"__name__": name}, value=(0, "1"))
                for name in self.sample_names
            ]
        return [_prom.InstantResult(metric={}, value=(0, str(self.count)))]


def test_diagnose_reports_observed_age_when_names_match_but_stale(monkeypatch):
    """When gnmic IS emitting canonical data-family names, the freshness gate
    fails on freshness rather than naming — the diagnostic should state the
    observed sample age and point at the refresh remedy, not accuse the
    rename pipeline."""
    _patch_client(
        monkeypatch,
        FakeDiagnoseClient(sample_names=["fabricgym_iface_in_octets"], count=42, age_seconds=240.0),
    )

    out = verification.diagnose_telemetry("http://x:9090")

    assert "240" in out
    assert "stale" in out.lower()
    assert "GnmicAdapter.refresh()" in out
