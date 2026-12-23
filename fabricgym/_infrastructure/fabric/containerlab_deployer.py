from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.platform import ContainerlabSsh, PlatformMapping
from fabricgym._infrastructure.fabric.addressing import (
    AddressPlan,
    address_plan_from_bound,
    declared_addressing_from_bound,
    effective_addressing_source,
)
from fabricgym._infrastructure.fabric.bound_validation import check_kinds_mapped
from fabricgym._infrastructure.fabric.containerlab_renderer import (
    ContainerlabRenderer,
    clab_endpoint_names,
)
from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep
from fabricgym._infrastructure.fabric.protocols import PlatformDeployer
from fabricgym._utils.tty import stdin_is_terminal

logger = structlog.get_logger(__name__)

CONTAINERLAB_IMAGE = "ghcr.io/srl-labs/clab:0.77.0"


_ADDRESS_FIELDS = ("{ip}", "{prefix_len}")


def _refuse_unfillable_interface_config(
    bound: BoundTopology, plan: AddressPlan, source: str
) -> None:
    """Refuse interface commands that need an address the plan does not have.

    The plan holds only what the bound carries (`allocate`, `adopt`) or
    nothing (`none`), so `ip addr add {ip}/{prefix_len}` would render as
    `ip addr add / dev eth1`. Name every such interface instead. Raised
    before containerlab starts anything, so it is a DeployValidationHalt.
    """
    unfillable: list[str] = []
    for node in bound.nodes:
        if node.config_mode == "verbatim":
            continue
        for iface in node.interfaces:
            templates = node.interface_config.get(iface.name, [])
            needs_own = any(f in t for t in templates for f in _ADDRESS_FIELDS)
            needs_peer = any("{peer_ip}" in t for t in templates)
            if (needs_own and plan.get_ip(node.name, iface.name) is None) or (
                needs_peer and plan.get_ip(iface.peer, iface.peer_port) is None
            ):
                unfillable.append(f"{node.name}:{iface.name}")
    if unfillable:
        if source == "allocate":
            raise DeployValidationHalt(
                "Interface commands need addresses this allocate deploy does not have "
                f"(the bound carries none for): {', '.join(unfillable)}. The allocator "
                "runs only at build; rebuild the bound (`fabric build`)."
            )
        raise DeployValidationHalt(
            f"Interface commands need addresses this addressing source: {source} deploy "
            f"does not have: {', '.join(unfillable)}. Use profiles without address "
            "templates for this site, populate the bound (`fabric adopt --apply`), or "
            "set the site's `addressing.mode` to allocate and rebuild."
        )


def deploy_tmp_dir() -> Path:
    """Where rendered clab files are written: ``tmp/`` in the installation's bootstrap directory."""
    from fabricgym._config.installation.api import current

    return current().bootstrap_dir / "tmp"


def run_containerlab(
    args: list[str], topo_file: str, *, timeout: int = 300, use_docker: bool | None = None
) -> subprocess.CompletedProcess:
    """Run ``containerlab <args>`` for ``topo_file``: the binary when it is on
    PATH, else the containerlab image with the file's directory mounted at the
    same absolute path. ``use_docker`` overrides that choice."""
    if use_docker is None:
        use_docker = not shutil.which("containerlab")
    if use_docker:
        topo_path = Path(topo_file).resolve()
        topo_dir = str(topo_path.parent)
        # containerlab writes node names into /etc/hosts on deploy and removes
        # them on destroy. Docker Desktop on macOS mounts the host's
        # root-owned file without write access, so `destroy` removes the
        # containers and then exits 1, and the Mac cannot reach the node
        # addresses inside Docker's VM anyway. There, leave containerlab its
        # own throwaway /etc/hosts.
        hosts_mount = [] if sys.platform == "darwin" else ["-v", "/etc/hosts:/etc/hosts"]
        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "--privileged",
            "--network",
            "host",
            "--pid",
            "host",
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            "-v",
            "/var/run/netns:/var/run/netns",
            *hosts_mount,
            "-v",
            "/var/lib/docker/containers:/var/lib/docker/containers",
            "-v",
            f"{topo_dir}:{topo_dir}",
            "-w",
            topo_dir,
            CONTAINERLAB_IMAGE,
            "containerlab",
        ] + args
        logger.debug("running_clab_docker", command=" ".join(docker_cmd))
        return subprocess.run(docker_cmd, capture_output=True, text=True, timeout=timeout)
    else:
        need_sudo = hasattr(os, "getuid") and os.getuid() != 0
        # Without a terminal sudo cannot ask for a password and would wait
        # on whatever stdin is; -n makes it fail instead.
        no_terminal = not stdin_is_terminal()
        sudo = ["sudo", "-n"] if no_terminal else ["sudo"]
        cmd = (sudo + ["containerlab"] if need_sudo else ["containerlab"]) + args
        logger.debug("running_clab_binary", command=" ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if (
            need_sudo
            and no_terminal
            and result.returncode != 0
            and "password is required" in (result.stderr or "")
        ):
            raise RuntimeError(
                "containerlab needs sudo and no terminal is available to ask for a "
                "password: configure passwordless sudo for containerlab, or run "
                "from a terminal."
            )
        return result


def inspect_containers(stdout: str, lab_name: str) -> list[dict]:
    """The containers in ``containerlab inspect --format json`` output.

    Older containerlab prints ``{"containers": [...]}``; 0.77 keys the list by
    lab, ``{"<lab name>": [...]}``. Take the lab's own list, else every list
    in the output (a key that differs from the lab name, a suffixed one, say).
    """
    data = json.loads(stdout or "{}")
    if isinstance(data, list):
        return [c for c in data if isinstance(c, dict)]
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("containers"), list):
        lists = [data["containers"]]
    elif isinstance(data.get(lab_name), list):
        lists = [data[lab_name]]
    else:
        lists = [v for v in data.values() if isinstance(v, list)]
    return [c for group in lists for c in group if isinstance(c, dict)]


def _local_image_missing(image: str) -> bool:
    """True only when the local Docker says it has no such image.

    Any other outcome (no docker CLI, the daemon down, an unexpected error)
    is not evidence the image is missing: containerlab reports those itself.
    """
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, text=True, timeout=30
    )
    return result.returncode != 0 and "no such image" in result.stderr.lower()


def _refuse_unpublished_images(bound: BoundTopology, mapping: PlatformMapping) -> None:
    """Halt when a node needs an image no registry publishes and it is not loaded.

    Containerlab would try to pull it and fail with "pull access denied ...
    may require 'docker login'", which points the wrong way. A kind mapping's
    ``image_source`` says how to obtain its image; only those images are
    checked, since anything else containerlab can pull.
    """
    needed: dict[str, tuple[str, list[str]]] = {}
    for node in bound.nodes:
        km = mapping.kind_mappings.get(node.kind)
        if km is None:
            continue
        source = km.resolve_image_source(node.nos_version)
        image = km.resolve_image(node.nos_version)
        if source is None or image is None:
            continue
        needed.setdefault(image, (source, []))[1].append(node.name)
    missing = [
        (img, src, nodes) for img, (src, nodes) in needed.items() if _local_image_missing(img)
    ]
    if not missing:
        return
    parts = [
        f"Image {img} (nodes {', '.join(sorted(nodes))}) is not in the local Docker, "
        f"and no registry publishes it. {src}"
        for img, src, nodes in missing
    ]
    parts.append(
        "Or give these roles another NOS in the fabric spec "
        "(roles: <role>: { nos: ... }) and rebuild it (`fabric build`)."
    )
    raise DeployValidationHalt("\n\n".join(parts))


def clab_ssh_credential(access: ContainerlabSsh) -> PasswordCredential:
    """The login a containerlab SSH node's kind mapping ships with."""
    return PasswordCredential(username=access.username, password=access.password)


class NewContainerlabDeployer(PlatformDeployer):
    def __init__(self, mapping: PlatformMapping, config_dirs: list[Path] | None = None) -> None:
        self._mapping = mapping
        self._renderer = ContainerlabRenderer(mapping, config_dirs)
        self._use_docker = not shutil.which("containerlab")
        if self._use_docker:
            logger.info("containerlab_via_docker", image=CONTAINERLAB_IMAGE)
        else:
            logger.info("containerlab_via_binary")

    def _run_clab(
        self, args: list[str], topo_file: str, timeout: int = 300
    ) -> subprocess.CompletedProcess:
        """Run containerlab command via binary or Docker image."""
        return run_containerlab(args, topo_file, timeout=timeout, use_docker=self._use_docker)

    def deploy(self, bound: BoundTopology) -> DeployedTopology:
        if bound.platform != self._mapping.name:
            raise ValueError(
                f"platform mismatch: BoundTopology targets '{bound.platform}' but deployer is '{self._mapping.name}'"
            )
        # The site's `mode:`, recorded at build, wins over the platform's
        # `source`. The allocator runs only at build: on `allocate` and
        # `adopt` the plan is whatever the bound carries.
        from fabricgym._infrastructure.fabric.bound_validation import (
            validate_bundles,
            validate_counter_poll,
            validate_qos_vocabulary,
            validate_strict_convergence,
        )

        validate_bundles(bound, deployer="containerlab")
        validate_strict_convergence(bound)
        validate_qos_vocabulary(bound)
        validate_counter_poll(bound)
        check_kinds_mapped(bound.nodes, self._mapping)
        source = effective_addressing_source(bound, self._mapping.addressing)
        plan = address_plan_from_bound(bound) if source in ("allocate", "adopt") else AddressPlan()
        _refuse_unfillable_interface_config(bound, plan, source)
        _refuse_unpublished_images(bound, self._mapping)
        from fabricgym._config.installation.identity import current_identity

        rendered = self._renderer.render_full(bound, plan, labels=current_identity().labels())
        # Write temp clab YAML to <bootstrap dir>/tmp/ — Docker-accessible.
        tmp_dir = deploy_tmp_dir()
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".clab.yaml", delete=False, dir=str(tmp_dir)
        ) as f:
            f.write(rendered.clab_yaml)
            clab_path = Path(f.name)
        # Write startup-config files for vrnetlab nodes (NX-OS, etc.)
        for cfg_path, cfg_body in rendered.startup_configs.items():
            full_path = clab_path.parent / cfg_path
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_text(cfg_body)

        result = self._run_clab(["deploy", "-t", str(clab_path)], topo_file=str(clab_path))
        if result.returncode != 0:
            raise RuntimeError(f"containerlab deploy failed: {result.stderr}")

        inspect_result = self._run_clab(
            ["inspect", "-t", str(clab_path), "-f", "json"], topo_file=str(clab_path), timeout=60
        )
        if inspect_result.returncode != 0:
            raise RuntimeError(f"containerlab inspect failed: {inspect_result.stderr}")

        containers = inspect_containers(inspect_result.stdout, bound.name)
        container_map = self._build_container_map(bound.name, containers)
        missing = sorted(n.name for n in bound.nodes if n.name not in container_map)
        if missing:
            # Without its container a node has no management address: SSH,
            # gNMI and cleanup would all act on nothing.
            raise RuntimeError(
                f"containerlab inspect reported no container for: {', '.join(missing)} "
                f"(lab {bound.name!r}, topology {clab_path})"
            )
        deployed_nodes = self._build_deployed_nodes(bound, plan, container_map)
        self._configure_ssh_nodes(bound, plan, deployed_nodes)
        deployed_links = [
            DeployedLink(
                src_node=lk.src_node,
                src_port=lk.src_port,
                dst_node=lk.dst_node,
                dst_port=lk.dst_port,
            )
            for lk in bound.links
        ]
        return DeployedTopology(
            name=bound.name,
            state=DeploymentState.DEPLOYED,
            platform=bound.platform,
            deployer="containerlab",
            deployed_at=datetime.now(timezone.utc).isoformat(),
            nodes=deployed_nodes,
            links=deployed_links,
            measured_bandwidth_gbps=None,
            platform_stash={
                "containerlab": {
                    "lab_name": bound.name,
                    "topo_file": str(clab_path),
                    "containers": containers,
                    # NOS port -> container-side link endpoint, where they differ
                    # (clab-link acts on the endpoint).
                    "endpoints": clab_endpoint_names(bound, self._mapping),
                }
            },
            addressing=declared_addressing_from_bound(bound, source),
            bound_source_hash=bound.content_hash(),
            plugins=bound.plugins,
            site_dir=bound.site_dir,
        )

    def plan_destroy(
        self,
        deployed: DeployedTopology,
        credentials: CredentialStore | None,
        *,
        force: bool = False,
    ) -> list[DestroyStep]:
        return [step for step, _ in self._planned_destroy(deployed)]

    def _planned_destroy(self, deployed: DeployedTopology) -> list[tuple[DestroyStep, str | None]]:
        """Each step paired with what it acts on: the lab name for
        ``verify-owner``, the topology file for ``remove-lab``."""
        stash = deployed.platform_stash.get("containerlab", {})
        topo_file = stash.get("topo_file")
        if not topo_file:
            return [
                (
                    DestroyStep(
                        node=None,
                        action="skip",
                        summary=(
                            "No containerlab lab is recorded "
                            "(platform_stash.containerlab.topo_file is missing), so nothing "
                            "will be removed; cleanup only marks this deployed file destroyed."
                        ),
                    ),
                    None,
                )
            ]
        lab = stash.get("lab_name") or deployed.name
        names = [str(c.get("name")) for c in stash.get("containers") or [] if c.get("name")]
        if not names:
            # The stash's inspect list can be empty (a known limitation); every node
            # records its container on its executor too.
            names = [
                str(cid)
                for node in deployed.nodes
                if (cid := getattr(node.executor, "container_id", None))
            ]
        containers = ", ".join(names) if names else "none recorded"
        return [
            (
                DestroyStep(
                    node=None,
                    action="verify-owner",
                    summary=(
                        f"Checks that lab '{lab}''s running containers are this "
                        "installation's (by their fabricgym.bootstrap label, or for an older "
                        "lab, a clab-topo-file under this installation's tmp/), and refuses, "
                        "naming their owner, if they are not. No running containers passes."
                    ),
                ),
                lab,
            ),
            (
                DestroyStep(
                    node=None,
                    action="remove-lab",
                    summary=(
                        f"Removes containerlab lab '{lab}' and its containers "
                        f"({containers}) with `containerlab destroy -t {topo_file}`."
                    ),
                ),
                topo_file,
            ),
        ]

    def _platform_destroy(self, deployed: DeployedTopology, *, force: bool = False) -> None:
        for step, target in self._planned_destroy(deployed):
            self._execute_step(step, target)

    def _execute_step(self, step: DestroyStep, target: str | None) -> None:
        if step.action == "verify-owner" and target is not None:
            # The step's argument is the lab name. --force does not reach here:
            # it never overrides the owner check.
            from fabricgym._config.installation.identity import current_identity
            from fabricgym._infrastructure.fabric.lab_ownership import verify_lab_owner

            verify_lab_owner(current_identity(), target)
            return
        if step.action != "remove-lab" or target is None:
            # skip: no lab recorded, so nothing to remove; destroy has always
            # done nothing here (and still marks the file destroyed).
            return
        result = self._run_clab(["destroy", "-t", target], topo_file=target, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(
                f"containerlab destroy failed (rc={result.returncode}): {result.stderr}"
            )

    # Seams for tests; the defaults talk to Docker, SSH and the clock.
    def _container_health(self, container: str) -> str:
        """The container's Docker health status, or "none" when it has no check."""
        result = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                container,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.stdout.strip() if result.returncode == 0 else "unknown"

    def _ssh_executor(self, host: str, credential: PasswordCredential) -> Any:
        from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor

        return ManagedSSHExecutor(host=host, credential=credential)

    def _sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def _monotonic(self) -> float:
        return time.monotonic()

    def _configure_ssh_nodes(
        self, bound: BoundTopology, plan: AddressPlan, deployed_nodes: list[DeployedNode]
    ) -> None:
        """Configure every `config_method: ssh` node: wait until it is up, run its
        kind's prepare commands, then its own rendered configuration, over SSH.

        Raises RuntimeError naming the node when it never becomes ready or a
        command fails; the containers stay up for `fabricgym cleanup fabric`.
        """
        deployed = {n.name: n for n in deployed_nodes}
        for bnode in bound.nodes:
            mapping = self._mapping.kind_mappings.get(bnode.kind)
            if mapping is None or mapping.config_method != "ssh":
                continue
            if mapping.ssh is None:
                raise ValueError(
                    f"kind '{bnode.kind}' has config_method 'ssh' on containerlab platform "
                    f"'{self._mapping.name}' but no `ssh:` block (login, prepare commands)"
                )
            node = deployed[bnode.name]
            container = str((node.executor.model_extra or {}).get("container_id", ""))
            access = mapping.ssh
            executor = self._wait_until_ready(bnode.name, container, node.control_address, access)
            try:
                commands = access.prepare_commands + self._renderer.resolve_node_commands(
                    bnode, plan, bound
                )
                for command in commands:
                    if access.sudo and not command.startswith("sudo "):
                        command = f"sudo {command}"
                    logger.info("clab_ssh_command", node=bnode.name, command=command)
                    result = executor.execute_single(command, timeout=access.ready_timeout_s)
                    if result.returncode != 0:
                        detail = (result.stderr or result.stdout or "").strip()
                        raise RuntimeError(
                            f"{bnode.name}: command failed (exit {result.returncode}): "
                            f"{command}" + (f"\n{detail}" if detail else "")
                        )
            finally:
                executor.close()

    def _wait_until_ready(
        self, name: str, container: str, host: str, access: ContainerlabSsh
    ) -> Any:
        """Wait for Docker health, then SSH; return a connected executor."""
        if not host:
            raise RuntimeError(
                f"{name}: containerlab reported no management address for container "
                f"{container}, so there is no host to reach over SSH"
            )
        timeout = access.ready_timeout_s
        deadline = self._monotonic() + timeout
        while (status := self._container_health(container)) not in ("healthy", "none"):
            if self._monotonic() >= deadline:
                raise RuntimeError(
                    f"{name}: container {container} not healthy after {timeout} s "
                    f"(last status: {status})"
                )
            self._sleep(5)
        executor = self._ssh_executor(host, clab_ssh_credential(access))
        while True:
            try:
                if executor.execute_single("true", timeout=30).returncode == 0:
                    return executor
            except Exception as exc:  # noqa: BLE001 - retried until the deadline
                logger.debug("clab_ssh_not_ready", node=name, error=str(exc))
            if self._monotonic() >= deadline:
                executor.close()
                raise RuntimeError(f"{name}: SSH at {host} did not answer within {timeout} s")
            self._sleep(5)

    def _build_container_map(self, topo_name: str, containers: list[dict]) -> dict[str, dict]:
        cmap: dict[str, dict] = {}
        prefix = f"clab-{topo_name}-"
        for c in containers:
            name = c.get("name", "")
            if name.startswith(prefix):
                cmap[name[len(prefix) :]] = c
        return cmap

    def _build_deployed_nodes(
        self,
        bound: BoundTopology,
        plan: AddressPlan,
        container_map: dict[str, dict],
    ) -> list[DeployedNode]:
        nodes = []
        for bnode in bound.nodes:
            container = container_map.get(bnode.name, {})
            container_id = container.get("name", f"clab-{bound.name}-{bnode.name}")
            control_address_raw = container.get("ipv4_address", "")
            control_address = (
                control_address_raw.split("/")[0]
                if "/" in control_address_raw
                else control_address_raw
            )
            fabric_ip = plan.fabric_ip(bnode.name)
            interfaces = [
                DeployedInterface(
                    name=bi.name,
                    ip=plan.get_ip(bnode.name, bi.name),
                    prefix_len=plan.get_prefix_len(bnode.name, bi.name),
                    peer=bi.peer,
                    peer_port=bi.peer_port,
                    peer_ip=plan.get_ip(bi.peer, bi.peer_port),
                    l1_speed_mode=bi.l1_speed_mode,
                )
                for bi in bnode.interfaces
            ]
            nodes.append(
                DeployedNode(
                    name=bnode.name,
                    role=bnode.role,
                    tier=bnode.tier,
                    group=bnode.group,
                    profile=bnode.profile,
                    kind=bnode.kind,
                    nos_version=bnode.nos_version,
                    fabric_ip=fabric_ip,
                    control_address=control_address,
                    interfaces=interfaces,
                    executor=ExecutorConfig.model_validate(
                        {"type": "docker", "container_id": container_id}
                    ),
                    gnmi=bnode.gnmi,
                    telemetry=bnode.telemetry,
                )
            )
        return nodes
