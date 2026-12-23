import ast
import importlib.metadata
import importlib.util
import re
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
WEB_FRAMEWORKS = ("fastapi", "uvicorn", "starlette", "python-multipart")


def test_core_has_no_web_extra_or_framework():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    extras = project["optional-dependencies"]
    assert "web" not in extras
    requirements = list(project["dependencies"])
    for extra in extras.values():
        requirements.extend(extra)
    offenders = [r for r in requirements if r.lower().startswith(WEB_FRAMEWORKS)]
    assert offenders == []
    assert importlib.util.find_spec("fabricgym._web") is None


def _dist_name(requirement: str) -> str:
    return re.split(r"[\s<>=!~;\[(]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def _module_level_imports(path: Path) -> set[str]:
    """Top-level names imported at module level (not inside a function or class)."""
    names: set[str] = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_every_module_level_import_is_a_declared_dependency():
    # A distribution only the dev tooling declares is missing from a user's
    # install: jsonschema was imported by fabricgym.methodologies' site-files
    # check and reached the venv only through another extra's dependencies.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = {_dist_name(r) for r in project["dependencies"]}
    for name, extra in project.get("optional-dependencies", {}).items():
        assert name != "dev", "dev tooling belongs in [dependency-groups], not an extra"
        declared |= {_dist_name(r) for r in extra}
    providers = importlib.metadata.packages_distributions()
    undeclared = {}
    for path in sorted((ROOT / "fabricgym").rglob("*.py")):
        for module in _module_level_imports(path):
            if module in sys.stdlib_module_names or module == "fabricgym":
                continue
            dists = {d.lower().replace("_", "-") for d in providers.get(module, [])}
            if dists and not dists & declared:
                undeclared.setdefault(module, []).append(str(path.relative_to(ROOT)))
    assert undeclared == {}


SDIST_METADATA = {"pyproject.toml", "README.md", "LICENSE", "NOTICE", "CHANGELOG.md"}


def test_sdist_ships_exactly_the_package_the_wheel_payload_and_metadata():
    hatch = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    sdist = set(hatch["targets"]["sdist"]["only-include"])
    wheel = hatch["targets"]["wheel"]
    payload = set(wheel["force-include"])
    assert sdist == set(wheel["packages"]) | payload | SDIST_METADATA
    assert all((ROOT / p).exists() for p in sdist)


# Every image FabricGym pulls itself is named with a version tag: an untagged or
# :latest image drifts under the shipped configs and the tests that pass on them.
_CONFIG_IMAGE = re.compile(r"^\s*(?:image:|image_template:|FROM)\s+\"?([^\s\"#]+)", re.M)
_PYTHON_IMAGE = re.compile(r"^[A-Z_]*IMAGE\s*=\s*f?\"([^\"]+)\"", re.M)
_IMAGE_SOURCES = (
    ("telemetry/**/docker-compose.yml", _CONFIG_IMAGE),
    ("telemetry/**/Dockerfile*", _CONFIG_IMAGE),
    ("fabric/platforms/*.yaml", _CONFIG_IMAGE),
    ("fabricgym/**/*.py", _PYTHON_IMAGE),
)
_BUILT_HERE = {"fabricgym-gnmi-exporter:latest"}  # built locally by FabricGym, never pulled


def test_every_image_fabricgym_pulls_has_a_version_tag():
    unpinned, seen = [], 0
    tags: dict[str, set[str]] = {}
    for pattern, image_ref in _IMAGE_SOURCES:
        for path in sorted(ROOT.glob(pattern)):
            for ref in image_ref.findall(path.read_text()):
                seen += 1
                has_tag = ":" in ref.rsplit("/", 1)[-1]
                repo, tag = ref.rsplit(":", 1) if has_tag else (ref, "")
                if ref in _BUILT_HERE or "{" in tag:
                    continue
                if not tag or tag == "latest":
                    unpinned.append(f"{path.relative_to(ROOT)}: {ref}")
                tags.setdefault(repo, set()).add(tag)
    assert seen >= 10  # the patterns still find the images
    assert unpinned == []
    # Dependabot bumps the Compose and Dockerfile copies, not the Python constants:
    # an image named in both must still carry one version everywhere.
    assert {repo: t for repo, t in tags.items() if len(t) > 1} == {}
