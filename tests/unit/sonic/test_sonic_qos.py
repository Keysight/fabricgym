import pytest

from fabricgym._domain.fabric.desired import DesiredQos
from fabricgym.sonic import qos as sonic_qos

pytestmark = pytest.mark.unit


def test_flatten_overlay_shapes_keys() -> None:
    flat = sonic_qos.flatten_overlay(sonic_qos.build_overlay(["Ethernet0"], 100000))
    assert "PORT_QOS_MAP|Ethernet0" in flat
    assert "BUFFER_PG|Ethernet0|3-4" in flat
    assert flat["PORT_QOS_MAP|Ethernet0"]["pfc_enable"] == "3,4"


def test_overlay_for_dispatches_on_profile() -> None:
    qos = DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000)
    assert sonic_qos.overlay_for(qos) == sonic_qos.build_overlay(["Ethernet0"], 100000)
    with pytest.raises(ValueError, match="unknown qos profile"):
        sonic_qos.overlay_for(DesiredQos(profile="bogus", ports=[], speed_mbps=1))


def test_pre_delete_keys() -> None:
    assert sonic_qos.pre_delete_keys(["Ethernet0"]) == ["BUFFER_QUEUE|Ethernet0|0-9"]


def test_build_overlay_100g_headroom() -> None:
    overlay = sonic_qos.build_overlay(["Ethernet0"], 100000)
    profile = overlay["BUFFER_PROFILE"]["pg_lossless_100000_profile"]
    assert profile["size"] == "18796"
    assert profile["xon"] == "0"
    assert profile["xoff"] == "300990"
    assert profile["xon_offset"] == "3556"
    assert profile["dynamic_th"] == "0"
    assert profile["pool"] == sonic_qos.INGRESS_POOL
    assert overlay["PORT_QOS_MAP"]["Ethernet0"]["pfc_enable"] == "3,4"
