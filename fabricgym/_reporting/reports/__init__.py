"""The reports this package ships, as values.

One module per report. Nothing is registered here: report registration is
its own entry-point group, so a report reaches
``report.default_report_registry`` through discovery rather than through an
import side effect that only fires for whoever imported the module.
"""
