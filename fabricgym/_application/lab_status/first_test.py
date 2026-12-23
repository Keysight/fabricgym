"""The first test: which installed workloads fit a pipeline's shape, and which are ready.

A workload fits when one of its ``drives`` names the site's endpoint kind (or
``TRAFFIC_GENERATOR`` for an emulator NOS) on a platform it allows; a workload
that declares no ``drives`` fits Linux hosts only. It is ready when it reads no
site block, or its block validates, and its smoke preset supplies every ``run``
option it requires. Nothing is recorded
about which one a user picks (the Lab Setup Guide's decision 8).
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import ValidationError

from fabricgym._application.fabric_defaults import registered_emulator_nos
from fabricgym._domain.fabric.shapes import LINUX_HOST, endpoint_kind
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.workloads.registry import (
    TRAFFIC_GENERATOR,
    WorkloadDefinition,
    WorkloadRegistry,
)
from fabricgym._infrastructure.fabric.nos_registry import NosRegistry

from .models import Need, WorkloadFit

#: The tag that marks a run as a pipeline's smoke run.
SMOKE_TAG = "smoke=true"


def _registry() -> WorkloadRegistry:
    """The installed workloads, discovered now (a plugin added after setup appears)."""
    reg = WorkloadRegistry()
    reg.discover_plugins()
    return reg


def _nos_registry() -> NosRegistry:
    """The installed NOS plugins, discovered now."""
    reg = NosRegistry()
    reg.discover_plugins()
    return reg


def _emulators() -> frozenset[str]:
    """The emulator NOS tokens the installed NOS plugins provide, discovered now."""
    return registered_emulator_nos(_nos_registry())


def fits(defn: WorkloadDefinition, endpoint: str, where: str, emulators: frozenset[str]) -> bool:
    """Whether ``defn`` can drive ``endpoint`` endpoints on platform ``where``.

    ``emulators`` are the installed emulator NOS tokens: a ``Drive`` naming
    ``TRAFFIC_GENERATOR`` matches an endpoint in that set.
    """
    if not defn.drives:
        return endpoint == LINUX_HOST
    return any(
        (d.endpoint == endpoint or (d.endpoint == TRAFFIC_GENERATOR and endpoint in emulators))
        and (d.platforms is None or where in d.platforms)
        for d in defn.drives
    )


def missing_settings(
    defn: WorkloadDefinition, site: SiteSpec | None, site_rel: str | None
) -> list[Need]:
    """Each validation error of the workload's site block, as a need on the site file."""
    settings = defn.site_settings
    if settings is None:
        return []
    block = site.plugins.get(settings.block, {}) if site is not None else {}
    try:
        settings.model.model_validate(block)
    except ValidationError as exc:
        return [
            Need(
                kind="site",
                path=site_rel,
                state="missing" if e["type"] == "missing" else "broken",
                reason=e["type"],  # never the input: site blocks can hold secrets
                field="/".join(["plugins", settings.block, *(str(p) for p in e["loc"])]),
            )
            for e in exc.errors()
        ]
    return []


def missing_options(defn: WorkloadDefinition) -> list[Need]:
    """Each ``run`` option the workload requires (no default) that its smoke preset lacks."""
    preset = defn.smoke or {}
    return [
        Need(
            kind="workload",
            path=None,
            state="missing",
            reason=f"the smoke run needs --{p.name.replace('_', '-')}",
            field=f"options/{p.name}",
        )
        for p in defn.params
        if p.default is ... and p.name not in preset
    ]


def smoke_argv(defn: WorkloadDefinition, subcommand: str, topology: str) -> list[str]:
    """The ``fabricgym`` argv of this workload's smoke run on the file ``topology``.

    The preset's keys are ``run``'s parameter names; each becomes its option
    the way ``run`` spells it (``--`` and the name with dashes; a false toggle
    of the workload's own is ``--no-<name>``, a false shared flag is left out).
    ``run`` takes no ``--lab-dir``, and ``topology`` is a file's path, not a
    label, so two labs that share a name do not make it ambiguous.
    """
    params = {p.name for p in defn.params}
    argv = ["run", subcommand, "-t", topology]
    tags = [SMOKE_TAG]
    for key, value in (defn.smoke or {}).items():
        if key == "topology":
            continue  # the pipeline names the topology
        if key == "tags":
            tags.insert(0, str(value))
            continue
        flag = key.replace("_", "-")
        if isinstance(value, bool):
            if value:
                argv.append(f"--{flag}")
            elif key in params:
                argv.append(f"--no-{flag}")
            continue
        if isinstance(value, (list, tuple)):
            value = ",".join(str(v) for v in value)
        argv += [f"--{flag}", str(value)]
    return [*argv, "--tags", ",".join(tags)]


def first_test(
    site: SiteSpec | None,
    site_rel: str | None,
    where: str,
    topology: str,
    registry: WorkloadRegistry | None = None,
    *,
    endpoint: str | None = None,
    emulators: frozenset[str] | None = None,
) -> list[WorkloadFit]:
    """The workloads that fit the pipeline, sorted by qualified name.

    ``site`` None is the built-in local site. ``topology`` is the file the
    smoke run names with ``-t``. ``endpoint`` defaults to ``endpoint_kind(site)``.
    ``emulators`` (the installed emulator NOS tokens) is discovered now when
    None; a caller checking several pipelines discovers it once and passes it.
    """
    reg = registry if registry is not None else _registry()
    subcommands: Mapping[str, str] = {d.qualified_name: n for n, d in reg.cli_names().items()}
    if endpoint is None:
        endpoint = endpoint_kind(site)
    out = []
    if emulators is None:
        emulators = _emulators()
    for defn in sorted(reg.all(), key=lambda d: d.qualified_name):
        if not fits(defn, endpoint, where, emulators):
            continue
        missing = missing_settings(defn, site, site_rel) + missing_options(defn)
        ready = not missing
        argv: list[str] | None = None
        if ready:
            argv = smoke_argv(defn, subcommands[defn.qualified_name], topology)
        out.append(
            WorkloadFit(
                workload=defn.qualified_name,
                plugin=reg.distribution_of(defn.qualified_name),
                declared_drives=bool(defn.drives),
                has_smoke=defn.smoke is not None,
                ready=ready,
                missing=missing,
                smoke_argv=argv,
            )
        )
    return out


__all__ = [
    "SMOKE_TAG",
    "first_test",
    "fits",
    "missing_options",
    "missing_settings",
    "smoke_argv",
]
