"""Startup guards shared by the exporters (all mounted together at /app)."""

import os
import sys
from pathlib import Path


def require_artifacts_root(var, sub=""):
    """Exit non-zero when the artifacts root named by env var ``var`` (or its ``sub``
    directory, when given) is missing.

    An empty directory is fine (a fresh workspace has no runs yet); a missing one
    means the stack points at the wrong directory, which would otherwise read as
    "no runs yet".
    """
    root = os.environ.get(var)
    path = Path(root) / sub if root else None
    if path is None or not path.is_dir():
        shown = str(path) if path is not None else root
        sys.exit(f"{sys.argv[0]}: artifacts root {shown!r} ({var}) is not a directory")
