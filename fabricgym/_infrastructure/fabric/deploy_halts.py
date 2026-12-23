"""Deploy halts that fire before any device or container is touched.

Its own module so the checks that raise it (addressing, bound validation)
need not import a deployer. Callers that see one know nothing was written:
the CLI prints the message alone, with no recovery hint and no traceback.
"""

from __future__ import annotations


class DeployValidationHalt(Exception):
    """Pre-write validation found a bound/platform mismatch (e.g. a routing
    template on a platform that manages no L3, null L3 in a bound that was
    never adopted, or a site addressing mode the platform cannot provide).
    Nothing was changed; fix the spec/profile or the platform choice and re-bind.
    """
