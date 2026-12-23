"""Run trial callables against a deployed topology (harness embedders).

Canonical import style: ``from fabricgym import trials; trials.run(...)``.

**Results are discarded unless you ask for them.** ``trials.run()``
defaults to ``storage=None``: in memory, no run directory, no manifest,
and ``ctx.save_artifact()`` writing to temp space that ``fabricgym
results`` never shows. To keep a run, pass a repository —
``FileSystemRepository()`` for the standard results tree (interleaving
with CLI runs), or ``FileSystemRepository(results_root=<absolute path>)``
for your own. See ``run``'s docstring for the full contract.
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_EXPORTS: ExportMap = {
    "run": ("fabricgym._application.trials", "run_trials"),
    "OtelSettings": "fabricgym._config.settings",
    "TrialRunResult": "fabricgym._application.trials",
    "TrialStats": "fabricgym._application.trials",
    "TrialCallable": "fabricgym._infrastructure.workloads.callback",
    "TrialContext": "fabricgym._application.trial_artifacts",
    "ArtifactHandle": "fabricgym._application.trial_artifacts",
    "FileSystemRepository": "fabricgym._infrastructure.storage.filesystem",
    "StorageError": "fabricgym._infrastructure.storage.filesystem",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._application.trial_artifacts import (  # noqa: F401
        ArtifactHandle,
        TrialContext,
    )
    from fabricgym._application.trials import TrialRunResult, TrialStats  # noqa: F401
    from fabricgym._application.trials import run_trials as run  # noqa: F401
    from fabricgym._config.settings import OtelSettings  # noqa: F401
    from fabricgym._infrastructure.storage.filesystem import (  # noqa: F401
        FileSystemRepository,
        StorageError,
    )
    from fabricgym._infrastructure.workloads.callback import TrialCallable  # noqa: F401
