"""Template Registry — central definition of topology templates and plugin discovery.

Templates register via Python entry points (group: fabricgym.fabric.templates).
Built-in and third-party templates use the same mechanism.
"""

from __future__ import annotations

import importlib.metadata
import logging
from dataclasses import dataclass
from typing import Any, Callable

from fabricgym._domain.fabric.templates.base import TopologyTemplate
from fabricgym._utils.plugin_namespaces import ProblemSink, registration_allowed

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "fabricgym.fabric.templates"


@dataclass(frozen=True)
class TemplateParam:
    """A parameter accepted by a topology template.

    Declares one keyword of the template's `expand` for the CLI: the
    template catalog (`fabricgym fabric list templates`), the scaffolder and
    the check that rejects unknown `--size` keys all read it. It is
    descriptive only: the core neither fills defaults into `expand` nor
    enforces the bounds, so `expand` must apply its own defaults and
    validate its own ranges.

    Since: v1.0.0
    """

    name: str
    """Keyword name `expand` takes and a fabric spec's `size:` uses (e.g. "hosts")."""
    type: type
    """Python type of the value, normally `int`; the catalog shows its name for required params."""
    default: Any
    """Default the catalog shows and the scaffolder uses, or `...` (Ellipsis) for a required
    parameter. Keep it equal to `expand`'s own default, which is what actually applies."""
    help: str
    """One-line description of the parameter, in the catalog's `--json` rows."""
    min_value: int | None = None
    """Smallest allowed value, shown in the catalog; None for no lower bound. Not enforced."""
    max_value: int | None = None
    """Largest allowed value, shown in the catalog; None for no upper bound. Not enforced."""


@dataclass(frozen=True)
class TemplateDefinition:
    """Declarative definition of a topology template.

    Each template module exports one of these as ``template_definition``.
    The registry discovers them via entry points and uses them to
    build CLI subcommands and instantiate templates.

    Since: v1.0.0
    """

    vendor: str
    """Publisher namespace (built-ins use 'keysight'); with `name` it forms the
    qualified name `vendor.name` that must be unique across installed templates."""
    name: str
    """Short name a fabric spec's `topology:` uses (e.g. 'clos'). If two vendors register
    the same short name, users must write the qualified name instead."""
    description: str
    """One-line description shown in the template catalog."""
    params: list[TemplateParam]
    """The size parameters `expand` accepts, in the order the catalog lists them."""
    template_factory: type[Any] | Callable[[], TopologyTemplate]
    """Zero-argument callable returning a template instance, usually the template class
    itself. Called once at discovery to check the result has a callable `expand`."""

    @property
    def qualified_name(self) -> str:
        return f"{self.vendor}.{self.name}"


class TemplateRegistry:
    """Central registry for all topology templates.

    Instance-based — create fresh instances for testing, use ``default_registry``
    singleton for production.
    """

    def __init__(self) -> None:
        self._templates: dict[str, TemplateDefinition] = {}
        self._origins: dict[str, str | None] = {}

    def distribution_of(self, qualified_name: str) -> str | None:
        """Name of the distribution that provided a discovered template.

        None for templates registered by hand and unknown names.
        """
        return self._origins.get(qualified_name)

    def register(self, definition: TemplateDefinition) -> None:
        """Register a template definition.

        Raises:
            ValueError: If the same qualified name (vendor.name) already exists.
        """
        qname = definition.qualified_name
        if qname in self._templates:
            raise ValueError(f"Template '{qname}' is already registered")
        self._templates[qname] = definition

    def get(self, name: str) -> TemplateDefinition:
        """Get a template by short name (if unique) or qualified name.

        Hyphens are normalised to underscores so that CLI users can type
        ``point-to-point`` and match the ``point_to_point`` definition.

        Raises:
            KeyError: If the template is not found.
            ValueError: If the short name is ambiguous (multiple vendors).
        """
        # Normalise hyphens → underscores for CLI convenience
        normalised = name.replace("-", "_")

        if normalised in self._templates:
            return self._templates[normalised]

        matches = [d for d in self._templates.values() if d.name == normalised]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            qualified = [d.qualified_name for d in matches]
            raise ValueError(
                f"Ambiguous template '{normalised}'. Multiple vendors provide it: "
                f"{', '.join(qualified)}. Use the qualified name."
            )
        raise KeyError(f"Template '{name}' not found")

    def all(self) -> list[TemplateDefinition]:
        """Return all registered template definitions."""
        return list(self._templates.values())

    def name_collisions(self) -> dict[str, list[TemplateDefinition]]:
        """Return short names that map to multiple vendors."""
        by_name: dict[str, list[TemplateDefinition]] = {}
        for defn in self._templates.values():
            by_name.setdefault(defn.name, []).append(defn)
        return {name: defns for name, defns in by_name.items() if len(defns) > 1}

    def cli_names(self) -> dict[str, TemplateDefinition]:
        """Return the mapping of CLI command names to definitions.

        Uses short names when unique, qualified names when ambiguous.
        """
        collisions = self.name_collisions()
        result: dict[str, TemplateDefinition] = {}
        for defn in self._templates.values():
            if defn.name in collisions:
                result[defn.qualified_name] = defn
            else:
                result[defn.name] = defn
        return result

    def discover_plugins(self, problems: ProblemSink | None = None) -> None:
        """Load templates from entry points (built-in and third-party).

        ``problems``, when given, is told ``(entry_point, reason)`` for each skip.
        """
        eps = importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)
        for ep in eps:
            try:
                defn = ep.load()
                if not isinstance(defn, TemplateDefinition):
                    if problems is not None:
                        problems(
                            ep, f"published {type(defn).__name__}, expected TemplateDefinition"
                        )
                    logger.warning(
                        "Template plugin '%s' did not return a TemplateDefinition, skipping",
                        ep.name,
                    )
                    continue
                ep_dist = getattr(ep, "dist", None)
                if not registration_allowed(
                    ep_dist.name if ep_dist else None,
                    defn.qualified_name,
                    logger,
                    problems=problems,
                    entry_point=ep,
                ):
                    continue
                if self._templates.get(defn.qualified_name) is defn:
                    # A second discover_plugins() in one process (the CLI and the
                    # fabric resolver each run one) re-loads the same module-level
                    # definition. That is not a collision, so skip it quietly and
                    # keep the warning for two plugins claiming one name.
                    continue
                # Validate that the factory produces something with a callable expand
                instance = defn.template_factory()
                if not callable(getattr(instance, "expand", None)):
                    if problems is not None:
                        problems(ep, "factory does not produce an object with callable expand()")
                    logger.warning(
                        "Template plugin '%s' factory does not produce an object "
                        "with callable expand(), skipping",
                        ep.name,
                    )
                    continue
                self.register(defn)
                self._origins[defn.qualified_name] = ep_dist.name if ep_dist else None
            except ValueError as e:
                logger.warning("Template plugin '%s': %s", ep.name, e)
                if problems is not None:
                    problems(ep, str(e))
            except Exception as e:
                logger.warning(
                    "Failed to load template plugin '%s'",
                    ep.name,
                    exc_info=True,
                )
                if problems is not None:
                    problems(ep, f"failed to load: {e}")

    def clear(self) -> None:
        """Clear all registered templates. For testing only."""
        self._templates.clear()
        self._origins.clear()


# Module-level singleton for production use
default_registry = TemplateRegistry()
