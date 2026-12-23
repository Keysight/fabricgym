"""The nic-host factory reads the platform's addressing source when the file is there."""

from pathlib import Path

import pytest

from fabricgym._infrastructure.fabric.deployers import DEPLOYERS, DeployerContext

pytestmark = pytest.mark.unit

_SHIPPED = Path(__file__).resolve().parents[4] / "fabric" / "platforms" / "nic-host.yaml"


def _library(tmp_path: Path, source: str) -> Path:
    platforms = tmp_path / "platforms"
    platforms.mkdir()
    text = _SHIPPED.read_text().replace("name: nic-host", "name: rig-c")
    (platforms / "rig-c.yaml").write_text(text.replace("source: allocate", f"source: {source}"))
    return tmp_path


def test_the_platform_files_source_reaches_the_deployer(tmp_path):
    ctx = DeployerContext("rig-c", [_library(tmp_path, "none")], ssh_host="user@h")
    deployer = DEPLOYERS["nic-host"].build(ctx)
    assert deployer._platform_source == "none"


def test_without_the_platform_file_the_deployer_still_builds(tmp_path):
    ctx = DeployerContext("rig-gone", [tmp_path], ssh_host="user@h")
    deployer = DEPLOYERS["nic-host"].build(ctx)
    assert deployer._platform_source is None
