"""The deployers core ships, by name, and what each one needs.

A platform file names its deployer (`deployer:`, see
`PlatformMapping.deployer_name`); this registry turns that name into a
`PlatformDeployer`. Callers ask a definition's `needs` instead of testing the
platform name, so a platform with any name gets the behaviour of the deployer
it names.

Internal for now: the table is fixed, and no entry point feeds it. A public
seam would load further definitions into the same table, keyed by the same
names, so adding one later changes no platform, bound or deployed file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fabricgym._application.fabric_resolver import load_platform_mapping
from fabricgym._config.fabric_paths import FabricNameNotFound
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.platform import PlatformMapping, default_deployer_for
from fabricgym._infrastructure.fabric.protocols import PlatformDeployer

DeployerNeed = Literal["credentials", "inventory", "ssh_host"]
"""What a deployer needs from its caller.

- ``inventory``: the fabric runs on real devices, so build binds it to the
  site's inventory (the inventory matcher runs), and `fabric drift` applies.
- ``credentials``: deploy and cleanup need a credential store; without a
  label they fall back to the settings' ``credentials_file``.
- ``ssh_host``: deploy needs the one SSH host it configures.
"""


class DeployerNotFound(ValueError):
    """A platform names a deployer that this install does not provide."""


class DeployerNeedMissing(ValueError):
    """A deployer was asked for without something its definition needs."""


@dataclass
class DeployerContext:
    """What a deployer factory is built from.

    The platform file is read on first use of `mapping()`, so a deployer
    that never reads it (one that only needs `ssh_host`) does not depend on
    the file being present.
    """

    platform_name: str
    read_dirs: list[Path]
    credential_store: CredentialStore | None = None
    ssh_host: str | None = None
    _mapping: PlatformMapping | None = field(default=None, repr=False)

    def mapping(self) -> PlatformMapping:
        """The platform file, resolved across `read_dirs` and parsed once."""
        if self._mapping is None:
            self._mapping = load_platform_mapping(self.platform_name, self.read_dirs)
        return self._mapping


@dataclass(frozen=True)
class DeployerDefinition:
    name: str
    description: str
    factory: Callable[[DeployerContext], PlatformDeployer]
    needs: frozenset[DeployerNeed] = frozenset()
    reads_platform_file: bool = True
    """False for a deployer built from its needs alone; it then works
    without the platform file (cleanup of an older deployed file, say)."""
    realizes_nodes_from_kind_mappings: bool = False
    """True for a deployer that realizes a node from its kind's mapping
    (containerlab: the mapping is the node's image and containerlab kind), so
    a node whose kind has no mapping fails at build
    (`bound_validation.check_kinds_mapped`). False where an unmapped kind is
    legitimate: the physical deployer configures a node through its kind's
    driver and skips a traffic-generator chassis (`ixos`, which physical-l2
    leaves unmapped on purpose), and nic-host reads no kind mappings."""
    scaffold_body: str = ""
    """Active YAML lines `fabric init --where <platform>` writes into the fabric
    scaffold after ``size:`` and before the hint: what a fresh fabric for this
    deployer should set to work out of the box."""
    site_hint: str = ""
    """Commented lines `fabric init --where <platform>` appends to the fabric
    scaffold; ``{where}`` and ``{name}`` are filled in."""
    deploy_failure_hint: str = ""
    """What a deploy that failed partway may have left behind, and how to
    recover. Printed after the error; deploys are not rolled back."""

    def render_site_hint(self, *, where: str, name: str) -> list[str]:
        """The hint lines for one scaffold (empty when there is no hint)."""
        text = self.site_hint.replace("{where}", where).replace("{name}", name)
        return text.splitlines()

    def check(self, ctx: DeployerContext) -> None:
        """Raise `DeployerNeedMissing` when `ctx` lacks something this deployer needs."""
        if "ssh_host" in self.needs and ctx.ssh_host is None:
            raise DeployerNeedMissing(
                f"{ctx.platform_name} deploy requires ssh_host (pass --ssh-host, or set "
                f"ssh_host: in the site file and rebuild)."
            )
        if "credentials" in self.needs and ctx.credential_store is None:
            raise DeployerNeedMissing(
                "Physical platform requires a credentials file. "
                "Set credentials_file in fabricgym.yaml or pass --credentials."
            )

    def build(self, ctx: DeployerContext) -> PlatformDeployer:
        # The platform file first: a missing or misplaced file is the error
        # to report even when a need is also missing.
        if self.reads_platform_file:
            ctx.mapping()
        self.check(ctx)
        return self.factory(ctx)


def _containerlab(ctx: DeployerContext) -> PlatformDeployer:
    from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer

    return NewContainerlabDeployer(mapping=ctx.mapping(), config_dirs=ctx.read_dirs)


def _physical(ctx: DeployerContext) -> PlatformDeployer:
    from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

    mapping = ctx.mapping()
    assert ctx.credential_store is not None  # checked by DeployerDefinition.check
    return PhysicalPlatformDeployer(
        mapping=mapping, credential_store=ctx.credential_store, config_dirs=ctx.read_dirs
    )


def _nic_host(ctx: DeployerContext) -> PlatformDeployer:
    from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

    assert ctx.ssh_host is not None  # checked by DeployerDefinition.check
    # The file is optional here (cleanup of an older deployed file works
    # without it), but when present its `source: none` must be honoured.
    try:
        platform_source: str | None = ctx.mapping().addressing.source
    except FabricNameNotFound:
        platform_source = None
    return NicHostDeployer(ssh_host=ctx.ssh_host, platform_source=platform_source)


# Linux switches need no image beyond the ones containerlab pulls, so a fresh
# fabric deploys as it stands. The platform's own default is sonic, whose
# image no registry publishes (the deploy halts with how to load it).
_CONTAINERLAB_BODY = """\
roles:
  spine: { nos: linux }
  leaf: { nos: linux }"""

_CONTAINERLAB_HINT = """\
# Switches run Linux with bird-bgp; hosts run Linux; the local site
# (containerlab) allocates addressing from 10.0.0.0/16.
#
# For SONiC switches set nos: sonic (docker-sonic-vs, which no registry
# publishes: load it into Docker once first; the Fabric guide's
# containerlab section has the steps, and the deploy prints them if it is
# missing) or nos: sonic-vm (full SONiC with gNMI, about 4 GB of RAM per
# switch, an image you build with vrnetlab).
#
# Add per-role settings in the braces above, e.g.
#   leaf: { nos: linux, mtu: 9216 }
# Uncomment and edit to change addressing:
#
# addressing:
#   fabric_base: 10.0.0.0/16
#
# To target lab hardware instead of containerlab,
# author a site file (fabric/sites/<site>.yaml) with:
# site: <site>
# where: physical              # any platform: fabricgym fabric list platforms
# then: fabricgym fabric build {name} --site <site>"""

_PHYSICAL_HINT = """\
# Optional per-role NOS config (omit to accept defaults):
# roles:
#   spine: { nos: sonic }
#   leaf:
#     nos: sonic

# Physical fabrics pair with a site file naming real hostnames,
# credentials, and gNMI telemetry wiring. Save this skeleton as
# fabric/sites/<site>.yaml, fill it in, then run
# `fabricgym fabric discover {name} --site <site>` for cables, and
# `fabricgym fabric build {name} --site <site>` to resolve.
#
# site: <site>
# where: {where}
# inventory:
#   credentials: my-creds       # a credential_ref name; see fabric/credentials/
#   spines: [spine-a.lab, spine-b.lab]
#   leaves: [leaf-a.lab, leaf-b.lab]
#   chassis: { kind: keysight-aresone, host: aresone1.lab, credentials: chassis-admin }
#                               # only for a traffic-generator chassis (L2 platforms)
#   cables: [ ... ]             # or populate via `fabricgym fabric discover`
# nodes:
#   leaf1:
#     # gNMI telemetry; credential_ref names a gnmi_mtls credential.
#     # Use tls_mode: mtls-verify only if that credential sets ca_cert_path.
#     gnmi: { port: 8080, tls_mode: mtls-skip-verify, credential_ref: my-mtls }"""

_NIC_HOST_HINT = """\
# {where} deploys to the NICs of one Linux host over SSH. Site file carries:
# site: <site>
# where: {where}
# ssh_host: <host>             # or pass --ssh-host at deploy time"""


# Containers a failed deploy started carry this installation's labels (the
# renderer stamps them before `containerlab deploy`), so `cleanup fabric`
# without -t finds them.
_CONTAINER_RECOVERY = (
    "Containers it started may still be running: "
    "`fabricgym cleanup fabric` removes this installation's labs."
)
_DEVICE_RECOVERY = (
    "Devices configured before the failure keep their new configuration; "
    "redeploy, or restore their saved configuration."
)


DEPLOYERS: dict[str, DeployerDefinition] = {
    d.name: d
    for d in (
        DeployerDefinition(
            name="containerlab",
            description="Containers on this host, wired by containerlab.",
            factory=_containerlab,
            realizes_nodes_from_kind_mappings=True,
            scaffold_body=_CONTAINERLAB_BODY,
            site_hint=_CONTAINERLAB_HINT,
            deploy_failure_hint=_CONTAINER_RECOVERY,
        ),
        DeployerDefinition(
            name="physical",
            description="Switches and hosts in a lab, configured over SSH.",
            factory=_physical,
            needs=frozenset({"inventory", "credentials"}),
            site_hint=_PHYSICAL_HINT,
            deploy_failure_hint=_DEVICE_RECOVERY,
        ),
        DeployerDefinition(
            name="nic-host",
            description="NICs of one Linux host, addressed over SSH.",
            factory=_nic_host,
            needs=frozenset({"ssh_host"}),
            reads_platform_file=False,
            site_hint=_NIC_HOST_HINT,
            deploy_failure_hint=_DEVICE_RECOVERY,
        ),
    )
}


def deployer_name_for(platform_name: str, read_dirs: list[Path]) -> str:
    """The deployer a platform uses: its file's `deployer:` (with the default
    rule applied), or the default rule alone when no platform file resolves.

    A platform file that is ambiguous across roots, or invalid, raises.
    """
    try:
        return load_platform_mapping(platform_name, read_dirs).deployer_name
    except FabricNameNotFound:
        return default_deployer_for(platform_name)


def get_deployer(name: str, *, platform_name: str) -> DeployerDefinition:
    """The definition registered as `name`, else `DeployerNotFound`."""
    try:
        return DEPLOYERS[name]
    except KeyError:
        if name == platform_name:
            raise DeployerNotFound(
                f"Unknown platform: '{platform_name}' names no deployer, and no deployer "
                f"has that name (known: {', '.join(sorted(DEPLOYERS))}). Set `deployer:` "
                f"in platforms/{platform_name}.yaml, or install the plugin that provides "
                f"the platform."
            ) from None
        raise DeployerNotFound(
            f"platform '{platform_name}' names deployer '{name}', which this install "
            f"does not provide (known: {', '.join(sorted(DEPLOYERS))}). Install the "
            f"plugin that provides it, or fix the platform file's `deployer:`."
        ) from None


def deployer_for(
    platform_name: str, read_dirs: list[Path], *, recorded: str | None = None
) -> DeployerDefinition:
    """The definition for a platform; `recorded` (a deployed file's `deployer`)
    wins over the platform file, so cleanup of a new deployed file does not
    depend on the platform file."""
    name = recorded or deployer_name_for(platform_name, read_dirs)
    return get_deployer(name, platform_name=platform_name)


def needs_for(
    platform_name: str, read_dirs: list[Path], *, recorded: str | None = None
) -> frozenset[DeployerNeed]:
    """The needs of a platform's deployer; empty when no deployer resolves,
    so a caller that only gates on a need leaves the error to deploy."""
    try:
        return deployer_for(platform_name, read_dirs, recorded=recorded).needs
    except DeployerNotFound:
        return frozenset()
