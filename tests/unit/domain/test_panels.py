import pytest
from pydantic import ValidationError

from fabricgym._domain.panels import Panel, Requires
from fabricgym._domain.visualization import LineSpec

pytestmark = pytest.mark.unit
LINE = LineSpec(title="t", x="t", y="value", source_key="panel")


def test_chart_panel():
    p = Panel(
        id="pub.gpu",
        title="GPU",
        tab="GPU",
        sql="SELECT 1",
        chart=LINE,
        requires=Requires(metrics=("system.gpu.utilization",)),
    )
    assert p.kind == "chart" and p.requires.metrics == ("system.gpu.utilization",)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"id": "unqualified"}, "publisher.stem"),
        ({"tab": None}, "tab and chart"),
        ({"chart": LineSpec(title="t", x="t", y="v", source="pub.src")}, 'source_key="panel"'),
        ({"kind": "runs_column"}, "no tab or chart"),
    ],
)
def test_invalid(kwargs, message):
    base = {"id": "pub.gpu", "title": "GPU", "tab": "GPU", "sql": "SELECT 1", "chart": LINE}
    with pytest.raises(ValidationError, match=message):
        Panel(**{**base, **kwargs})


def test_runs_column():
    p = Panel(id="pub.epochs", title="Epochs", kind="runs_column", sql="SELECT 1")
    assert p.tab is None and p.chart is None
