"""Unit tests for DriftChecker: hostname + LLDP neighbor verification."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.nos_adapter import PeerInfo
from tests.unit.infrastructure.fabric.helpers import with_real_hostname


def _make_bound() -> BoundTopology:
    """A 2-node bound topology with one cable between them."""
    return BoundTopology(
        name="mini",
        template="clos",
        params={},
        platform="physical",
        nodes=[
            BoundNode(
                name="spine-a",
                role=NodeRole.SPINE,
                tier=1,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="spine-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet96",
                        port_index=1,
                        peer="leaf-a",
                        peer_port="Ethernet96",
                    )
                ],
            ),
            BoundNode(
                name="leaf-a",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="leaf-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet96",
                        port_index=1,
                        peer="spine-a",
                        peer_port="Ethernet96",
                    )
                ],
            ),
        ],
        links=[
            BoundLink(
                src_node="spine-a",
                src_port="Ethernet96",
                dst_node="leaf-a",
                dst_port="Ethernet96",
            )
        ],
    )


def _fake_executor(hostname_stdout: str) -> MagicMock:
    """Simulate a ManagedSSHExecutor whose `hostname` command returns given output."""
    executor = MagicMock()
    result = MagicMock()
    result.stdout = hostname_stdout
    executor.execute_single.return_value = result
    return executor


def _fake_adapter(
    peer_map: dict[str, PeerInfo], port_aliases: dict[str, str] | None = None
) -> MagicMock:
    """Simulate a NOSAdapter whose discover_peer_topology returns peer_map and
    whose discover_port_aliases returns port_aliases (alias -> interface)."""
    adapter = with_real_hostname(MagicMock())
    adapter.discover_peer_topology.return_value = peer_map
    adapter.discover_port_aliases.return_value = port_aliases or {}
    return adapter


class TestHostnameFromDriver:
    def test_hostname_check_asks_the_driver_not_the_session(self):
        bound = _make_bound()
        executors = {}
        adapters = {}
        for name, peer in (("spine-a", "leaf-a"), ("leaf-a", "spine-a")):
            executor = MagicMock()
            executor.execute_single.side_effect = AssertionError("hostname asked of the session")
            executors[name] = executor
            adapter = _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname=peer, port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            )
            adapter.discover_hostname.side_effect = None
            adapter.discover_hostname.return_value = name
            adapters[name] = adapter

        observed = DriftChecker().verify(bound, executors, adapters)

        assert observed == {"spine-a": "spine-a", "leaf-a": "leaf-a"}
        adapters["spine-a"].discover_hostname.assert_called_once_with(executors["spine-a"])


class TestHostnameCheck:
    def test_matching_hostnames_pass(self):
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)

    def test_fqdn_first_label_is_extracted(self):
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a.test.local\n"),
            "leaf-a": _fake_executor("leaf-a.test.local\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)

    def test_hostname_mismatch_raises_with_list(self):
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a-old\n"),
            "leaf-a": _fake_executor("leaf-b-replaced\n"),
        }
        adapters = {
            "spine-a": _fake_adapter({}),
            "leaf-a": _fake_adapter({}),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        msg = str(excinfo.value)
        assert "Hostname mismatch" in msg
        assert "spine-a" in msg and "spine-a-old" in msg
        assert "leaf-a" in msg and "leaf-b-replaced" in msg
        assert "Update the inventory" in msg

    def test_ip_bound_host_does_not_raise(self):
        """A node bound by bare IP has no derivable expected sysname — the
        first-DNS-label rule would yield '10' from '10.0.0.5' and always
        mismatch. Accept the reported hostname (recorded, not compared);
        LLDP still checks the links."""
        bound = _make_bound()
        bound.nodes[0].host = "10.0.0.5"
        executors = {
            "spine-a": _fake_executor("real-switch-name\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="real-switch-name", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)

    def test_ip_bound_peer_still_catches_wrong_lldp_port(self):
        """Sysname of an IP-bound peer is unverifiable, but the port
        comparison still is — a miscabled link must surface as drift."""
        bound = _make_bound()
        bound.nodes[0].host = "10.0.0.5"
        executors = {
            "spine-a": _fake_executor("real-switch-name\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="real-switch-name", port_id="Ethernet0", port_id_subtype="local"
                    )
                }
            ),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        assert "LLDP drift" in str(excinfo.value)
        assert "Ethernet0" in str(excinfo.value)

    def test_verify_returns_observed_hostnames(self):
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        observed = DriftChecker().verify(bound, executors, adapters)
        assert observed == {"spine-a": "spine-a", "leaf-a": "leaf-a"}

    def test_ip_bound_host_is_accepted_and_observed(self):
        """IP-only binding: no expectation to validate — record what the box says."""
        bound = _make_bound()
        bound.nodes[0].host = "192.0.2.10"
        executors = {
            "spine-a": _fake_executor("real-switch-name\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="real-switch-name", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        observed = DriftChecker().verify(bound, executors, adapters)
        assert observed["spine-a"] == "real-switch-name"

    def test_logical_name_differs_from_physical_hostname_passes(self):
        """The matcher commonly assigns a logical name (e.g. 'spine1') to a switch
        whose physical hostname is something else (e.g. 'phys-spine'). The check
        must compare the switch-reported hostname to ``node.host``'s first label,
        not to ``node.name``.
        """
        bound = BoundTopology(
            name="logical-vs-physical",
            template="clos",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="spine1",
                    role=NodeRole.SPINE,
                    tier=1,
                    profile="p",
                    kind="sonic",
                    nos_version="1",
                    host="phys-spine.test.local",
                    credential_ref="sonic-admin",
                    interfaces=[
                        BoundInterface(
                            name="Ethernet96",
                            port_index=1,
                            peer="leaf1",
                            peer_port="Ethernet96",
                        )
                    ],
                ),
                BoundNode(
                    name="leaf1",
                    role=NodeRole.LEAF,
                    tier=2,
                    profile="p",
                    kind="sonic",
                    nos_version="1",
                    host="phys-leaf.test.local",
                    credential_ref="sonic-admin",
                    interfaces=[
                        BoundInterface(
                            name="Ethernet96",
                            port_index=1,
                            peer="spine1",
                            peer_port="Ethernet96",
                        )
                    ],
                ),
            ],
            links=[
                BoundLink(
                    src_node="spine1",
                    src_port="Ethernet96",
                    dst_node="leaf1",
                    dst_port="Ethernet96",
                )
            ],
        )
        executors = {
            "spine1": _fake_executor("phys-spine\n"),
            "leaf1": _fake_executor("phys-leaf\n"),
        }
        adapters = {
            "spine1": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="phys-leaf", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf1": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="phys-spine", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)


class TestLldpNeighborCheck:
    def test_asymmetric_neighbor_raises(self):
        """A reports B; B reports nothing on the declared port."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter({}),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        msg = str(excinfo.value)
        assert "leaf-a" in msg and "Ethernet96" in msg

    def test_missing_neighbor_raises(self):
        """A has no peer on the declared port."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter({}),  # no peer on Ethernet96
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        assert "spine-a" in str(excinfo.value) and "Ethernet96" in str(excinfo.value)

    def test_wrong_peer_raises_with_diff(self):
        """A reports a different peer than the bound says."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-b", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        msg = str(excinfo.value)
        # Error should show the mismatch: declared 'leaf-a' vs observed 'leaf-b'.
        assert "leaf-a" in msg and "leaf-b" in msg

    def test_peer_port_reported_by_alias_matches_the_bound_interface(self):
        """SONiC advertises a port's alias as its LLDP port id. The peer's own
        alias map turns `fortyGigE0/96` back into `Ethernet96`: no drift."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        aliases = {"fortyGigE0/96": "Ethernet96"}
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="fortyGigE0/96", port_id_subtype="local"
                    )
                },
                aliases,
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="fortyGigE0/96", port_id_subtype="local"
                    )
                },
                aliases,
            ),
        }
        DriftChecker().verify(bound, executors, adapters)

    def test_alias_of_the_wrong_port_is_still_drift(self):
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        aliases = {"fortyGigE0/96": "Ethernet96", "fortyGigE0/100": "Ethernet100"}
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="fortyGigE0/100", port_id_subtype="local"
                    )
                },
                aliases,
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="fortyGigE0/96", port_id_subtype="local"
                    )
                },
                aliases,
            ),
        }
        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters)
        assert "Ethernet100" in str(excinfo.value)

    def test_unexpected_neighbor_on_undeclared_port_is_ignored(self):
        """LLDP neighbor on a port NOT in the bound is not an error."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    ),
                    # Extra peer on an undeclared port — should be ignored.
                    "Ethernet128": PeerInfo(
                        sysname="somebody-else", port_id="Ethernet1", port_id_subtype="local"
                    ),
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)

    def test_sysname_fqdn_normalization(self):
        """Peer sysname with FQDN is first-labeled + lowercased before comparison."""
        bound = _make_bound()
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="LEAF-A.test.local",
                        port_id="Ethernet96",
                        port_id_subtype="local",
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="Spine-A.test",
                        port_id="Ethernet96",
                        port_id_subtype="local",
                    )
                }
            ),
        }
        DriftChecker().verify(bound, executors, adapters)


class TestL3IpCheck:
    """L3 cross-check: switch-side configured IP must match the allocator's plan."""

    def _passing_executors_and_adapters(self, bound):
        """Build the hostname + LLDP scaffolding so the L3 check is what fails."""
        executors = {
            "spine-a": _fake_executor("spine-a\n"),
            "leaf-a": _fake_executor("leaf-a\n"),
        }
        adapters = {
            "spine-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="leaf-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
            "leaf-a": _fake_adapter(
                {
                    "Ethernet96": PeerInfo(
                        sysname="spine-a", port_id="Ethernet96", port_id_subtype="local"
                    )
                }
            ),
        }
        return executors, adapters

    def test_no_plan_skips_l3_check(self):
        """When verify() is called without an address_plan, no L3 work happens."""
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = _make_bound()
        executors, adapters = self._passing_executors_and_adapters(bound)
        DriftChecker().verify(bound, executors, adapters)
        for adapter in adapters.values():
            assert not adapter.discover_all_interface_l3.called

    def test_matching_l3_passes(self):
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = _make_bound()
        executors, adapters = self._passing_executors_and_adapters(bound)
        adapters["spine-a"].discover_all_interface_l3.return_value = {
            "Ethernet96": ("10.0.0.0", 31)
        }
        adapters["leaf-a"].discover_all_interface_l3.return_value = {"Ethernet96": ("10.0.0.1", 31)}

        plan = AddressPlan()
        plan.set_ip("spine-a", "Ethernet96", "10.0.0.0", 31)
        plan.set_ip("leaf-a", "Ethernet96", "10.0.0.1", 31)

        DriftChecker().verify(bound, executors, adapters, address_plan=plan)
        # Exactly one bulk fetch per switch, regardless of endpoint count.
        adapters["spine-a"].discover_all_interface_l3.assert_called_once()
        adapters["leaf-a"].discover_all_interface_l3.assert_called_once()

    def test_swapped_l3_raises_with_both_addresses(self):
        """L3 swap fixture: bound says one IP, switch reports another."""
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = BoundTopology(
            name="leaf-l3-swap-fixture",
            template="clos",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="leaf2",
                    role=NodeRole.LEAF,
                    tier=2,
                    profile="p",
                    kind="sonic",
                    nos_version="1",
                    host="leaf-b.test.local",
                    credential_ref="sonic-admin",
                    interfaces=[
                        BoundInterface(
                            name="Ethernet0",
                            port_index=1,
                            peer="host1",
                            peer_port="enp1",
                        ),
                        BoundInterface(
                            name="Ethernet12",
                            port_index=2,
                            peer="host2",
                            peer_port="enp2",
                        ),
                    ],
                ),
                BoundNode(
                    name="host1",
                    role=NodeRole.HOST,
                    tier=3,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    host="host1.test.local",
                    credential_ref="host-admin",
                    interfaces=[
                        BoundInterface(
                            name="enp1", port_index=1, peer="leaf2", peer_port="Ethernet0"
                        )
                    ],
                ),
                BoundNode(
                    name="host2",
                    role=NodeRole.HOST,
                    tier=3,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    host="host2.test.local",
                    credential_ref="host-admin",
                    interfaces=[
                        BoundInterface(
                            name="enp2", port_index=1, peer="leaf2", peer_port="Ethernet12"
                        )
                    ],
                ),
            ],
            links=[
                BoundLink(
                    src_node="leaf2",
                    src_port="Ethernet0",
                    dst_node="host1",
                    dst_port="enp1",
                ),
                BoundLink(
                    src_node="leaf2",
                    src_port="Ethernet12",
                    dst_node="host2",
                    dst_port="enp2",
                ),
            ],
        )

        executors = {
            "leaf2": _fake_executor("leaf-b\n"),
            "host1": _fake_executor("host1\n"),
            "host2": _fake_executor("host2\n"),
        }
        adapters = {
            "leaf2": _fake_adapter(
                {
                    "Ethernet0": PeerInfo(sysname="host1", port_id="enp1", port_id_subtype="local"),
                    "Ethernet12": PeerInfo(
                        sysname="host2", port_id="enp2", port_id_subtype="local"
                    ),
                }
            ),
            "host1": _fake_adapter(
                {"enp1": PeerInfo(sysname="leaf-b", port_id="Ethernet0", port_id_subtype="local")}
            ),
            "host2": _fake_adapter(
                {"enp2": PeerInfo(sysname="leaf-b", port_id="Ethernet12", port_id_subtype="local")}
            ),
        }
        plan = AddressPlan()
        plan.set_ip("leaf2", "Ethernet0", "32.0.4.254", 24)
        plan.set_ip("leaf2", "Ethernet12", "32.0.3.254", 24)
        plan.set_ip("host1", "enp1", "32.0.4.1", 24)
        plan.set_ip("host2", "enp2", "32.0.3.1", 24)

        adapters["leaf2"].discover_all_interface_l3.return_value = {
            "Ethernet0": ("32.0.3.254", 24),  # SHOULD be .4.254
            "Ethernet12": ("32.0.4.254", 24),  # SHOULD be .3.254
        }
        # Host-side IPs are skipped by the checker, so these stubs aren't
        # consulted -- left in case future asserts touch them.
        adapters["host1"].discover_all_interface_l3.return_value = {"enp1": ("32.0.4.1", 24)}
        adapters["host2"].discover_all_interface_l3.return_value = {"enp2": ("32.0.3.1", 24)}

        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters, address_plan=plan)

        msg = str(excinfo.value)
        assert "Ethernet0" in msg and "Ethernet12" in msg
        assert "32.0.3.254" in msg and "32.0.4.254" in msg
        assert "L3" in msg or "IP" in msg
        assert "host1" in msg or "host2" in msg

    def test_unconfigured_interface_is_drift(self):
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = _make_bound()
        executors, adapters = self._passing_executors_and_adapters(bound)
        # spine-a's interface is missing from its bulk-fetch result -> drift.
        adapters["spine-a"].discover_all_interface_l3.return_value = {}
        adapters["leaf-a"].discover_all_interface_l3.return_value = {"Ethernet96": ("10.0.0.1", 31)}

        plan = AddressPlan()
        plan.set_ip("spine-a", "Ethernet96", "10.0.0.0", 31)
        plan.set_ip("leaf-a", "Ethernet96", "10.0.0.1", 31)

        with pytest.raises(ValueError) as excinfo:
            DriftChecker().verify(bound, executors, adapters, address_plan=plan)
        msg = str(excinfo.value)
        assert "spine-a" in msg and "Ethernet96" in msg
        assert "10.0.0.0" in msg

    def test_endpoint_without_planned_ip_skips_with_warning(self):
        """If the plan has no IP for an endpoint, skip rather than raise.

        Asserts the structured warning event fires for each skipped endpoint.
        """
        import structlog.testing

        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = _make_bound()
        executors, adapters = self._passing_executors_and_adapters(bound)
        adapters["spine-a"].discover_all_interface_l3.return_value = {
            "Ethernet96": ("10.0.0.0", 31)
        }
        adapters["leaf-a"].discover_all_interface_l3.return_value = {"Ethernet96": ("10.0.0.1", 31)}

        plan = AddressPlan()
        with structlog.testing.capture_logs() as captured:
            DriftChecker().verify(bound, executors, adapters, address_plan=plan)

        skip_events = [e for e in captured if e.get("event") == "l3_drift_check_skip_no_plan"]
        # Both endpoints of the single bound link are switch-side and unplanned.
        assert len(skip_events) == 2
        skipped_ports = {(e["node"], e["port"]) for e in skip_events}
        assert skipped_ports == {("spine-a", "Ethernet96"), ("leaf-a", "Ethernet96")}
        assert all(e["log_level"] == "warning" for e in skip_events)

    def test_host_endpoints_skipped(self):
        """Host-side IPs are operator-managed; only check switch-side endpoints."""
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

        bound = BoundTopology(
            name="host-link",
            template="clos",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="leaf-a",
                    role=NodeRole.LEAF,
                    tier=2,
                    profile="p",
                    kind="sonic",
                    nos_version="1",
                    host="leaf-a.test.local",
                    credential_ref="sonic-admin",
                    interfaces=[
                        BoundInterface(
                            name="Ethernet0", port_index=1, peer="hostA", peer_port="enp1"
                        )
                    ],
                ),
                BoundNode(
                    name="hostA",
                    role=NodeRole.HOST,
                    tier=3,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    host="hostA.test.local",
                    credential_ref="host-admin",
                    interfaces=[
                        BoundInterface(
                            name="enp1", port_index=1, peer="leaf-a", peer_port="Ethernet0"
                        )
                    ],
                ),
            ],
            links=[
                BoundLink(
                    src_node="leaf-a",
                    src_port="Ethernet0",
                    dst_node="hostA",
                    dst_port="enp1",
                ),
            ],
        )

        executors = {
            "leaf-a": _fake_executor("leaf-a\n"),
            "hostA": _fake_executor("hostA\n"),
        }
        adapters = {
            "leaf-a": _fake_adapter(
                {"Ethernet0": PeerInfo(sysname="hostA", port_id="enp1", port_id_subtype="local")}
            ),
            "hostA": _fake_adapter(
                {"enp1": PeerInfo(sysname="leaf-a", port_id="Ethernet0", port_id_subtype="local")}
            ),
        }
        adapters["leaf-a"].discover_all_interface_l3.return_value = {"Ethernet0": ("10.1.0.1", 24)}
        adapters["hostA"].discover_all_interface_l3.return_value = {"enp1": ("10.1.0.99", 24)}

        plan = AddressPlan()
        plan.set_ip("leaf-a", "Ethernet0", "10.1.0.1", 24)
        plan.set_ip("hostA", "enp1", "10.1.0.2", 24)

        DriftChecker().verify(bound, executors, adapters, address_plan=plan)
        # Host endpoints are operator-managed; the checker must not even
        # issue the bulk fetch for them.
        assert not adapters["hostA"].discover_all_interface_l3.called


class TestIxosChassisHandling:
    """kind: ixos siblings have no SSH executor (the traffic generator's own
    controller owns the chassis at workload-run time). DriftChecker must skip
    them across all three checks without raising, and its error messages must name the bound sibling
    (the template-host name, e.g. "host1") rather than the chassis FQDN so
    the operator can locate the failing link in template-name space."""

    @staticmethod
    def _ixos_bound() -> BoundTopology:
        return BoundTopology(
            name="t",
            template="x",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="leaf1",
                    role=NodeRole.LEAF,
                    tier=0,
                    profile="sonic-leaf-frr",
                    kind="sonic",
                    nos_version="202012",
                    interfaces=[
                        BoundInterface(
                            name="Ethernet0",
                            port_index=1,
                            peer="host1",
                            peer_port="1.1.1",
                        ),
                    ],
                    host="leaf-a.test.local",
                    credential_ref="sonic-admin",
                ),
                BoundNode(
                    name="host1",
                    role=NodeRole.HOST,
                    tier=-1,
                    profile="keysight-aresone-host",
                    kind="ixos",
                    nos_version="26.1.0",
                    lldp_advisory=True,
                    interfaces=[
                        BoundInterface(
                            name="1.1.1",
                            port_index=1,
                            peer="leaf1",
                            peer_port="Ethernet0",
                        ),
                    ],
                    host="aresone1.test.local",
                    credential_ref="aresone-admin",
                ),
            ],
            links=[
                BoundLink(
                    src_node="leaf1",
                    src_port="Ethernet0",
                    dst_node="host1",
                    dst_port="1.1.1",
                )
            ],
        )

    def test_skips_kind_ixos_nodes(self):
        """The per-node hostname + LLDP loops must skip kind: ixos siblings
        without raising KeyError (no executor / no adapter in the dicts)."""
        bound = self._ixos_bound()
        # Only the leaf has an executor; the ixos host does not.
        executors = {"leaf1": _fake_executor("leaf-a\n")}
        adapters = {
            "leaf1": _fake_adapter(
                {
                    "Ethernet0": PeerInfo(
                        sysname="aresone1", port_id="1.1.1", port_id_subtype="ifname"
                    ),
                }
            ),
        }

        # Must not raise — ixos host is skipped at hostname, LLDP collection,
        # and (when address_plan is omitted) L3 check.
        DriftChecker().verify(bound, executors=executors, adapters=adapters)

    def test_chassis_link_lldp_mismatch_warns_not_raises(self):
        """Emulator chassis LLDP is only valid once the first workload
        session has established the fanouts — pre-session, mismatch (or no
        neighbor) toward an ixos sibling is expected. It must WARN, naming
        the bound sibling (host1) and the leaf's view, never abort deploy."""
        bound = self._ixos_bound()
        executors = {"leaf1": _fake_executor("leaf-a\n")}
        # Leaf reports the wrong neighbor (wrong sysname on the bound port).
        adapters = {
            "leaf1": _fake_adapter(
                {
                    "Ethernet0": PeerInfo(
                        sysname="some-other-host",
                        port_id="eth0",
                        port_id_subtype="ifname",
                    ),
                }
            ),
        }

        with patch("fabricgym._infrastructure.fabric.drift_checker.logger") as mock_logger:
            DriftChecker().verify(bound, executors=executors, adapters=adapters)
        warning_text = " ".join(
            str(arg)
            for call in mock_logger.warning.call_args_list
            for arg in (*call.args, *call.kwargs.values())
        )
        assert "host1" in warning_text
        assert "some-other-host" in warning_text

    def test_chassis_link_missing_lldp_neighbor_warns_not_raises(self):
        """Pre-session AresONE fanout ports often show NO neighbor at all
        from the leaf's side — that is the same advisory case, not drift."""
        bound = self._ixos_bound()
        executors = {"leaf1": _fake_executor("leaf-a\n")}
        adapters = {"leaf1": _fake_adapter({})}  # no neighbors visible

        with patch("fabricgym._infrastructure.fabric.drift_checker.logger") as mock_logger:
            DriftChecker().verify(bound, executors=executors, adapters=adapters)
        assert mock_logger.warning.called


class TestHostsOnlyLldp:
    def test_link_less_host_is_not_probed_for_lldp(self):
        host = BoundNode(
            name="gpu01",
            role=NodeRole.HOST,
            tier=-1,
            profile="h",
            kind="linux",
            nos_version="22.04",
            interfaces=[],
            global_config=[],
            interface_config={},
            defaults={},
            credential_ref="gpu-admin",
            host="192.0.2.21",
        )
        bound = BoundTopology(
            name="rack",
            template="explicit",
            params={},
            platform="physical-l2",
            nodes=[host],
            links=[],
        )
        executors = {"gpu01": MagicMock()}
        adapters = {"gpu01": MagicMock()}
        DriftChecker()._check_lldp_neighbors(bound, executors, adapters)
        assert not adapters["gpu01"].discover_peer_topology.called
