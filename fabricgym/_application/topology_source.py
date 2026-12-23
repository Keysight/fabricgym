"""Where a run's topology file lives, and the deploy it ran on."""

import os
from pathlib import Path
from typing import Optional

from fabricgym._config.fabric_paths import FabricPaths


def topology_source(
    path: Path, paths: FabricPaths, deployed_at: Optional[str]
) -> Optional[dict[str, Optional[str]]]:
    """The manifest's ``topology.source`` for a topology file.

    ``lab_dir`` is the absolute root of the hierarchy (a lab, or the workspace
    library) holding the file; ``path`` is the file relative to that
    hierarchy's ``fabric/`` directory. A file in no configured hierarchy gives
    None.
    """
    h = paths.hierarchy_of(path)
    if h is None:
        return None
    return {
        "lab_dir": os.path.abspath(h.root),
        "path": Path(os.path.abspath(path)).relative_to(os.path.abspath(h.fabric_dir)).as_posix(),
        "deployed_at": deployed_at,
    }
