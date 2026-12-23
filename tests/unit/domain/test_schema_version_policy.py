"""Enforce the policy in ``fabricgym/_domain/schemas_v3.py``'s
``MANIFEST_SCHEMA_VERSION`` docstring: the manifest schema version
shares a numbering namespace with the fabricgym package version, and
must always name a current-or-past fabricgym release.

The complementary half of the policy (only bump on actual format
change) is a human convention — there's no programmatic check for
"the manifest shape changed since last commit" — but this guard
catches the easy mistake of bumping schema_version ahead of the
package version (which would name a release that doesn't exist).
"""

from packaging.version import Version

from fabricgym import __version__
from fabricgym._domain.schemas_v3 import MANIFEST_SCHEMA_VERSION


def test_manifest_schema_version_never_ahead_of_package_version():
    """``MANIFEST_SCHEMA_VERSION`` must be <= the fabricgym package
    version. A schema version that's ahead would claim "produced by a
    fabricgym release that doesn't exist yet" and break any reader doing
    ``schema_version >= X`` against the actual release stream.

    Concrete failure mode this catches: someone bumps
    MANIFEST_SCHEMA_VERSION to match the *next* planned release before
    that release actually ships in pyproject.toml.
    """
    assert Version(MANIFEST_SCHEMA_VERSION) <= Version(__version__), (
        f"MANIFEST_SCHEMA_VERSION ({MANIFEST_SCHEMA_VERSION}) is ahead of "
        f"fabricgym __version__ ({__version__}). The schema_version is "
        "supposed to name an existing fabricgym release; bump pyproject.toml "
        "first, or roll MANIFEST_SCHEMA_VERSION back."
    )
