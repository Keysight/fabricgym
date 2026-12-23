import json
from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt
from tests.unit.infrastructure.fabric.helpers import clab_platform


def _make_simple_bound() -> BoundTopology:
    return BoundTopology(
        name="test",
        template="clos",
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="202305",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1")
                ],
                global_config=[],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={},
            ),
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="s",
                kind="sonic",
                nos_version="202305",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={
                    "eth1": ["ip addr add {ip}/{prefix_len} dev eth1"],
                    "eth2": ["ip addr add {ip}/{prefix_len} dev eth2"],
                },
                defaults={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="latest",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2")
                ],
                global_config=[],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={},
            ),
        ],
        links=[
            BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
        ],
    )


_STAMPED = {
    ("spine1", "eth1"): "192.0.2.0",
    ("leaf1", "eth1"): "192.0.2.1",
    ("leaf1", "eth2"): "198.51.100.1",
    ("host1", "eth1"): "198.51.100.2",
}


def _stamp(bound: BoundTopology) -> BoundTopology:
    """*bound* with every interface carrying the `_STAMPED` /31 address, as
    `fabric build` leaves it on `allocate`."""
    return bound.model_copy(
        update={
            "nodes": [
                n.model_copy(
                    update={
                        "interfaces": [
                            i.model_copy(
                                update={"ip": _STAMPED[(n.name, i.name)], "prefix_len": 31}
                            )
                            for i in n.interfaces
                        ]
                    }
                )
                for n in bound.nodes
            ]
        }
    )


class TestNewContainerlabDeployer:
    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_deploy_returns_deployed_topology(self, mock_subprocess):
        inspect_output = json.dumps(
            {
                "containers": [
                    {
                        "name": "clab-test-spine1",
                        "container_id": "abc1",
                        "ipv4_address": "172.20.0.2/16",
                    },
                    {
                        "name": "clab-test-leaf1",
                        "container_id": "abc2",
                        "ipv4_address": "172.20.0.3/16",
                    },
                    {
                        "name": "clab-test-host1",
                        "container_id": "abc3",
                        "ipv4_address": "172.20.0.4/16",
                    },
                ]
            }
        )
        mock_subprocess.run.side_effect = [
            MagicMock(returncode=0),
            MagicMock(returncode=0, stdout=inspect_output),
        ]
        deployer = NewContainerlabDeployer(mapping=clab_platform())
        deployed = deployer.deploy(_stamp(_make_simple_bound()))
        assert isinstance(deployed, DeployedTopology)
        assert deployed.state == DeploymentState.DEPLOYED
        assert deployed.deployer == "containerlab"
        assert len(deployed.nodes) == 3

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_deploy_sets_fabric_ips(self, mock_subprocess):
        inspect_output = json.dumps(
            {
                "containers": [
                    {
                        "name": "clab-test-spine1",
                        "container_id": "abc1",
                        "ipv4_address": "172.20.0.2/16",
                    },
                    {
                        "name": "clab-test-leaf1",
                        "container_id": "abc2",
                        "ipv4_address": "172.20.0.3/16",
                    },
                    {
                        "name": "clab-test-host1",
                        "container_id": "abc3",
                        "ipv4_address": "172.20.0.4/16",
                    },
                ]
            }
        )
        mock_subprocess.run.side_effect = [
            MagicMock(returncode=0),
            MagicMock(returncode=0, stdout=inspect_output),
        ]
        deployed = NewContainerlabDeployer(mapping=clab_platform()).deploy(
            _stamp(_make_simple_bound())
        )
        host = next(n for n in deployed.nodes if n.name == "host1")
        assert host.fabric_ip != ""
        assert host.executor.type == "docker"

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_deploy_failure_raises(self, mock_subprocess):
        mock_subprocess.run.return_value = MagicMock(returncode=1, stderr="deploy failed")
        with pytest.raises(RuntimeError):
            NewContainerlabDeployer(mapping=clab_platform()).deploy(_stamp(_make_simple_bound()))

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_destroy_raises_on_nonzero_returncode(self, mock_subprocess, monkeypatch):
        """Destroy must raise when `containerlab destroy` fails.

        Regression test for audit B4 (containerlab_deployer.py:143):
        `_platform_destroy` previously did not check `returncode`, so a
        failed destroy left containers running silently. Subsequent
        deploys with the same topology name would fail or produce
        incorrect results.
        """
        from tests.unit.fake_docker import FakeDocker

        FakeDocker.of([]).install(monkeypatch)  # the owner check finds no running lab
        mock_subprocess.run.return_value = MagicMock(
            returncode=1, stderr="destroy failed: network busy"
        )
        deployer = NewContainerlabDeployer(mapping=clab_platform())
        deployed = DeployedTopology(
            name="test",
            platform="containerlab",
            state=DeploymentState.DEPLOYED,
            nodes=[],
            links=[],
            platform_stash={"containerlab": {"topo_file": "/tmp/test.yml"}},
        )
        with pytest.raises(RuntimeError, match="destroy"):
            deployer.destroy(deployed)

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_platform_mismatch_raises(self, mock_subprocess):
        bound = _make_simple_bound().model_copy(update={"platform": "physical"})
        with pytest.raises(ValueError, match="platform mismatch"):
            NewContainerlabDeployer(mapping=clab_platform()).deploy(bound)


class TestContainerlabViaDocker:
    """The Docker-image runner mounts the host's /etc/hosts except on macOS."""

    @pytest.mark.parametrize(("platform", "mounted"), [("linux", True), ("darwin", False)])
    def test_etc_hosts_mount_follows_the_platform(self, monkeypatch, platform, mounted):
        from fabricgym._infrastructure.fabric import containerlab_deployer

        monkeypatch.setattr(containerlab_deployer.sys, "platform", platform)
        with patch.object(containerlab_deployer, "subprocess") as mock_subprocess:
            deployer = NewContainerlabDeployer(mapping=clab_platform())
            deployer._use_docker = True
            deployer._run_clab(["destroy", "-t", "/tmp/t.clab.yaml"], topo_file="/tmp/t.clab.yaml")
        docker_cmd = mock_subprocess.run.call_args.args[0]
        assert ("/etc/hosts:/etc/hosts" in docker_cmd) is mounted
        assert docker_cmd[-3:] == ["destroy", "-t", "/tmp/t.clab.yaml"]


class TestContainerlabSudo:
    """Without a terminal sudo must never ask for a password."""

    @pytest.fixture(autouse=True)
    def _binary_run(self, monkeypatch):
        from fabricgym._infrastructure.fabric import containerlab_deployer as cd

        monkeypatch.setattr(cd.shutil, "which", lambda _n: "/usr/bin/containerlab")
        monkeypatch.setattr(cd.os, "getuid", lambda: 1000, raising=False)
        self.cd = cd
        self.mp = monkeypatch

    def _run(self, terminal: bool, result=None):
        self.mp.setattr(self.cd, "stdin_is_terminal", lambda: terminal)
        with patch.object(self.cd, "subprocess") as sp:
            sp.run.return_value = result or MagicMock(returncode=0, stderr="")
            deployer = NewContainerlabDeployer(mapping=clab_platform())
            deployer._run_clab(["destroy", "-t", "/t.yaml"], topo_file="/t.yaml")
        return sp.run.call_args.args[0]

    def test_containerlab_uses_sudo_n_without_terminal(self):
        assert self._run(False)[:3] == ["sudo", "-n", "containerlab"]

    def test_containerlab_plain_sudo_with_terminal(self):
        assert self._run(True)[:2] == ["sudo", "containerlab"]

    def test_password_required_names_the_fix(self):
        failed = MagicMock(returncode=1, stderr="sudo: a password is required")
        with pytest.raises(RuntimeError, match="passwordless sudo for containerlab"):
            self._run(False, failed)


def _clab_deploy(bound: BoundTopology) -> tuple[DeployedTopology, MagicMock, str]:
    """Deploy *bound* against a stubbed containerlab; return the deployed
    topology, the `AddressAllocator.allocate` spy, and the rendered clab YAML."""
    from fabricgym._infrastructure.fabric import addressing, containerlab_deployer

    rendered: list[str] = []
    real_render = containerlab_deployer.ContainerlabRenderer.render_full

    def _render(self, b, plan, **kwargs):
        out = real_render(self, b, plan, **kwargs)
        rendered.append(out.clab_yaml)
        return out

    with (
        patch.object(containerlab_deployer, "subprocess") as sp,
        patch.object(
            addressing.AddressAllocator,
            "allocate",
            autospec=True,
            side_effect=addressing.AddressAllocator.allocate,
        ) as alloc,
        patch.object(containerlab_deployer.ContainerlabRenderer, "render_full", _render),
    ):
        inspected = [{"name": f"clab-{bound.name}-{n.name}"} for n in bound.nodes]
        sp.run.side_effect = [
            MagicMock(returncode=0),
            MagicMock(returncode=0, stdout=json.dumps({bound.name: inspected})),
        ]
        deployed = NewContainerlabDeployer(mapping=clab_platform()).deploy(bound)
    return deployed, alloc, rendered[0]


def _l3_free_bound(**update) -> BoundTopology:
    """`_make_simple_bound()` with no address-templated commands, so it renders
    without an address plan."""
    bound = _make_simple_bound()
    nodes = [n.model_copy(update={"interface_config": {}}) for n in bound.nodes]
    return bound.model_copy(update={"nodes": nodes, **update})


class TestSiteAddressingModeOnContainerlab:
    """The allocator never runs at deploy, whatever the source, the site's
    `mode:` included: it runs only at `fabric build`
    (docs/site/contributing/design/addressing.md#invariants)."""

    def test_allocate_never_runs_the_allocator(self):
        bound = _make_simple_bound().model_copy(update={"addressing_source": "allocate"})
        bound = _stamp(bound)
        deployed, alloc, _ = _clab_deploy(bound)
        alloc.assert_not_called()
        assert {(n.name, i.name): i.ip for n in deployed.nodes for i in n.interfaces} == _STAMPED

    def test_site_mode_none_does_not_allocate(self):
        deployed, alloc, _ = _clab_deploy(_l3_free_bound(addressing_source="none"))
        alloc.assert_not_called()
        assert not any(i.has_l3() for n in deployed.nodes for i in n.interfaces)

    def test_site_mode_none_keeps_declared_ips_as_intent(self):
        """Declared link IPs on `none` are handed to plugins, never configured."""
        bound = _l3_free_bound(addressing_source="none")
        host = next(n for n in bound.nodes if n.name == "host1")
        iface = host.interfaces[0].model_copy(update={"ip": "198.51.100.2", "prefix_len": 24})
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"interfaces": [iface]}) if n is host else n
                    for n in bound.nodes
                ]
            }
        )
        deployed, _, _ = _clab_deploy(bound)
        deployed_host = next(n for n in deployed.nodes if n.name == "host1")
        assert not deployed_host.interfaces[0].has_l3()
        assert deployed.addressing is not None
        assert [(x.node, x.ip) for x in deployed.addressing.links] == [("host1", "198.51.100.2")]

    def test_site_mode_adopt_takes_the_plan_from_the_bound(self):
        bound = _make_simple_bound().model_copy(update={"addressing_source": "adopt"})
        addressed = {
            ("spine1", "eth1"): "192.0.2.0",
            ("leaf1", "eth1"): "192.0.2.1",
            ("leaf1", "eth2"): "198.51.100.1",
            ("host1", "eth1"): "198.51.100.2",
        }
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(
                        update={
                            "interfaces": [
                                i.model_copy(
                                    update={"ip": addressed[(n.name, i.name)], "prefix_len": 31}
                                )
                                for i in n.interfaces
                            ]
                        }
                    )
                    for n in bound.nodes
                ]
            }
        )
        deployed, alloc, clab_yaml = _clab_deploy(bound)
        alloc.assert_not_called()
        got = {(n.name, i.name): i.ip for n in deployed.nodes for i in n.interfaces}
        assert got == addressed
        assert "ip addr add 198.51.100.2/31 dev eth1" in clab_yaml

    def test_allocate_keeps_the_addresses_build_stamped(self):
        """Build allocated from the platform overlaid with the spec's own pools
        and explicit `addressing.links`; deploy must push those addresses, not
        re-allocate from the platform file's pools alone."""
        bound = _stamp(_make_simple_bound())
        deployed, alloc, clab_yaml = _clab_deploy(bound)
        alloc.assert_not_called()
        got = {(n.name, i.name): i.ip for n in deployed.nodes for i in n.interfaces}
        assert got == _STAMPED
        assert "ip addr add 198.51.100.2/31 dev eth1" in clab_yaml
        host = next(n for n in deployed.nodes if n.name == "host1")
        assert host.fabric_ip == "198.51.100.2"

    def test_unaddressed_template_is_refused_on_allocate(self):
        """The allocator runs only at build, so an allocate bound with no
        address for an `{ip}` command is refused by name, not re-allocated."""
        bound = _make_simple_bound().model_copy(update={"addressing_source": "allocate"})
        with pytest.raises(DeployValidationHalt, match=r"host1:eth1") as exc_info:
            _clab_deploy(bound)
        assert "allocate" in str(exc_info.value)
        assert "fabric build" in str(exc_info.value)

    def test_unaddressed_template_is_refused_off_allocate(self):
        """An `{ip}` command with no address to fill it would push
        `ip addr add / dev eth1`; refuse and name the interfaces instead."""
        bound = _make_simple_bound().model_copy(update={"addressing_source": "none"})
        with pytest.raises(DeployValidationHalt, match=r"host1:eth1") as exc_info:
            _clab_deploy(bound)
        assert "none" in str(exc_info.value)


class TestDeployStampsOwnershipLabels:
    def test_rendered_file_carries_this_installations_labels(self):
        import yaml

        from fabricgym._config.installation.identity import current_identity

        _, _, clab_yaml = _clab_deploy(_l3_free_bound())
        labels = yaml.safe_load(clab_yaml)["topology"]["defaults"]["labels"]
        assert labels == current_identity().labels()

    def test_labels_stay_out_of_the_bound_hash(self):
        bound = _l3_free_bound()
        before = bound.content_hash()
        deployed, _, _ = _clab_deploy(bound)
        assert deployed.bound_source_hash == before == bound.content_hash()


@patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
def test_deploy_reads_containerlab_077_inspect_output(mock_subprocess):
    containers = [
        {"name": f"clab-test-{n}", "ipv4_address": f"172.20.20.{i}/24", "lab_name": "test"}
        for i, n in enumerate(["spine1", "leaf1", "host1"], start=2)
    ]
    mock_subprocess.run.side_effect = [
        MagicMock(returncode=0),
        MagicMock(returncode=0, stdout=json.dumps({"test": containers})),
    ]
    deployed = NewContainerlabDeployer(mapping=clab_platform()).deploy(_stamp(_make_simple_bound()))
    assert {n.name: n.control_address for n in deployed.nodes} == {
        "spine1": "172.20.20.2",
        "leaf1": "172.20.20.3",
        "host1": "172.20.20.4",
    }
    assert [c["name"] for c in deployed.platform_stash["containerlab"]["containers"]] == [
        c["name"] for c in containers
    ]


@patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
def test_deploy_fails_when_inspect_reports_no_container_for_a_node(mock_subprocess):
    mock_subprocess.run.side_effect = [
        MagicMock(returncode=0),
        MagicMock(returncode=0, stdout=json.dumps({"test": [{"name": "clab-test-spine1"}]})),
    ]
    with pytest.raises(
        RuntimeError, match=r"containerlab inspect reported no container for: host1, leaf1"
    ):
        NewContainerlabDeployer(mapping=clab_platform()).deploy(_stamp(_make_simple_bound()))


def _unpublished_sonic_platform():
    """`clab_platform()` with the sonic kind marked unpublished, as the
    SONiC NOS ships it."""
    from fabricgym._domain.fabric.platform import KindMapping

    platform = clab_platform()
    kinds = dict(platform.kind_mappings)
    kinds["sonic"] = KindMapping(
        image_template="docker-sonic-vs:{nos_version}",
        image_source="Load {image} from branch {nos_version}.",
        config_method="exec",
        telemetry="none",
    )
    return platform.model_copy(update={"kind_mappings": kinds})


class TestUnpublishedImages:
    def test_missing_unpublished_image_halts_with_the_source(self, monkeypatch):
        from fabricgym._infrastructure.fabric import containerlab_deployer as cd

        checked: list[str] = []

        def missing(image: str) -> bool:
            checked.append(image)
            return True

        monkeypatch.setattr(cd, "_local_image_missing", missing)
        with patch.object(cd, "subprocess") as sp:
            with pytest.raises(DeployValidationHalt) as exc:
                NewContainerlabDeployer(mapping=_unpublished_sonic_platform()).deploy(
                    _stamp(_make_simple_bound())
                )
            sp.run.assert_not_called()  # containerlab never started
        message = str(exc.value)
        assert "docker-sonic-vs:202305 (nodes leaf1, spine1)" in message
        assert "Load docker-sonic-vs:202305 from branch 202305." in message
        assert "nos: ..." in message
        # One check per image, and none for kinds without an image_source.
        assert checked == ["docker-sonic-vs:202305"]

    def test_loaded_unpublished_image_deploys(self, monkeypatch):
        from fabricgym._infrastructure.fabric import containerlab_deployer as cd

        monkeypatch.setattr(cd, "_local_image_missing", lambda _image: False)
        with patch.object(cd, "subprocess") as sp:
            sp.run.side_effect = [
                MagicMock(returncode=0),
                MagicMock(
                    returncode=0,
                    stdout=json.dumps(
                        {"test": [{"name": f"clab-test-{n}"} for n in ("spine1", "leaf1", "host1")]}
                    ),
                ),
            ]
            deployed = NewContainerlabDeployer(mapping=_unpublished_sonic_platform()).deploy(
                _stamp(_make_simple_bound())
            )
        assert deployed.state == DeploymentState.DEPLOYED


class TestLocalImageMissing:
    def _missing(self, monkeypatch, *, docker: bool, returncode: int = 0, stderr: str = ""):
        from fabricgym._infrastructure.fabric import containerlab_deployer as cd

        monkeypatch.setattr(cd.shutil, "which", lambda _n: "/usr/bin/docker" if docker else None)
        with patch.object(cd, "subprocess") as sp:
            sp.run.return_value = MagicMock(returncode=returncode, stderr=stderr)
            return cd._local_image_missing("img:1")

    def test_docker_says_no_such_image(self, monkeypatch):
        assert self._missing(
            monkeypatch, docker=True, returncode=1, stderr="Error: No such image: img:1"
        )

    def test_image_present(self, monkeypatch):
        assert not self._missing(monkeypatch, docker=True)

    def test_other_docker_failure_is_not_evidence(self, monkeypatch):
        assert not self._missing(
            monkeypatch,
            docker=True,
            returncode=1,
            stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
        )

    def test_no_docker_cli(self, monkeypatch):
        assert not self._missing(monkeypatch, docker=False)


def test_shipped_sonic_image_sources_follow_nos_version():
    """The SONiC NOS's image_source is a template: the version comes from the
    node, never from the file."""
    from fabricgym._domain.fabric.platform import KindMapping
    from fabricgym._infrastructure.fabric.nos_registry import package_kind_mappings

    for kind in ("sonic", "sonic-vm"):
        km = KindMapping(**package_kind_mappings("fabricgym.sonic")["containerlab"][kind])
        source = km.resolve_image_source("209912")
        assert source is not None
        assert "branchName=209912" in source
        assert km.resolve_image("209912") in source
        assert "2025" not in source


def test_containerlab_scaffold_hint_names_no_version():
    from fabricgym._infrastructure.fabric.deployers import _CONTAINERLAB_HINT

    assert "docker-sonic-vs" in _CONTAINERLAB_HINT
    assert "nos: linux" in _CONTAINERLAB_HINT
    assert "2025" not in _CONTAINERLAB_HINT
