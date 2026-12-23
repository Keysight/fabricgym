"""Importable stand-ins for entry-point targets in test_components."""

from fabricgym._config.installation.components import SetupComponent

alpha = SetupComponent(name="alpha")
zeta = SetupComponent(name="zeta")
not_a_component = object()
