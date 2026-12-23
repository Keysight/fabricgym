"""Every plugin seam: what a plugin implements and how it is registered."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Seam:
    title: str
    summary: str
    expects: str | None  # the public type an entry point's value must be
    shape: str  # "one": a single value; "many": a value or a list; "module": a package;
    # "callable": a function core's tools call, named for what it answers
    implement: tuple[str, ...]


SEAMS: dict[str, Seam] = {
    "fabricgym.workloads": Seam(
        "Workloads",
        "The traffic a run measures: collectives, flows, a vendor engine.",
        "fabricgym.workloads.WorkloadDefinition",
        "one",
        (
            "fabricgym.workloads.WorkloadDefinition",
            "fabricgym.workloads.WorkloadRunner",
            "fabricgym.workloads.RuntimeContext",
        ),
    ),
    "fabricgym.fabric.templates": Seam(
        "Topology Templates",
        "Parameterised fabric shapes a fabric file can name.",
        "fabricgym.fabric.templates.TemplateDefinition",
        "one",
        (
            "fabricgym.fabric.templates.TemplateDefinition",
            "fabricgym.fabric.templates.TopologyTemplate",
            "fabricgym.fabric.templates.TemplateParam",
        ),
    ),
    "fabricgym.impairments": Seam(
        "Impairments",
        "Changes applied to a fabric during a run, and undone after it.",
        "fabricgym.impairments.ImpairmentDefinition",
        "one",
        (
            "fabricgym.impairments.ImpairmentDefinition",
            "fabricgym.impairments.Impairment",
            "fabricgym.impairments.ImpairmentContext",
        ),
    ),
    "fabricgym.methodologies": Seam(
        "Methodologies",
        "A reusable, parameterised procedure that plans runs and that a report reads back.",
        "fabricgym.methodologies.Methodology",
        "many",
        (
            "fabricgym.methodologies.Methodology",
            "fabricgym.methodologies.Step",
            "fabricgym.methodologies.Next",
            "fabricgym.methodologies.Check",
        ),
    ),
    "fabricgym.nos": Seam(
        "Network Operating Systems",
        "A switch operating system: the node kinds it serves, its driver, platform mappings and telemetry.",
        "fabricgym.fabric.NosDefinition",
        "one",
        (
            "fabricgym.fabric.NosDefinition",
            "fabricgym.fabric.NOSAdapter",
            "fabricgym.fabric.DriverCapabilities",
        ),
    ),
    "fabricgym.reports": Seam(
        "Reports",
        "A report held as a value, generated over a set of runs.",
        "fabricgym.reporting.Report",
        "many",
        (
            "fabricgym.reporting.Report",
            "fabricgym.reporting.Section",
            "fabricgym.reporting.Chart",
            "fabricgym.reporting.Criterion",
        ),
    ),
    "fabricgym.roles": Seam(
        "Roles",
        "A named result contract a source can provide.",
        "fabricgym.reporting.RoleSpec",
        "many",
        ("fabricgym.reporting.RoleSpec", "fabricgym.reporting.TableSchema"),
    ),
    "fabricgym.sources": Seam(
        "Sources",
        "A table built from a run, which reports read.",
        "fabricgym.reporting.SourceSpec",
        "many",
        (
            "fabricgym.reporting.SourceSpec",
            "fabricgym.reporting.RoleBinding",
            "fabricgym.reporting.Need",
        ),
    ),
    "fabricgym.panels": Seam(
        "Panels",
        "A chart or column a viewer shows for a run.",
        "fabricgym.reporting.Panel",
        "many",
        ("fabricgym.reporting.Panel", "fabricgym.reporting.Requires"),
    ),
    "fabricgym.setup": Seam(
        "Setup Components",
        "Files a plugin puts in the workspace, and its install and first-use steps.",
        "fabricgym.installation.SetupComponent",
        "one",
        (
            "fabricgym.installation.SetupComponent",
            "fabricgym.installation.SetupContext",
            "fabricgym.installation.Question",
            "fabricgym.installation.InitializeDeclined",
        ),
    ),
    "fabricgym.site_files": Seam(
        "Site Files",
        "The files a site's plugin block names, for a tool that shows or edits the site.",
        None,
        "callable",
        (),
    ),
    "fabricgym.docs": Seam(
        "Documentation Bundles",
        "A package of md2html pages a plugin ships, merged into the site.",
        None,
        "module",
        (),
    ),
}

_SHAPE = {
    "one": "The value is one {t}.",
    "many": "The value is one {t}, or a list of them.",
    "callable": "The value is a callable `(site_path: str, block: dict) -> dict`, named for the site's `plugins:` key it answers.",
    "module": "The value names a package directory of md2html pages; its `index.md` says `public: true` or `public: false`.",
}


def seam_slug(group: str) -> str:
    return group.removeprefix("fabricgym.").replace(".", "-")


def shape_sentence(group: str) -> str:
    seam = SEAMS[group]
    t = f"`{seam.expects.rsplit('.', 1)[1]}`" if seam.expects else ""
    return _SHAPE[seam.shape].format(t=t)


def register_snippet(group: str) -> str:
    value = "my_plugin.docs" if SEAMS[group].shape == "module" else "my_plugin.module:VALUE"
    return f'[project.entry-points."{group}"]\nmy_name = "{value}"\n'
