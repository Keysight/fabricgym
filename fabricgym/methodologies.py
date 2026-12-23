"""Methodologies: a named, parameterised plan of runs that a report reads.

Canonical import style: ``from fabricgym import methodologies``.

A ``Methodology`` is code a plugin publishes through the
``fabricgym.methodologies`` entry-point group: its parameters, the plan that
turns them (and what has already run) into the next steps, and how the
runs read back into slots a report reads. An experiment is one named occasion
of applying one, recorded by ``fabricgym experiment create``: which
methodology, on which target, with which parameters. The methodology says what
can be run; the experiment says what to run now.

Design: https://keysight.github.io/fabricgym/contributing/design/experiments.html
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_VALUES = "fabricgym._methodologies.values"
_REGISTRY = "fabricgym._methodologies.registry"
_RECORD = "fabricgym._methodologies.record"
_LEVELS = "fabricgym._methodologies.levels"
_STEP = "fabricgym._methodologies.step"
_TARGET = "fabricgym._methodologies.target"
_GROUPING = "fabricgym._methodologies.grouping"
_SITE_FILES = "fabricgym._methodologies.site_files"
_SWITCH_CHECKS = "fabricgym._methodologies.switch_checks"
_EMBEDDED = "fabricgym._methodologies.embedded"
_RUNNER = "fabricgym._methodologies.runner"

_EXPORTS: ExportMap = {
    "CallbackWorkload": _VALUES,
    "Check": _VALUES,
    "as_given": _VALUES,
    "counter_poll_check": _SWITCH_CHECKS,
    "Done": _VALUES,
    "Embedded": _EMBEDDED,
    "DoneRun": _VALUES,
    "EXPERIMENT_TAG": _VALUES,
    "Experiment": _GROUPING,
    "ExperimentRun": _GROUPING,
    "ExperimentSetup": _GROUPING,
    "FilledSlot": _GROUPING,
    "METHODOLOGY_TAG": _VALUES,
    "Methodology": _VALUES,
    "MethodologyError": _VALUES,
    "MethodologyRegistry": _REGISTRY,
    "Next": _VALUES,
    "Preset": _VALUES,
    "Problem": _VALUES,
    "RecordError": _RECORD,
    "Refused": _RUNNER,
    "RegisteredWorkload": _VALUES,
    "SelectionError": _GROUPING,
    "SITE_FILES_GROUP": _SITE_FILES,
    "SITE_FILES_SCHEMA": _SITE_FILES,
    "Settle": _VALUES,
    "Step": _VALUES,
    "StepContext": _STEP,
    "StepFailed": _EMBEDDED,
    "Target": _TARGET,
    "TargetError": _TARGET,
    "UnknownMethodologyError": _REGISTRY,
    "discover_methodologies": _REGISTRY,
    "group_experiments": _GROUPING,
    "methodology_ids": _REGISTRY,
    "methodology_source": _REGISTRY,
    "load_methodology": _REGISTRY,
    "nearest_supported": _LEVELS,
    "no_problems": _VALUES,
    "no_requirements": _VALUES,
    "percent_of_range": _LEVELS,
    "record_schema": _RECORD,
    "records_fingerprint": _GROUPING,
    "site_files_problem": _SITE_FILES,
    "step_from_dict": _VALUES,
    "step_to_dict": _VALUES,
    "stepped": _LEVELS,
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._methodologies.embedded import Embedded, StepFailed  # noqa: F401
    from fabricgym._methodologies.grouping import (  # noqa: F401
        Experiment,
        ExperimentRun,
        ExperimentSetup,
        FilledSlot,
        SelectionError,
        group_experiments,
        records_fingerprint,
    )
    from fabricgym._methodologies.levels import (  # noqa: F401
        nearest_supported,
        percent_of_range,
        stepped,
    )
    from fabricgym._methodologies.record import RecordError, record_schema  # noqa: F401
    from fabricgym._methodologies.registry import (  # noqa: F401
        MethodologyRegistry,
        UnknownMethodologyError,
        discover_methodologies,
        load_methodology,
        methodology_ids,
        methodology_source,
    )
    from fabricgym._methodologies.runner import Refused  # noqa: F401
    from fabricgym._methodologies.site_files import (  # noqa: F401
        SITE_FILES_GROUP,
        SITE_FILES_SCHEMA,
        site_files_problem,
    )
    from fabricgym._methodologies.step import StepContext  # noqa: F401
    from fabricgym._methodologies.switch_checks import counter_poll_check  # noqa: F401
    from fabricgym._methodologies.target import Target, TargetError  # noqa: F401
    from fabricgym._methodologies.values import (  # noqa: F401
        EXPERIMENT_TAG,
        METHODOLOGY_TAG,
        CallbackWorkload,
        Check,
        Done,
        DoneRun,
        Methodology,
        MethodologyError,
        Next,
        Preset,
        Problem,
        RegisteredWorkload,
        Settle,
        Step,
        as_given,
        no_problems,
        no_requirements,
        step_from_dict,
        step_to_dict,
    )
