"""Where a lab stands: ``fabricgym lab status``.

Core evaluates one lab with its own models and writes nothing. Per pipeline
(a fabric/site pair) it reports the files the pair needs, each present,
missing or broken with the reason and the scaffold that creates it; its steps
(shape, first test, details, discover, build, deploy, smoke), each done, next,
blocked or not needed; and the workloads that fit its shape. Lab-wide it lists
every reference between files and the specs and sites in no pipeline (with
why each is unused, when core knows), and whether the lab has a lab type at all.

Pipelines pair files as the installation description says: a bound file pairs
with the spec and site its name's parts name, and a deployed file with a bound
file by those parts, else by ``bound_source_hash``. A spec and site that no
bound file joins yet form a pipeline when they share a name, when they are the
lab's only unbuilt spec and site, or (a lab with no site file) on the built-in
``local`` site. Whether a bound file is current is ``fabric build-status``'s
answer, which the caller passes in as ``bound_status``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from fabricgym._application.fabric_defaults import registered_emulator_nos
from fabricgym._application.offered_shapes import offered_shapes
from fabricgym._config import fabric_paths
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._domain.fabric.layout import LOCAL_SITE, kind_named
from fabricgym._domain.fabric.shapes import LINUX_HOST, NIC_HOST, endpoint_kind
from fabricgym._domain.fabric.site import LOCAL_SITE as LOCAL_SITE_SPEC
from fabricgym._domain.fabric.site import SiteSpec

from . import first_test as _first_test
from .does import step_does
from .models import (
    STEP_ORDER,
    Edge,
    LabStatus,
    Need,
    NoLabType,
    PipelineStatus,
    SmokeStatus,
    Step,
    StepId,
    WorkloadFit,
)
from .needs import (
    PlatformNeeds,
    deployer_of,
    file_need,
    needs_for,
    platform_needs,
    ref_needs,
    scaffold,
    unset_field_needs,
)
from .references import LabFile, Ref, locate, references, safe_error, scan
from .smoke import smoke_status

#: ``fabric build-status`` statuses that mean the bound file needs no rebuild.
_BUILT = frozenset({"current", "adopted"})

BoundStatus = Callable[[Path], Mapping[str, Any]]


@dataclass
class _Pipeline:
    fabric: str
    site: str
    bound: LabFile | None = None
    deployed: LabFile | None = None
    deployed_model: DeployedTopology | None = None
    bound_hash: str | None = None


def _build_status_reason(why: Any) -> str | None:
    """build-status's reason, first line only, and none that quotes a file's values."""
    lines = str(why).strip().splitlines() if why else []
    if not lines or "input_value" in lines[0]:
        return None
    return lines[0]


def _load_bound(f: LabFile, warnings: list[str]) -> str | None:
    if f.error is not None:
        return None  # its parse error is already a warning
    try:
        return BoundTopology.load_yaml(f.path).content_hash()
    except Exception as exc:  # an unreadable bound file pairs by name only
        warnings.append(f"{f.rel} does not load: {safe_error(exc)}")
        return None


def _load_deployed(f: LabFile, warnings: list[str]) -> DeployedTopology | None:
    if f.error is not None:
        return None  # its parse error is already a warning
    try:
        return DeployedTopology.load_yaml(f.path)
    except Exception as exc:  # an unreadable deployed file counts as no deploy
        warnings.append(f"{f.rel} does not load: {safe_error(exc)}")
        return None


def _pipelines(files: Sequence[LabFile], warnings: list[str]) -> tuple[list[_Pipeline], list[Need]]:
    """Pair the lab's files into pipelines; the specs and sites left over are unpaired."""
    of = {k: [f for f in files if f.kind == k] for k in ("fabric-spec", "site", "bound-topology")}
    deployed = [(f, _load_deployed(f, warnings)) for f in files if f.kind == "deployed-topology"]
    pipelines: list[_Pipeline] = []
    claimed: set[str] = set()
    for b in of["bound-topology"]:
        p = _Pipeline(
            b.parts["fabric"], b.parts["site"], bound=b, bound_hash=_load_bound(b, warnings)
        )
        by_parts = [(f, m) for f, m in deployed if f.parts == b.parts]
        by_hash = [
            (f, m)
            for f, m in deployed
            if f.rel not in claimed
            and m is not None
            and p.bound_hash is not None
            and m.bound_source_hash == p.bound_hash
            and not any(f.parts == other.parts for other in of["bound-topology"])
        ]
        for f, m in by_parts or by_hash[:1]:
            p.deployed, p.deployed_model = f, m
            claimed.add(f.rel)
        pipelines.append(p)

    built_specs = {p.fabric for p in pipelines}
    built_sites = {p.site for p in pipelines}
    specs = [f for f in of["fabric-spec"] if f.parts["fabric"] not in built_specs]
    sites = [f for f in of["site"] if f.parts["site"] not in built_sites]
    for spec in list(specs):
        same = [s for s in sites if s.parts["site"] == spec.parts["fabric"]]
        if same:
            pipelines.append(_Pipeline(spec.parts["fabric"], same[0].parts["site"]))
            specs.remove(spec)
            sites.remove(same[0])
    if len(specs) == 1 and len(sites) == 1:
        pipelines.append(_Pipeline(specs[0].parts["fabric"], sites[0].parts["site"]))
        specs, sites = [], []
    if not of["site"]:
        pipelines += [_Pipeline(s.parts["fabric"], LOCAL_SITE) for s in specs]
        specs = []
    unpaired = [
        Need(
            kind=f.kind,
            path=f.rel,
            state="present",
            reason=f"no bound file is built from it, and no {other} pairs with it by name",
        )
        for group, other in ((specs, "site"), (sites, "spec"))
        for f in group
    ]
    pipelines.sort(key=lambda p: (p.fabric, p.site))
    return pipelines, unpaired


@dataclass
class _Site:
    """The pipeline's site as the needs and the first test read it."""

    file: LabFile | None
    rel: str | None
    spec: SiteSpec | None
    where: str
    deployer: str
    need: Need | None
    endpoint: str = LINUX_HOST


def _site(
    name: str, read_dirs: Sequence[Path], kinds: Mapping[str, Mapping[str, Any]], lab: str
) -> _Site:
    if name == LOCAL_SITE:
        return _Site(None, None, None, LOCAL_SITE_SPEC.where, LOCAL_SITE_SPEC.where, None)
    loc = locate("site", name, read_dirs)
    file = LabFile.read("site", {"site": name}, loc.rel, loc.path) if loc.path else None
    spec, error = None, None
    if file is not None and file.error is None:
        try:
            spec = SiteSpec.model_validate(file.data)
            if spec.site != name:
                error, spec = f"its `site:` is {spec.site!r}; its file name says {name!r}", None
        except ValidationError as exc:
            error = f"does not validate: {safe_error(exc)}"
    need = file_need(
        "site",
        loc,
        file,
        reason_missing=f"site `{name}` does not exist",
        scaffold_argv=scaffold(kinds, "site", {"site": name, "lab": lab}),
        error=error,
    )
    raw = file.data if file is not None and isinstance(file.data, dict) else {}
    where = spec.where if spec is not None else str(raw.get("where", LOCAL_SITE_SPEC.where))
    endpoint = endpoint_kind(spec) if spec is not None else _raw_endpoint(raw, where)
    return _Site(file, loc.rel, spec, where, deployer_of(where, read_dirs), need, endpoint)


def _raw_endpoint(raw: Mapping[str, Any], where: str) -> str:
    """``endpoint_kind`` read from a site file that does not validate, as far as it can."""
    inventory = raw.get("inventory")
    chassis = inventory.get("chassis") if isinstance(inventory, Mapping) else None
    if isinstance(chassis, Mapping) and isinstance(chassis.get("kind"), str):
        return str(chassis["kind"])
    return NIC_HOST if where == NIC_HOST else LINUX_HOST


def _spec(
    name: str, read_dirs: Sequence[Path], kinds: Mapping[str, Mapping[str, Any]], lab: str
) -> tuple[LabFile | None, Need]:
    loc = locate("fabric-spec", name, read_dirs)
    file = LabFile.read("fabric-spec", {"fabric": name}, loc.rel, loc.path) if loc.path else None
    error = None
    if file is not None and file.error is None and not isinstance(file.data, dict):
        error = "is not a mapping"
    need = file_need(
        "fabric-spec",
        loc,
        file,
        reason_missing=f"spec `{name}` does not exist",
        scaffold_argv=scaffold(kinds, "fabric-spec", {"fabric": name, "lab": lab}),
        error=error,
    )
    return file, need


def _steps(
    p: _Pipeline,
    *,
    rules: PlatformNeeds,
    shaped: bool,
    needs: Sequence[Need],
    fits: Sequence[WorkloadFit],
    discovered: bool,
    bound_status: BoundStatus,
    site: _Site,
    spec_rel: str,
    smoke: SmokeStatus | None = None,
) -> list[Step]:
    """The pipeline's steps: the first open one is next, the later open ones blocked by it.

    A step that is open carries the reason it is not done itself, when core has one.
    """
    reasons: dict[StepId, str | None] = dict.fromkeys(STEP_ORDER)
    built = False
    if p.bound is None:
        reasons["build"] = "no bound file yet"
    else:
        row = bound_status(p.bound.path)
        status, why = row.get("status"), _build_status_reason(row.get("reason"))
        built = status in _BUILT
        if status == "stale":
            reasons["build"] = f"out of date: {why}" if why else "out of date: a rebuild changes it"
        elif not built:
            reasons["build"] = f"build-status says {status}" + (f": {why}" if why else "")
    model = p.deployed_model
    deployed = (
        model is not None
        and model.state == DeploymentState.DEPLOYED
        and p.bound_hash is not None
        and model.bound_source_hash == p.bound_hash
    )
    if p.deployed is None:
        reasons["deploy"] = "not deployed yet"
    elif model is None:
        reasons["deploy"] = f"{p.deployed.rel} does not load"
    elif model.state != DeploymentState.DEPLOYED:
        reasons["deploy"] = f"{p.deployed.rel} is {model.state.value}"
    elif not deployed:
        reasons["deploy"] = f"{p.deployed.rel} was deployed from an earlier bound file"
    open_needs = [n for n in needs if n.state != "present"]
    if open_needs:
        reasons["details"] = f"{len(open_needs)} of {len(needs)} needs are not present"
    if site.need is not None and site.need.state == "broken":
        reasons["first-test"] = f"site {site.rel} does not load"
    elif not fits:
        reasons["first-test"] = (
            f"no installed workload drives {site.endpoint} endpoints on {site.where}"
        )
    elif not any(f.ready for f in fits):
        reasons["first-test"] = "no fitting workload has its site settings yet"
    if not discovered:
        reasons["discover"] = "no discovered file yet"
    passed = smoke is not None and smoke.completed and smoke.traffic
    if smoke is None:
        reasons["smoke"] = "no smoke run yet"
    elif not passed:
        reasons["smoke"] = smoke.reason
    elif not smoke.current_deploy:
        reasons["smoke"] = "passed on an earlier deploy"
    if not shaped:
        reasons["shape"] = "the spec or the site does not exist"
    # The files chain: a build made before the discover, or a deploy of a bound file
    # that is out of date, is not done, whatever file is there.
    discover = discovered if rules.discover else None
    built = built and discover is not False
    deploy = (deployed and built) if rules.deploy_step else None
    done: dict[StepId, bool | None] = {  # None: not needed on this platform
        "shape": shaped,
        "first-test": any(f.ready for f in fits),
        "details": not open_needs,
        "discover": discover,
        "build": built,
        "deploy": deploy,
        "smoke": passed and smoke is not None and smoke.current_deploy,
    }
    actions: dict[StepId, str | None] = {
        "shape": "scaffold",
        "first-test": None,
        "details": "scaffold" if any(n.scaffold for n in open_needs) else None,
        "discover": "producer",
        "build": "producer",
        "deploy": "producer",
        "smoke": "smoke",
    }
    names = {"fabric": p.fabric, "site": p.site}
    ready = [f.workload for f in fits if f.ready]
    says = {
        sid: step_does(
            sid,
            site.deployer,
            spec=spec_rel,
            site=site.rel,
            bound=p.bound.rel if p.bound else kind_named("bound-topology").path(**names),
            deployed=(
                p.deployed.rel if p.deployed else kind_named("deployed-topology").path(**names)
            ),
            discovered=kind_named("site-discovered").path(site=p.site),
            smoke_workload=ready[0] if len(ready) == 1 else None,
        )
        for sid in STEP_ORDER
        if done[sid] is not None
    }
    steps: list[Step] = []
    first_open: StepId | None = None
    for sid in STEP_ORDER:
        state = done[sid]
        if state is None:
            steps.append(Step(id=sid, state="not-needed"))
        elif state:
            steps.append(Step(id=sid, state="done", action=actions[sid], does=says[sid]))
        elif first_open is None:
            first_open = sid
            steps.append(
                Step(
                    id=sid,
                    state="next",
                    action=actions[sid],
                    reason=reasons[sid],
                    does=says[sid],
                )
            )
        else:
            steps.append(
                Step(
                    id=sid,
                    state="blocked",
                    blocked_by=first_open,
                    action=actions[sid],
                    reason=reasons[sid],
                    does=says[sid],
                )
            )
    return steps


def _smoke_files(p: _Pipeline, rules: PlatformNeeds) -> tuple[str, frozenset[str]]:
    """The file a smoke run names, and the recorded files that make a run this pipeline's.

    Both relative to ``fabric/``. The smoke run names the deployed file when there
    is one. Otherwise it names the bound file on a platform whose ``run`` deploys
    a bound file itself (containerlab), and elsewhere the deployed file the deploy
    step will write. On containerlab a run on the bound file or on its deployed
    file counts: ``run -t <label>`` resolves to the deployed file once a lab is
    deployed by hand.
    """
    parts = {"fabric": p.fabric, "site": p.site}
    deployed = p.deployed.rel if p.deployed is not None else None
    if rules.deploy_step:
        file = deployed or kind_named("deployed-topology").path(**parts)
        return file, frozenset({file})
    bound = p.bound.rel if p.bound is not None else kind_named("bound-topology").path(**parts)
    return deployed or bound, frozenset({bound, *([deployed] if deployed else [])})


def _chassis_kind(spec: SiteSpec | None) -> str | None:
    """The kind of the site's inventory chassis, or None when it declares none."""
    if spec is None or spec.inventory is None or spec.inventory.chassis is None:
        return None
    return spec.inventory.chassis.kind


def _for_file(refs: Sequence[Ref], rel: str | None) -> list[Ref]:
    return [r for r in refs if rel is not None and r.edge.from_path == rel]


def lab_status(
    lab_dir: Path,
    *,
    results_root: Path | None = None,
    kinds: Mapping[str, Mapping[str, Any]],
    bound_status: BoundStatus,
) -> LabStatus:
    """Evaluate the lab at ``lab_dir``; writes nothing.

    ``kinds`` is the installation description's kind entries by kind name
    (their ``references`` and ``scaffold``), and ``bound_status`` gives a bound
    file's ``fabric build-status`` row; the CLI passes both. ``results_root``
    is the results root the smoke-run check reads manifests from; None reads none.

    Raises:
        LabDirError: ``lab_dir`` is not a configured lab (or the workspace root).
    """
    paths = fabric_paths.load_fabric_paths()
    target = paths.write_target_without_input(lab_dir)
    read_dirs = list(paths.scoped_read_dirs(target))
    lab = str(lab_dir)
    files = scan(target.fabric_dir)
    warnings = [f"{f.rel} {f.error}" for f in files if f.error is not None]
    refs = references(files, kinds, read_dirs)
    pipelines, unpaired = _pipelines(files, warnings)
    registry = _first_test._registry()
    nos = _first_test._nos_registry()
    titles = {s.id: s.title for s in offered_shapes(read_dirs, nos)}
    emulators = registered_emulator_nos(nos)
    nos_names = frozenset(token for defn in nos.definitions() for token in defn.nos_tokens)
    warnings += [
        f"workload plugin {name} failed to load: {error}"
        for name, error in sorted(registry.load_failures.items())
    ]

    out = []
    for p in pipelines:
        spec_file, spec_need = _spec(p.fabric, read_dirs, kinds, lab)
        site = _site(p.site, read_dirs, kinds, lab)
        if (chassis := _chassis_kind(site.spec)) is not None and chassis not in nos_names:
            warning = (
                f"{site.rel}: chassis kind {chassis} is not provided by any installed NOS plugin"
            )
            if warning not in warnings:
                warnings.append(warning)
        rules = needs_for(site.deployer)
        needs = [spec_need, *([site.need] if site.need is not None else [])]
        own_refs = _for_file(refs, spec_need.path) + _for_file(refs, site.rel)
        needs += ref_needs(own_refs, kinds, lab)
        if site.spec is not None and site.rel is not None:
            needs += platform_needs(rules, site.where, site.spec, site.rel)
            needs += unset_field_needs(site.spec, site.rel)
        smoke_file, smoke_matches = _smoke_files(p, rules)
        site_ok = site.need is None or site.need.state == "present"
        fits = (
            _first_test.first_test(
                site.spec,
                site.rel,
                site.where,
                os.path.abspath(target.fabric_dir / smoke_file),
                registry,
                endpoint=site.endpoint,
                emulators=emulators,
            )
            if site_ok
            else []
        )
        discovered = locate("site-discovered", p.site, read_dirs).state == "present"
        smoke = smoke_status(
            results_root,
            lab_dirs={os.path.abspath(lab_dir), os.path.abspath(target.root)},
            paths=smoke_matches,
            deployed_at=(
                p.deployed_model.deployed_at
                if rules.deploy_step and p.deployed_model is not None
                else None
            ),
            compare_deploy=rules.deploy_step,
            registry=registry,
        )
        steps = _steps(
            p,
            rules=rules,
            shaped=spec_need.state != "missing"
            and (site.need is None or site.need.state != "missing"),
            needs=needs,
            fits=fits,
            discovered=discovered,
            bound_status=bound_status,
            site=site,
            spec_rel=spec_need.path or kind_named("fabric-spec").path(fabric=p.fabric),
            smoke=smoke,
        )
        out.append(
            PipelineStatus(
                fabric=p.fabric,
                site=p.site,
                platform=site.where,
                endpoint=site.endpoint,
                bound=p.bound.rel if p.bound is not None else None,
                deployed=p.deployed.rel if p.deployed is not None else None,
                needs=needs,
                steps=steps,
                first_test=fits,
                smoke=smoke,
                lab_type=f"{site.where}+{site.endpoint}",
                lab_type_title=titles.get(f"{site.where}+{site.endpoint}"),
            )
        )
    edges = sorted(
        {(r.edge.from_path, r.edge.field): r.edge for r in refs}.values(),
        key=lambda e: (e.from_path, e.field),
    )
    no_lab_type = (
        NoLabType(reason="the lab has no spec to read it from")
        if not out and not any(f.kind == "fabric-spec" for f in files)
        else None
    )
    for need in unpaired:
        if need.kind == "site":
            need.why = _unused_site_why(need, files, read_dirs)
    status = LabStatus(
        lab_dir=lab,
        pipelines=out,
        edges=edges,
        unpaired=unpaired,
        no_lab_type=no_lab_type,
        warnings=warnings,
    )
    status.init_blockers = lab_type_blockers(status)
    return status


def _unused_site_why(need: Need, files: Sequence[LabFile], read_dirs: Sequence[Path]) -> str | None:
    """Why an unused site file is unused, when its platform builds without a site file."""
    file = next((f for f in files if f.rel == need.path), None)
    raw = file.data if file is not None and isinstance(file.data, dict) else {}
    where = raw.get("where")
    if not isinstance(where, str):
        return None
    deployer = deployer_of(where, read_dirs)
    if needs_for(deployer).site_file:
        return None
    return f"{deployer} labs need no site file; they build on the built-in local site"


def lab_type_blockers(status: LabStatus) -> list[str]:
    """Plain lines saying why ``lab init`` may not run on this lab; empty when it may."""
    if status.no_lab_type is None:
        return ["the lab already has a lab type"]
    return [
        f"{n.path} is not used in any pipeline; remove it or pair it first" for n in status.unpaired
    ]


__all__ = [
    "Edge",
    "LabStatus",
    "Need",
    "NoLabType",
    "PipelineStatus",
    "SmokeStatus",
    "Step",
    "WorkloadFit",
    "lab_status",
    "lab_type_blockers",
]
