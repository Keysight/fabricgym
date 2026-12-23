"""Change a fabric on purpose during a run, with guaranteed restore.

Canonical import style: ``from fabricgym import impairments``. Adapter plugins
export an ``ImpairmentDefinition`` under the ``fabricgym.impairments``
entry-point group. The exceptions are what ``trials.run()`` raises for an
impaired fabric, a bad declaration, or a failed action. ``inject_together``
and ``restore_together`` apply a callback trial's manual impairments as one
batch. Guide:
https://keysight.github.io/fabricgym/guides/impairments.html
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_EXPORTS: ExportMap = {
    "ActionFailed": "fabricgym._domain.impairments.registry",
    "ActionRecord": "fabricgym._domain.impairments.registry",
    "Anchor": "fabricgym._domain.impairments.spec",
    "DanglingImpairments": "fabricgym._application.impairments.session",
    "Impairment": "fabricgym._domain.impairments.registry",
    "ImpairmentContext": "fabricgym._domain.impairments.registry",
    "ImpairmentDefinition": "fabricgym._domain.impairments.registry",
    "ImpairmentError": "fabricgym._application.impairments.manager",
    "ImpairmentSpec": "fabricgym._domain.impairments.spec",
    "ImpairmentValidationError": "fabricgym._application.impairments.validation",
    "LedgerCorruptError": "fabricgym._application.impairments.ledger",
    "TargetResult": "fabricgym._domain.impairments.registry",
    "Trigger": "fabricgym._domain.impairments.spec",
    "inject_together": "fabricgym._application.impairments.session",
    "load_impairments_file": "fabricgym._domain.impairments.spec",
    "restore_together": "fabricgym._application.impairments.session",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._application.impairments.ledger import LedgerCorruptError  # noqa: F401
    from fabricgym._application.impairments.manager import ImpairmentError  # noqa: F401
    from fabricgym._application.impairments.session import (  # noqa: F401
        DanglingImpairments,
        inject_together,
        restore_together,
    )
    from fabricgym._application.impairments.validation import (  # noqa: F401
        ImpairmentValidationError,
    )
    from fabricgym._domain.impairments.registry import (  # noqa: F401
        ActionFailed,
        ActionRecord,
        Impairment,
        ImpairmentContext,
        ImpairmentDefinition,
        TargetResult,
    )
    from fabricgym._domain.impairments.spec import (  # noqa: F401
        Anchor,
        ImpairmentSpec,
        Trigger,
        load_impairments_file,
    )
