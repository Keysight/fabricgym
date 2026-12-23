"""Distinct process exit codes a calling tool acts on."""

from __future__ import annotations

from typing import Final

# A command needs a human's acceptance, there is no terminal to ask on, and
# --yes was not passed. The warning text is on stdout; rerun with --yes to accept.
EXIT_NEEDS_ACCEPTANCE: Final = 3

# A plugin package's namespace differs from the one recorded when FabricGym first
# saw it (or the record is unreadable). Accept it with `fabricgym plugins accept`.
EXIT_PLUGIN_NAMESPACE_CHANGED: Final = 4
