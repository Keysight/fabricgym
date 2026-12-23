"""Capture runtime environment details for reproducibility.

Moved out of `fabricgym._domain.schemas_v3.EnvironmentInfo.capture_current`
so the domain layer has no subprocess calls or external dependencies
(A3: `RunResults(...)` validators must stay pure).
"""

from __future__ import annotations

import platform
import subprocess
import sys

from fabricgym._domain.schemas_v3 import EnvironmentInfo
from fabricgym._infrastructure.plugin_packages import installed_plugin_packages


def capture_environment() -> EnvironmentInfo:
    """Capture the current runtime environment.

    Shells out to ``docker --version`` and ``containerlab version`` if
    available — these are best-effort and have a 2-second timeout.
    """
    try:
        from fabricgym._version import __version__

        fabricgym_version = __version__
    except ImportError:
        fabricgym_version = "unknown"

    docker_version: str | None = None
    try:
        result = subprocess.run(["docker", "--version"], capture_output=True, text=True, timeout=2)
        if result.returncode == 0:
            docker_version = result.stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    containerlab_version: str | None = None
    try:
        result = subprocess.run(
            ["containerlab", "version"], capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                if "version" in line.lower():
                    containerlab_version = line.strip()
                    break
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    return EnvironmentInfo(
        python_version=(
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        ),
        fabricgym_version=fabricgym_version,
        docker_version=docker_version,
        containerlab_version=containerlab_version,
        kernel_version=platform.release(),
        platform=platform.system(),
        plugins=installed_plugin_packages(),
    )
