"""``WORKLOAD_DIAGNOSTICS``: the report definition itself.

Slot-rendering behaviour (chart expansion, per-trial figures, the
placeholder) is ``test_workload_slot.py``'s job; this file is the
report-definition sanity check the ported ``WorkloadDiagnosticsReport``
class and its bespoke template used to stand in for.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit


def test_report_id_and_title():
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS

    assert WORKLOAD_DIAGNOSTICS.id == "fabricgym.workload_diagnostics"
    assert WORKLOAD_DIAGNOSTICS.title == "Workload Diagnostics"


def test_report_is_a_single_workload_slot():
    from fabricgym._reporting.report import WorkloadSlot
    from fabricgym._reporting.reports.workload_diagnostics import WORKLOAD_DIAGNOSTICS

    assert [type(entry) for entry in WORKLOAD_DIAGNOSTICS.sections] == [WorkloadSlot]
    (slot,) = WORKLOAD_DIAGNOSTICS.sections
    assert slot.key == "diagnostics"
    assert slot.title == "Workload Diagnostics"
