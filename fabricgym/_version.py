"""Version information for FabricGym.

Single source of truth: the package metadata derived from pyproject.toml's
`version` field at install time. Avoids the desync that's possible when this
file hard-codes a literal — bumping `pyproject.toml` without updating the
literal here used to leave banner / CLI / environment metadata reading the
stale version while `importlib.metadata.version` reported the new one.
"""

from importlib.metadata import version as _pkg_version

__version__ = _pkg_version("fabricgym")
