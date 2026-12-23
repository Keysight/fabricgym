"""
FabricGym: Data Center Network Benchmarking Framework

A Python-first architecture for benchmarking network fabrics with realistic
AI/ML workloads. Supports virtual (containerlab) and physical (lab switches and
hosts) topologies.

Public namespaces (each subject is a lazily-imported shim over the
underscore-prefixed internal packages):

- ``fabricgym.analysis`` — statistics and adaptive sampling helpers
- ``fabricgym.fabric`` — topology and deployment models
- ``fabricgym.impairments`` — declared, timed fabric changes with guaranteed restore
- ``fabricgym.installation`` — find, create, refresh and check an installation
- ``fabricgym.methodologies`` — reusable, parameterised procedures that plan runs
- ``fabricgym.reporting`` — report definitions, roles, sources and criteria
- ``fabricgym.telemetry`` — metrics collection adapters
- ``fabricgym.trials`` — experiment orchestration
- ``fabricgym.workloads`` — workload executors (iperf3, traffic, connectivity)

Canonical import style: ``from fabricgym import analysis`` (not
``import fabricgym.analysis``), matching how the subjects are documented.
"""

from importlib import import_module

from fabricgym._version import __version__

_SUBJECTS = (
    "analysis",
    "fabric",
    "impairments",
    "installation",
    "methodologies",
    "reporting",
    "runs",
    "telemetry",
    "trials",
    "workloads",
)
__all__ = ["__version__", *_SUBJECTS]


def __getattr__(name: str):
    if name in _SUBJECTS:
        return import_module(f"fabricgym.{name}")
    raise AttributeError(f"module 'fabricgym' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_SUBJECTS))
