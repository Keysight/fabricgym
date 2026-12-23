"""Every public surface has a declared stability and first version."""

import re
import tomllib
from pathlib import Path

import pytest

import fabricgym
from fabricgym import _api_meta as meta

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


def test_namespaces_are_exactly_the_public_subjects():
    subjects = {f"fabricgym.{n}" for n in fabricgym.__all__ if n != "__version__"}
    # Two public namespaces are not root subjects: the templates seam under
    # fabric, and the test-support module, which is imported by name.
    assert set(meta.NAMESPACES) == subjects | {"fabricgym.fabric.templates", "fabricgym.testing"}


def test_groups_are_exactly_the_ones_core_reads():
    from fabricgym._config.installation.components import SETUP_GROUP
    from fabricgym._domain.fabric.templates.registry import ENTRY_POINT_GROUP as templates
    from fabricgym._domain.impairments.registry import ENTRY_POINT_GROUP as impairments
    from fabricgym._domain.workloads.registry import ENTRY_POINT_GROUP as workloads
    from fabricgym._infrastructure.fabric.nos_registry import ENTRY_POINT_GROUP as nos
    from fabricgym._methodologies.registry import METHODOLOGIES_GROUP
    from fabricgym._methodologies.site_files import SITE_FILES_GROUP
    from fabricgym._reporting.discovery import (
        REPORTS_GROUP,
        ROLES_GROUP,
        SOURCES_GROUP,
    )
    from fabricgym._reporting.panels import PANELS_GROUP

    read = {
        templates,
        impairments,
        nos,
        workloads,
        METHODOLOGIES_GROUP,
        REPORTS_GROUP,
        ROLES_GROUP,
        SOURCES_GROUP,
        PANELS_GROUP,
        SETUP_GROUP,
    }
    # fabricgym.docs is read by the docs tooling and fabricgym.site_files by
    # tools that show or edit a site, not by core; both are still public seams
    # a plugin publishes through, and core defines the site-files contract.
    assert set(meta.ENTRY_POINT_GROUPS) == read | {"fabricgym.docs", SITE_FILES_GROUP}


def test_core_publishes_only_declared_groups():
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    assert set(project.get("entry-points", {})) <= set(meta.ENTRY_POINT_GROUPS)


def _visible_paths():
    """Every command path `fabricgym --help-all` lists, advanced groups included."""
    from fabricgym._cli._tree import command_tree
    from fabricgym._cli.main import _build_app

    out = set()

    def walk(cmd, path):
        for name, sub in cmd.commands.items():
            if not sub.hidden:
                out.add(f"{path} {name}".strip())
                walk(sub, f"{path} {name}".strip())

    walk(command_tree(_build_app(show_all=True)), "")
    return out


def test_every_top_level_command_is_declared_and_every_key_exists():
    paths = _visible_paths()
    top = {p for p in paths if " " not in p}
    assert top <= set(meta.CLI_COMMANDS)
    assert set(meta.CLI_COMMANDS) <= paths  # no entry for a command that does not exist


def test_subcommands_inherit():
    assert meta.command_meta("results show") == meta.CLI_COMMANDS["results"]
    assert meta.command_meta("fabric list profiles") == meta.CLI_COMMANDS["fabric"]
    assert meta.command_meta("nosuch") is None


def test_export_overrides_name_real_exports_and_differ_from_their_namespace():
    import importlib

    for qual, stability in meta.EXPORTS.items():
        ns, name = qual.rsplit(".", 1)
        assert name in importlib.import_module(ns).__all__, qual
        assert meta.NAMESPACES[ns][0] != stability, f"{qual} repeats its namespace's stability"
    assert meta.export_stability("fabricgym.reporting", "Slot") == "experimental"
    assert meta.export_stability("fabricgym.reporting", "Report") == "stable"


def test_every_value_is_well_formed():
    version = re.compile(r"^v\d+\.\d+\.\d+$")
    stabilities = ("stable", "experimental", "deprecated")
    for table in (meta.NAMESPACES, meta.ENTRY_POINT_GROUPS, meta.CLI_COMMANDS):
        for name, (stability, since) in table.items():
            assert stability in stabilities, name
            assert version.match(since), name
    assert all(s in stabilities for s in meta.EXPORTS.values())
