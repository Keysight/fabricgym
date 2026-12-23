"""Setup components: how core and plugins install files and run setup hooks.

docs/site/contributing/design/installation.md#plugins. A component is published as an entry point
in the ``fabricgym.setup`` group; core registers its own as the first one (D12).
``run_install`` and ``run_initialize`` are the steps the reconcile loop calls per
component; neither prompts, and neither writes the tracking file.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import structlog

from fabricgym._config.installation.notices import Notice, emit
from fabricgym._config.installation.payload import core_shipped_files, payload_source
from fabricgym._config.installation.record import PluginRecord
from fabricgym._config.installation.refresh import RefreshReport, refresh_files
from fabricgym._utils.plugin_namespaces import ProblemSink

logger = structlog.get_logger(__name__)

SETUP_GROUP: Final = "fabricgym.setup"
"""The entry-point group a plugin publishes its [SetupComponent][] in.

Since: v1.0.0
"""
CORE_NAME: Final = "fabricgym"


class InitializeDeclined(Exception):
    """Raised by an ``initialize`` hook that cannot run here (say, an unsupported platform).

    The reason is recorded as the plugin's note and the step stays not done.

    Since: v1.0.0
    """

    reason: str
    """Why the step cannot run here."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Question:
    """A setup question, asked only by an interactive `setup`; answers are strings.

    [setup_questions][] returns core's and each plugin's. Core parses its own
    answers (`yes`/`no`, numbers, comma-separated sizes); a plugin's answer is
    written as the string given. Pass the answers to [setup][] by `key`.

    Since: v1.0.0
    """

    key: str
    """Where the answer goes: a dotted settings path in `config/fabricgym.local.yaml`."""
    prompt: str
    """The text to ask."""
    default: str
    """The answer used when none is given."""
    choices: tuple[str, ...] = ()
    """The allowed answers; empty for free text."""
    depends_on: str | None = None
    """The key of an earlier question; this one is asked only when that one's answer is
    not empty (the SSH user, only once a host is named). See [Question.applies][]."""

    def applies(self, answers: Mapping[str, str]) -> bool:
        """Whether to ask this question, given the answers so far.

        Args:
            answers: The answers given so far, by key.

        Returns:
            False when `depends_on` names a question whose answer is missing or empty.

        Since: v1.0.0
        """
        return self.depends_on is None or bool(answers.get(self.depends_on, "").strip())


@dataclass
class SetupContext:
    """What a component's hooks get. There is no way to prompt from here.

    A hook finds the workspace and the bootstrap directory here, copies files with
    `copy_tree`, and keeps its own state under `state_dir`. Anything it needs to ask
    is a [Question][] on its component instead.

    Since: v1.0.0
    """

    component: str
    """The component's name."""
    bootstrap_dir: Path
    """The installation's `.fabricgym` directory."""
    workspace: Path
    """The workspace."""
    notice: Callable[[Notice], None] = emit
    """Announce progress; the default sends the notice to the registered sinks."""
    files: dict[str, str] = field(default_factory=dict)
    """The hashes recorded for this component's workspace files; the caller seeds it from
    the tracking file and reads it back after the hooks ran."""
    lab_fabric_dirs: Sequence[Path] = ()
    """Lab fabric directories whose files the refresh rules leave alone."""

    def copy_tree(self, files: Mapping[str, Path]) -> RefreshReport:
        """Copy `files` into the workspace with the refresh rules.

        Args:
            files: Workspace-relative path to source file.

        Returns:
            What was copied, kept and skipped. `self.files` is updated to the new hashes.

        Since: v1.0.0
        """
        self.files, report = refresh_files(
            self.workspace, self.files, files, lab_fabric_dirs=self.lab_fabric_dirs
        )
        return report

    @property
    def state_dir(self) -> Path:
        """`<bootstrap dir>/plugins/<component>/`, created on first access.

        Since: v1.0.0
        """
        path = self.bootstrap_dir / "plugins" / self.component
        path.mkdir(parents=True, exist_ok=True)
        return path


@dataclass(frozen=True)
class SetupComponent:
    """One installable unit: its payload and optional hooks.

    A plugin publishes one as an entry point in the `fabricgym.setup` group
    ([SETUP_GROUP][]). Hooks never prompt and are not given the tracking file.

    Since: v1.0.0
    """

    name: str
    """The distribution name."""
    shipped: Callable[[], Mapping[str, Path]] | None = None
    """Returns the files to copy into the workspace, by workspace-relative path."""
    install: Callable[[SetupContext], None] | None = None
    """Runs after the copy, on every install and refresh."""
    initialize: Callable[[SetupContext], None] | None = None
    """The heavy step, run once; may raise [InitializeDeclined][]."""
    check: Callable[[SetupContext], list[str]] | None = None
    """Returns problems found, such as a missing or stale environment."""
    questions: Sequence[Question] = ()
    """Setup questions this component adds."""
    title: str | None = None
    """What notices call the component; default `name`."""

    @property
    def display_name(self) -> str:
        """`title` when set, else `name`: what notices call the component.

        Since: v1.0.0
        """
        return self.title or self.name


def core_component() -> SetupComponent:
    return SetupComponent(name=CORE_NAME, shipped=lambda: core_shipped_files(payload_source()))


def discover_components(problems: ProblemSink | None = None) -> list[SetupComponent]:
    """Core first, then entry-point components sorted by name.

    A broken entry point is skipped with a warning and a notice, so it cannot stop the
    others. An entry point naming core is ignored. ``problems``, when given, is told
    ``(entry_point, reason)`` for each entry point skipped or ignored.
    """
    found: dict[str, SetupComponent] = {}
    found_by: dict[str, object] = {}  # name -> entry point, only kept for ``problems``
    for ep in importlib.metadata.entry_points(group=SETUP_GROUP):
        try:
            component = ep.load()
            if not isinstance(component, SetupComponent):
                raise TypeError(f"{ep.value} is not a SetupComponent")
        except Exception as exc:  # a broken plugin must not break every command
            logger.warning("setup_component_load_failed", component=ep.name, exc_info=True)
            emit(Notice("component-load-failed", f"setup component {ep.name} skipped: {exc}"))
            if problems is not None:
                problems(ep, f"failed to load: {exc}")
            continue
        if component.name != CORE_NAME:
            if problems is not None:
                shadowed = found_by.get(component.name)
                if shadowed is not None:
                    problems(
                        shadowed,
                        f"setup component {component.name!r} is replaced by entry point "
                        f"{ep.name!r} of {_dist_name(ep)!r}, which publishes the same name",
                    )
                found_by[component.name] = ep
            found[component.name] = component
        elif problems is not None:
            problems(ep, f"names core's component {CORE_NAME!r}, which is ignored")
    return [core_component(), *(found[name] for name in sorted(found))]


def _dist_name(ep: object) -> str:
    dist = getattr(ep, "dist", None)
    return dist.name if dist is not None else "an unknown distribution"


def installed_version(name: str) -> str:
    return importlib.metadata.version(name)


def run_install(
    component: SetupComponent, ctx: SetupContext, previous: PluginRecord | None = None
) -> PluginRecord:
    """Copy the component's payload, then run ``install``; return its new record.

    ``previous`` is the component's existing record, if any. Its ``initialized``,
    ``editable`` and ``fingerprint`` carry over, so a reinstall (a version bump or a
    pending retry) does not redo the heavy step; a new version does not force
    re-initialization, the component's ``check`` reports a stale environment.

    Never raises for a component failure: that gives ``pending=True`` and the failure as
    ``note``, with a notice, so the caller records it and retries next invocation. The
    payload is copied first, and ``ctx.files`` holds whatever was copied either way.
    """
    base = previous if previous is not None else PluginRecord(version="")
    version = installed_version(component.name)
    try:
        if component.shipped is not None:
            ctx.copy_tree(component.shipped())
        if component.install is not None:
            component.install(ctx)
    except Exception as exc:
        logger.warning("setup_component_install_failed", component=component.name, error=str(exc))
        failed = base.model_copy(update={"version": version, "pending": True, "note": str(exc)})
        ctx.notice(Notice("install-failed", f"{component.name} install failed: {exc}"))
        return failed
    return base.model_copy(update={"version": version, "pending": False, "note": None})


def run_initialize(
    component: SetupComponent, ctx: SetupContext, record: PluginRecord
) -> PluginRecord:
    """Run the heavy step once; return the updated record.

    Skipped when ``record.initialized``. A component with no hook counts as initialized.
    The hook may raise ``InitializeDeclined`` (recorded as the note, not initialized);
    any other exception propagates, since a command that needs the step must fail.
    """
    if record.initialized:
        return record
    if component.initialize is not None:
        try:
            component.initialize(ctx)
        except InitializeDeclined as declined:
            return record.model_copy(update={"initialized": False, "note": declined.reason})
    return record.model_copy(update={"initialized": True, "note": None})
