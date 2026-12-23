"""Installation: find, create, refresh and check a FabricGym installation.

Canonical import style: ``from fabricgym import installation``.

An installation is a bootstrap directory (``.fabricgym``, holding the tracking
file ``fabricgym.yaml`` and state files) and the workspace it points to, which
holds the settings, the fabric library, results and the telemetry project.
``open`` finds one and keeps it in step with the installed packages; ``setup``
creates one. Everything ``fabricgym setup`` does is here, so a program
embedding FabricGym can do it too. Installation work done inside another call
is announced as notices: register a sink with ``add_sink`` to receive them.

Design: https://keysight.github.io/fabricgym/contributing/design/installation.html
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_API = "fabricgym._config.installation.api"
_COMPONENTS = "fabricgym._config.installation.components"
_ERRORS = "fabricgym._config.installation.errors"
_PINS = "fabricgym._infrastructure.plugin_pins"
_NOTICES = "fabricgym._config.installation.notices"
_REFRESH = "fabricgym._config.installation.refresh"
_VERSIONS = "fabricgym._config.installation.versions"

_EXPORTS: ExportMap = {
    "ComponentStatus": _API,
    "Installation": _API,
    "InitializeDeclined": _COMPONENTS,
    "InstallationError": _ERRORS,
    "InstallationTooOldError": _VERSIONS,
    "NoInstallationError": _ERRORS,
    "Notice": _NOTICES,
    "PinRecordError": _PINS,
    "PluginInitializeFailed": _API,
    "PluginNamespaceChanged": _PINS,
    "Question": _COMPONENTS,
    "RefreshReport": _REFRESH,
    "SETUP_GROUP": _COMPONENTS,
    "SetupComponent": _COMPONENTS,
    "SetupContext": _COMPONENTS,
    "SetupReport": _API,
    "VerifyReport": _API,
    "add_sink": _NOTICES,
    "current": _API,
    "ensure_initialized": _API,
    "open": _API,
    "refresh": _API,
    "results_root": _API,
    "setup": _API,
    "setup_questions": _API,
    "verify": _API,
    "verify_plugin_namespaces": _PINS,
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._config.installation.api import (  # noqa: F401
        ComponentStatus,
        Installation,
        PluginInitializeFailed,
        SetupReport,
        VerifyReport,
        current,
        ensure_initialized,
        open,
        refresh,
        results_root,
        setup,
        setup_questions,
        verify,
    )
    from fabricgym._config.installation.components import (  # noqa: F401
        SETUP_GROUP,
        InitializeDeclined,
        Question,
        SetupComponent,
        SetupContext,
    )
    from fabricgym._config.installation.errors import (  # noqa: F401
        InstallationError,
        NoInstallationError,
    )
    from fabricgym._config.installation.notices import Notice, add_sink  # noqa: F401
    from fabricgym._config.installation.refresh import RefreshReport  # noqa: F401
    from fabricgym._config.installation.versions import InstallationTooOldError  # noqa: F401
    from fabricgym._infrastructure.plugin_pins import (  # noqa: F401
        PinRecordError,
        PluginNamespaceChanged,
        verify_plugin_namespaces,
    )
