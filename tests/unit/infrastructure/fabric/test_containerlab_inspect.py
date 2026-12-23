"""`containerlab inspect --format json` across containerlab versions."""

from __future__ import annotations

import json

import pytest

from fabricgym._infrastructure.fabric.containerlab_deployer import inspect_containers

pytestmark = pytest.mark.unit


def _container(lab: str, node: str, ip: str) -> dict:
    """One container as containerlab 0.77 reports it (keys as captured live)."""
    return {
        "absLabPath": f"/tmp/{lab}.clab.yaml",
        "container_id": "0123456789ab",
        "group": "spine",
        "image": "vrnetlab/sonic_sonic-vs:202511",
        "ipv4_address": f"{ip}/24",
        "ipv6_address": "N/A",
        "kind": "sonic-vm",
        "labPath": f"{lab}.clab.yaml",
        "lab_name": lab,
        "name": f"clab-{lab}-{node}",
        "owner": "root",
        "state": "running",
        "status": "Up 5 minutes (healthy)",
    }


def test_containerlab_077_keys_containers_by_lab_name():
    payload = {
        "fab": [
            _container("fab", "spine1", "172.20.20.2"),
            _container("fab", "leaf1", "172.20.20.3"),
        ]
    }
    names = [c["name"] for c in inspect_containers(json.dumps(payload), "fab")]
    assert names == ["clab-fab-spine1", "clab-fab-leaf1"]


def test_a_differently_keyed_lab_still_yields_its_containers():
    payload = {"fab-1a2b": [_container("fab", "spine1", "172.20.20.2")]}
    assert [c["name"] for c in inspect_containers(json.dumps(payload), "fab")] == [
        "clab-fab-spine1"
    ]


def test_the_older_containers_shape_is_still_read():
    payload = {"containers": [{"name": "clab-fab-spine1", "ipv4_address": "172.20.0.2/16"}]}
    assert [c["name"] for c in inspect_containers(json.dumps(payload), "fab")] == [
        "clab-fab-spine1"
    ]


def test_empty_or_unknown_output_yields_nothing():
    assert inspect_containers("{}", "fab") == []
    assert inspect_containers(json.dumps({"fab": []}), "fab") == []
