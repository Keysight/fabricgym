class FabricError(Exception):
    """Base error for the fabric domain.

    Since: v1.0.0
    """


class TemplateResolutionError(FabricError):
    """A template variable could not be resolved."""


class BindingError(FabricError):
    """A role binding is invalid or incomplete."""
