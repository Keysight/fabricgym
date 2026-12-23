"""The installation API: find, create, refresh and check an installation.

docs/site/contributing/design/installation.md#library. The CLI wraps these
functions and holds no logic of its own. ``open`` and ``setup`` share ``reconcile``.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from fabricgym._config.installation import components, payload, reconcile
from fabricgym._config.installation.components import CORE_NAME, Question, SetupContext
from fabricgym._config.installation.errors import InstallationError, NoInstallationError
from fabricgym._config.installation.locate import (
    BOOTSTRAP_DIRNAME,
    BOOTSTRAP_ENV,
    bootstrap_dir_from,
    is_installation,
    locate,
)
from fabricgym._config.installation.locks import InstallLock, RunLock
from fabricgym._config.installation.notices import Notice, emit
from fabricgym._config.installation.record import InstallRecord, read_record, workspace_path
from fabricgym._config.installation.refresh import RefreshReport
from fabricgym._config.installation.versions import PINNED_ENV, pin_env, verify_pin
from fabricgym._config.installation.wizard import (
    CORE_QUESTIONS,
    LOCAL_SETTINGS,
    changed_answers,
    read_local,
    settings_from_answers,
    update_local,
    with_current_defaults,
    without_defaults,
    write_local,
)

_RESULTS_DIRS: Final = ("runs", "reports", "experiments")
_RESULTS_ROOT_KEY: Final = "results.base_dir"
_LABS_TEMPLATE: Final = "config/labs.yaml.example"
# The compose project binds only shipped files and ../results, so it adds no line here.
# telemetry/gnmic.yaml (it carries device credentials) and telemetry/prometheus/scrape.d/
# are written by every run with gNMI telemetry, so they are ignored with the rest.
_GITIGNORE: Final = (
    "results/\nconfig/*.local.*\n!config/*.local.*.example\nconfig/labs.yaml\n"
    "telemetry/gnmic.yaml\ntelemetry/prometheus/scrape.d/\n"
)


@dataclass(frozen=True)
class Installation:
    """An installation that was found: where it is, by which rule, and what it records.

    [open][] returns one after applying the version rules and any refresh, so
    `record` already holds the versions now installed. Pass it to [refresh][],
    [verify][] and [setup_questions][].

    Since: v1.0.0
    """

    bootstrap_dir: Path
    """The `.fabricgym` directory holding `fabricgym.yaml` and the state files."""
    workspace: Path
    """The workspace `fabricgym.yaml` points to, resolved."""
    rule: str
    """How it was found: `flag`, `env`, `cwd` or `home`."""
    record: InstallRecord
    """The tracking file's contents, after any refresh."""


@dataclass(frozen=True)
class SetupReport:
    """What [setup][] did, or with `dry_run` would do.

    The CLI prints it: the paths in `created`, the refresh summary, any pending
    plugin, any answer in `settings_changed`, then `warning` when it is set. `refresh.kept_modified` lists the
    shipped files you have changed in the workspace.

    Since: v1.0.0
    """

    bootstrap_dir: Path
    """The bootstrap directory."""
    workspace: Path
    """The workspace."""
    created: tuple[Path, ...]
    """Directories and files created that the refresh does not report: the bootstrap
    directory, tracking file, results tree, `labs.yaml`, `.gitignore`, local settings."""
    refresh: RefreshReport
    """What the copy of the shipped files did."""
    pending: tuple[str, ...]
    """Plugins whose install failed; the next invocation retries them."""
    warning: str | None
    """The warning to print for a bootstrap directory other than `~/.fabricgym` or a clone's own."""
    settings_changed: Mapping[str, tuple[str, str]]
    """Answers that differ from an existing `config/fabricgym.local.yaml`, as key to
    (current answer, given answer). Setup writes them to that file, and with `dry_run`
    only reports them."""
    declined: Mapping[str, str]
    """Plugins whose `initialize` declined, with the reason; they stay usable only once
    whatever the reason names is fixed."""
    labs_move: tuple[Path, Path] | None
    """The old lab-dirs file `fabric/fabric.local.yaml` and `config/labs.yaml`, when
    setup moved the one to the other (or with `dry_run` would)."""
    dry_run: bool
    """Whether nothing was written."""


class PluginInitializeFailed(InstallationError):
    """One or more plugins' `initialize` failed during [setup][].

    The installation was made and every other plugin initialized; `report` is
    what setup did, as it would have returned it. The message has one line per
    failed plugin, `Plugin <name>: initialize failed: <error>`.

    Since: v1.0.0
    """

    def __init__(self, report: SetupReport, failures: Mapping[str, str]) -> None:
        super().__init__(
            "\n".join(f"Plugin {name}: initialize failed: {err}" for name, err in failures.items())
        )
        self.report = report
        """What setup did before raising."""
        self.failures: Mapping[str, str] = MappingProxyType(dict(failures))
        """The error of each plugin whose `initialize` failed, by name."""


@dataclass(frozen=True)
class ComponentStatus:
    """One component's recorded and installed state, as [verify][] reports it.

    Core comes first. A plugin recorded in `fabricgym.yaml` but no longer
    installed has `installed` set to `None`; one installed but not yet recorded
    has `recorded` set to `None` until the next [open][] installs it.

    Since: v1.0.0
    """

    name: str
    """The distribution name; `fabricgym` is core."""
    recorded: str | None
    """The version `fabricgym.yaml` records, or `None` if it records none."""
    installed: str | None
    """The installed version, or `None` if the component is no longer installed."""
    editable: bool
    """Whether it runs from a working tree."""
    initialized: bool
    """Whether its heavy `initialize` step has run (always true for core)."""
    pending: bool
    """Whether its install failed and waits for a retry."""
    note: str | None
    """Why the install failed or `initialize` declined, if it did."""
    problems: tuple[str, ...]
    """What the component's own `check` reported."""


@dataclass(frozen=True)
class VerifyReport:
    """What `fabricgym setup verify` prints about the installation.

    It covers the installation only; the CLI adds its environment checks
    (Docker, containerlab and so on) beside it.

    Since: v1.0.0
    """

    bootstrap_dir: Path
    """The bootstrap directory found."""
    workspace: Path
    """The workspace it points to."""
    rule: str
    """How the bootstrap directory was found: `flag`, `env`, `cwd` or `home`."""
    settings_file: Path
    """`<workspace>/config/fabricgym.local.yaml`, where settings go."""
    components: tuple[ComponentStatus, ...]
    """Core first, then each plugin discovered or recorded."""


def open(*, bootstrap_dir: Path | None = None, refresh: bool = True) -> Installation:
    """Find the installation, apply the version rules and refresh it.

    Discovery is `bootstrap_dir` or `FABRICGYM_BOOTSTRAP_DIR`, then `./.fabricgym`, then
    `~/.fabricgym`. A newer fabricgym or plugin than recorded refreshes the workspace's
    shipped files by hash, a plugin missing from the record (or pending) is installed,
    and the record is updated; with nothing changed this takes no lock and writes
    nothing. What it does is emitted as notices, as is a repeating notice for each
    plugin whose `initialize` has not run (see [ensure_initialized][]). A run in
    progress defers the refresh, and a workspace that cannot be written warns and is
    used as it is. A process a run started (`FABRICGYM_PINNED_VERSION` is set) is part
    of that run: it checks the pinned version and never refreshes.

    Args:
        bootstrap_dir: Where to look instead of discovery: a path ending in `.fabricgym`
            is that directory, any other is the directory holding `.fabricgym`.
        refresh: False applies the version rules but skips the refresh.

    Returns:
        The installation.

    Raises:
        NoInstallationError: None is found.
        InstallationTooOldError: An installed wheel is older than the one that set it up.
        InstallationError: A run's child finds another fabricgym than the run pinned.

    Since: v1.0.0
    """
    if PINNED_ENV in os.environ:
        verify_pin(components.installed_version(CORE_NAME))
        refresh = False
    located = locate(flag=bootstrap_dir)
    record = read_record(located.bootstrap_dir)
    workspace = workspace_path(located.bootstrap_dir, record)
    found = reconcile.found_components()
    if refresh:
        record, _ = reconcile.reconcile(
            located.bootstrap_dir, workspace, record, strict=False, announce=True, found=found
        )
    else:
        reconcile.judge_versions(workspace, record, found)
    reconcile.notice_uninitialized(record, found)
    return Installation(located.bootstrap_dir, workspace, located.rule, record)


_holding_run = False


@contextlib.contextmanager
def held_for_run(inst: Installation, run_id: str) -> Iterator[None]:
    """Hold the installation for a run (docs/site/contributing/design/installation.md#upgrade-during-run).

    A top-level run takes the run lock, recording ``run_id``, then the install lock
    shared, for as long as the block lasts: a second run is refused with
    ``RunInProgressError`` and a refresh is deferred. It also pins the version of the
    code this process loaded, and sets ``FABRICGYM_PINNED_VERSION`` and
    ``FABRICGYM_BOOTSTRAP_DIR`` (see [run_env][]) for every process it starts, restoring
    both on exit. A process a run started (it carries the pin) is covered by that run
    and takes neither lock.
    """
    global _holding_run
    if PINNED_ENV in os.environ and not _holding_run:
        yield
        return
    from fabricgym._version import __version__

    def waiting() -> None:  # setup holds the lock through plugin initialize (minutes)
        emit(Notice("run-waiting", "waiting for fabricgym setup (or a refresh) to finish"))

    with RunLock(inst.bootstrap_dir, run_id), InstallLock(inst.bootstrap_dir).shared(waiting):
        env = {BOOTSTRAP_ENV: str(inst.bootstrap_dir.resolve()), **pin_env(__version__)}
        saved = {name: os.environ.get(name) for name in env}
        os.environ.update(env)
        # The variable is part of the lookup's cache key: keep this installation found.
        prime_current(inst)
        _holding_run = True
        try:
            yield
        finally:
            _holding_run = False
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            prime_current(inst)


def run_env(inst: Installation) -> dict[str, str]:
    """What a run hands each process it starts: its bootstrap directory and version.

    The directory is absolute, since children start elsewhere (in the experiment's
    directory), and passing it means they never look for an installation themselves.
    The version is the run's pin (from [held_for_run][], or inherited), else the
    version of the code this process loaded.
    """
    from fabricgym._version import __version__

    return {
        BOOTSTRAP_ENV: str(inst.bootstrap_dir.resolve()),
        **pin_env(os.environ.get(PINNED_ENV) or __version__),
    }


_CacheKey = tuple[str | None, Path, Path]
_current_cache: tuple[_CacheKey, Installation] | None = None


def _cache_key() -> _CacheKey:
    return (os.environ.get(BOOTSTRAP_ENV), Path.cwd(), Path.home())


def prime_current(inst: Installation) -> None:
    """Make [current][] return ``inst`` for as long as discovery inputs stay the same.

    The CLI's startup calls this with what its own ``open`` found, so the readers that
    follow find the installation without a second lookup.
    """
    global _current_cache
    _current_cache = (_cache_key(), inst)


def _reset_current_cache() -> None:
    global _current_cache
    _current_cache = None


def current() -> Installation:
    """The installation this process uses, found once and remembered.

    Same discovery as [open][] but without the refresh (refreshing is the job of the
    program's startup, which calls [open][]). The result is kept for the process and
    looked up again only when `FABRICGYM_BOOTSTRAP_DIR`, the working directory or the
    home directory changes, or when [setup][] or [refresh][] runs in this process. The
    cache is process-global and not synchronized between threads; concurrent first calls
    each look up and store the same result. Readers of the workspace call this, not
    [open][].

    Returns:
        The installation.

    Raises:
        NoInstallationError: None is found.
        InstallationTooOldError: An installed wheel is older than the one that set it up.

    Since: v1.0.0
    """
    key = _cache_key()
    if _current_cache is not None and _current_cache[0] == key:
        return _current_cache[1]
    inst = open(refresh=False)
    prime_current(inst)
    return inst


def results_root() -> Path:
    """The directory this installation keeps its results in.

    The `FABRICGYM_RESULTS_ROOT` environment variable as given, if set. Otherwise the
    `results.base_dir` setting, with `~` expanded and a relative value taken under the
    installation's workspace (an absolute value is used as is). It holds `runs/` and its
    siblings, and need not exist yet.

    Returns:
        The results root.

    Raises:
        NoInstallationError: The variable is not set and no installation is found.

    Since: v1.0.0
    """
    env_root = os.environ.get("FABRICGYM_RESULTS_ROOT")
    if env_root:
        return Path(env_root)
    from fabricgym._config.settings import get_settings

    workspace = current().workspace
    return workspace / Path(get_settings().results.base_dir).expanduser()


def _setup_bootstrap_dir(given: Path | None) -> Path:
    """The bootstrap directory setup uses: ``given``, else the one found, else the
    variable (which the global ``--bootstrap-dir`` sets), else ``~/.fabricgym``."""
    if given is not None:
        return bootstrap_dir_from(given)
    try:
        return locate().bootstrap_dir.absolute()
    except NoInstallationError:
        env = os.environ.get(BOOTSTRAP_ENV)
        return bootstrap_dir_from(env) if env else Path.home() / BOOTSTRAP_DIRNAME


def setup_locations(*, bootstrap_dir: Path | None = None) -> tuple[Path, Path, bool]:
    """The bootstrap directory and workspace [setup][] would use, and whether it exists.

    These are setup's own defaults, so the interactive wizard offers what a
    non-interactive run would choose: the recorded workspace for an installation that
    exists, else `~/fabricgym`, whatever the bootstrap directory is.
    """
    bootstrap = _setup_bootstrap_dir(bootstrap_dir)
    record, ws = _target(bootstrap, None)
    return bootstrap, ws, record is not None


def _is_home_bootstrap(bootstrap_dir: Path) -> bool:
    return bootstrap_dir.resolve() == (Path.home() / BOOTSTRAP_DIRNAME).resolve()


def _is_clone_bootstrap(bootstrap_dir: Path) -> bool:
    """Whether this is the running clone's own `<clone>/.fabricgym`."""
    source = payload.payload_source()
    return source.kind == "tree" and (
        bootstrap_dir.resolve() == (source.root / BOOTSTRAP_DIRNAME).resolve()
    )


def outside_home_warning(bootstrap_dir: Path) -> str | None:
    """The section 6 warning for a bootstrap directory other than `~/.fabricgym`.

    A clone's own bootstrap directory gets none: `bin/fabricgym` sets the variable.
    """
    if _is_home_bootstrap(bootstrap_dir) or _is_clone_bootstrap(bootstrap_dir):
        return None
    return (
        f"WARNING: this installation's bootstrap directory is {bootstrap_dir}.\n"
        f"FabricGym finds it only when run from {bootstrap_dir.parent}, or when\n"
        f"{BOOTSTRAP_ENV}={bootstrap_dir} is set. There is no other search."
    )


def _questions() -> list[Question]:
    return [*CORE_QUESTIONS, *(q for c in reconcile.discover_components() for q in c.questions)]


def setup(
    *,
    workspace: Path | None = None,
    bootstrap_dir: Path | None = None,
    answers: Mapping[str, str] | None = None,
    dry_run: bool = False,
    initialize: bool = True,
) -> SetupReport:
    """Create the installation, or refresh the one found; never overwrite a file.

    Creates the bootstrap directory and `fabricgym.yaml`, copies every discovered
    component's shipped files into the workspace (core first) and runs each plugin's
    `install`, and makes `results/{runs,reports,experiments}`, `config/labs.yaml`, the
    workspace `.gitignore` and `config/fabricgym.local.yaml` where missing, then runs
    each plugin's `initialize` that has not run. `config/fabricgym.local.yaml` is
    written from the answers that differ from their defaults when it does not exist; on
    an existing installation, each answer that differs from the file's current value is
    written to it and reported in `settings_changed`, and every other setting is kept.
    Setting up an existing installation keeps it and refreshes it. In a clone that is
    its own workspace nothing is copied.

    Args:
        workspace: The workspace; default the recorded one, else `~/fabricgym`, whatever
            `bootstrap_dir` is.
        bootstrap_dir: Where the bootstrap directory goes: a path ending in `.fabricgym`
            is that directory, any other is the directory to create `.fabricgym` in;
            default the installation discovery finds, else `FABRICGYM_BOOTSTRAP_DIR`, else
            `~/.fabricgym`.
        answers: Answers to [setup_questions][], by key.
        dry_run: Report what would be done and write nothing.
        initialize: False skips every plugin's `initialize`, leaving it recorded as not
            initialized (a test suite that must not build a plugin's environment).

    Returns:
        What was created and refreshed, failed plugins, and the warning to print.

    Raises:
        PluginInitializeFailed: A plugin's `initialize` failed (a decline is recorded,
            not raised). Every other plugin is still initialized, and the installation
            is made; the exception carries the report.
        InstallationError: `workspace` differs from the recorded one, an answer is
            unknown or malformed, or a run is in progress.
        InstallationTooOldError: The installed fabricgym is older than the recorded one.
        OSError: The workspace or bootstrap directory cannot be written.

    Since: v1.0.0
    """
    bootstrap = _setup_bootstrap_dir(bootstrap_dir)
    record, ws = _target(bootstrap, workspace)
    questions = _questions()
    given = dict(answers or {})
    settings_from_answers(given, questions)  # refuse a bad answer before writing anything
    fresh = settings_from_answers(without_defaults(given, questions), questions)
    created: list[Path] = []
    declined: dict[str, str] = {}
    failures: dict[str, str] = {}
    causes: list[Exception] = []
    # Read (and so validate) the existing local settings before anything is written.
    local_exists = (ws / LOCAL_SETTINGS).is_file()
    local = read_local(ws) if local_exists else {}
    changed = changed_answers(given, questions, local) if local_exists else {}
    results_root = _results_root(ws, given, changed, local, questions)
    move = reconcile.labs_state(ws) == "move"
    labs_move = (ws / reconcile.OLD_LABS, ws / reconcile.LABS) if move else None

    if dry_run:
        created += [p for p in (bootstrap, bootstrap / "fabricgym.yaml", ws) if not p.exists()]
        created += [results_root / d for d in _RESULTS_DIRS if not (results_root / d).is_dir()]
        created += [
            ws / f for f in (reconcile.LABS, ".gitignore", LOCAL_SETTINGS) if not (ws / f).exists()
        ]
        new_record, report = reconcile.reconcile(bootstrap, ws, record, force=True, dry_run=True)
    else:
        if not bootstrap.is_dir():
            created.append(bootstrap)
        bootstrap.mkdir(parents=True, exist_ok=True)
        with reconcile.exclusive(bootstrap) as holder:
            if holder is not None:
                raise InstallationError(
                    f"Run {holder} is in progress; run setup again when it finishes."
                )
            record, ws = _target(bootstrap, workspace)
            if record is None:
                created.append(bootstrap / "fabricgym.yaml")
            created += _make_dirs(ws, _results_root(ws, given, changed, local, questions))
            found = reconcile.found_components()
            new_record, report = reconcile.reconcile(
                bootstrap, ws, record, force=True, locked=True, found=found
            )
            created += _scaffold(ws, fresh)
            if changed:
                update_local(ws, {k: new for k, (_, new) in changed.items()}, questions)
            # Each plugin's initialize is independent, so one failing does not stop
            # the rest; the failures are raised together, with the report, at the end.
            for comp in found if initialize else ():
                try:
                    done = reconcile.initialize(bootstrap, ws, comp.spec, announce="setup")
                except Exception as exc:
                    failures[comp.name] = str(exc)
                    causes.append(exc)
                    continue
                if done is not None and not done.initialized and done.note:
                    declined[comp.name] = done.note
            new_record = read_record(bootstrap)

    if not dry_run:
        _reset_current_cache()
    setup_report = SetupReport(
        bootstrap_dir=bootstrap,
        workspace=ws,
        created=tuple(created),
        refresh=report,
        pending=tuple(name for name, p in new_record.plugins.items() if p.pending),
        warning=outside_home_warning(bootstrap),
        settings_changed=MappingProxyType(changed),
        declined=MappingProxyType(declined),
        labs_move=labs_move,
        dry_run=dry_run,
    )
    if failures:
        raise PluginInitializeFailed(setup_report, failures) from causes[0]
    return setup_report


def _target(bootstrap: Path, workspace: Path | None) -> tuple[InstallRecord | None, Path]:
    """The existing record and its workspace, or ``None`` and the workspace to create.

    With no ``workspace``, a new one is ``~/fabricgym``, whatever the bootstrap
    directory is.
    """
    if not is_installation(bootstrap):
        ws = Path(workspace).expanduser() if workspace else Path.home() / "fabricgym"
        return None, ws.resolve()
    record = read_record(bootstrap)
    recorded = workspace_path(bootstrap, record)
    if workspace is not None and Path(workspace).expanduser().resolve() != recorded:
        raise InstallationError(
            f"{bootstrap} is set up for the workspace {recorded}, not {workspace}; "
            "moving a workspace is not supported."
        )
    return record, recorded


def _results_root(
    ws: Path,
    given: Mapping[str, str],
    changed: Mapping[str, tuple[str, str]],
    local: Mapping[str, Any],
    questions: Sequence[Question],
) -> Path:
    """The results root setup makes ``runs/``, ``reports/`` and ``experiments/`` in: a
    changed answer, else the local settings' ``results.base_dir``, else the answer, else
    the question's default, relative to the workspace.
    ``FABRICGYM_RESULTS_ROOT`` belongs to a session, not the installation, so it is not
    read here."""
    results = local.get("results")
    value = results.get("base_dir") if isinstance(results, Mapping) else None
    if _RESULTS_ROOT_KEY in changed:
        value = changed[_RESULTS_ROOT_KEY][1]
    if not isinstance(value, str) or not value:
        value = given.get(_RESULTS_ROOT_KEY) or next(
            q.default for q in questions if q.key == _RESULTS_ROOT_KEY
        )
    return ws / Path(value).expanduser()


def _make_dirs(ws: Path, results_root: Path) -> list[Path]:
    made = [] if ws.is_dir() else [ws]
    made += [results_root / d for d in _RESULTS_DIRS if not (results_root / d).is_dir()]
    for d in made:
        d.mkdir(parents=True, exist_ok=True)
    (ws / "config").mkdir(exist_ok=True)
    (ws / "fabric").mkdir(exist_ok=True)
    return made


def _scaffold(ws: Path, fresh: dict[str, Any]) -> list[Path]:
    """Write `labs.yaml`, `.gitignore` and the local settings (``fresh``) where missing."""
    made: list[Path] = []
    labs = ws / reconcile.LABS
    if not labs.exists():
        template = ws / _LABS_TEMPLATE
        text = template.read_text() if template.is_file() else ""
        labs.write_text(f"{text}\nlab_dirs: []\n" if text else "lab_dirs: []\n")
        made.append(labs)
    gitignore = ws / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(_GITIGNORE)
        made.append(gitignore)
    local = ws / LOCAL_SETTINGS
    if not local.exists():
        write_local(ws, fresh)
        made.append(local)
    return made


def refresh(inst: Installation, *, dry_run: bool = False) -> RefreshReport:
    """Refresh every component's shipped files by hash, whatever the versions say.

    Installs plugins missing from the record or pending and records the versions. With
    `dry_run`, nothing is written and the report lists what would change, including
    each shipped file you have changed (`kept_modified`). A run in progress defers it
    with a notice and an empty report. `inst.record` is not updated (an
    [Installation][] is frozen); call [open][] again for one with the new record.

    Args:
        inst: The installation, from [open][].
        dry_run: Report only.

    Returns:
        What changed, or would.

    Raises:
        OSError: The workspace or bootstrap directory cannot be written.

    Since: v1.0.0
    """
    record = read_record(inst.bootstrap_dir)
    _, report = reconcile.reconcile(
        inst.bootstrap_dir, inst.workspace, record, force=True, dry_run=dry_run
    )
    if not dry_run:
        _reset_current_cache()
    return report


def verify(inst: Installation) -> VerifyReport:
    """Report where the installation is, how it was found, and each component's state.

    Runs each plugin's `check` hook; a hook that raises is reported as a problem.

    Args:
        inst: The installation, from [open][].

    Returns:
        The report.

    Since: v1.0.0
    """
    record = inst.record
    statuses: list[ComponentStatus] = []
    found = reconcile.discover_components()
    for comp in found:
        rec = record.plugins.get(comp.name) if comp.name != CORE_NAME else None
        recorded = record.fabricgym.version if comp.name == CORE_NAME else None
        statuses.append(
            ComponentStatus(
                name=comp.name,
                recorded=rec.version if rec else recorded,
                installed=components.installed_version(comp.name),
                editable=reconcile.editable(comp.name),
                initialized=rec.initialized if rec else comp.name == CORE_NAME,
                pending=rec.pending if rec else False,
                note=rec.note if rec else None,
                problems=_check(comp, inst),
            )
        )
    names = {comp.name for comp in found}
    statuses += [
        ComponentStatus(
            name, rec.version, None, rec.editable, rec.initialized, rec.pending, rec.note, ()
        )
        for name, rec in record.plugins.items()
        if name not in names
    ]
    return VerifyReport(
        bootstrap_dir=inst.bootstrap_dir,
        workspace=inst.workspace,
        rule=inst.rule,
        settings_file=inst.workspace / LOCAL_SETTINGS,
        components=tuple(statuses),
    )


def _own_files(record: InstallRecord, name: str) -> dict[str, str]:
    """A component's recorded file hashes: core's top-level map, else the plugin's own."""
    if name == CORE_NAME:
        return dict(record.files)
    rec = record.plugins.get(name)
    return dict(rec.files) if rec else {}


def _check(comp: components.SetupComponent, inst: Installation) -> tuple[str, ...]:
    if comp.check is None:
        return ()
    ctx = SetupContext(
        component=comp.name,
        bootstrap_dir=inst.bootstrap_dir,
        workspace=inst.workspace,
        files=_own_files(inst.record, comp.name),
    )
    try:
        return tuple(comp.check(ctx))
    except Exception as exc:  # a broken check is a problem to show, not a crash
        return (f"check failed: {exc}",)


def setup_questions(inst: Installation | None = None) -> list[Question]:
    """The questions `fabricgym setup` asks, core's then each plugin's, as data.

    Each question's `key` is the settings path its answer is written to; pass answers
    to [setup][] by key. With an installation, each default is the current answer in
    its `config/fabricgym.local.yaml`.

    Args:
        inst: An installation whose current answers become the defaults.

    Returns:
        The questions, in the order to ask them.

    Since: v1.0.0
    """
    questions = _questions()
    if inst is None:
        return questions
    return with_current_defaults(questions, read_local(inst.workspace))


def ensure_initialized(inst: Installation, name: str) -> None:
    """Run a plugin's heavy `initialize` step now if it has not run, and record it.

    A command that needs the step calls this, inside a run or not; it announces the
    work first with the notice `<title> plugin was not initialized, doing it now`.
    Concurrent calls run the step once: each waits on the component's own lock and
    finds it done. It does nothing for a plugin already initialized or without the
    hook.

    Args:
        inst: The installation, from [open][].
        name: The plugin's distribution name.

    Raises:
        InstallationError: The plugin is not discovered, its install is pending or
            missing from the record, or it declined (the message gives its reason).
        Exception: The hook failed; nothing is recorded.

    Since: v1.0.0
    """
    comp = next((c for c in reconcile.discover_components() if c.name == name), None)
    if comp is None:
        raise InstallationError(f"No installed setup component is named {name!r}.")
    if comp.initialize is None:
        return
    rec = read_record(inst.bootstrap_dir).plugins.get(name)
    if rec is not None and rec.initialized:
        return
    done = reconcile.initialize(inst.bootstrap_dir, inst.workspace, comp, announce="use")
    if done is None:
        note = f": {rec.note}" if rec is not None and rec.note else ""
        raise InstallationError(f"{name} is not installed in this installation yet{note}.")
    if not done.initialized:
        raise InstallationError(
            f"{comp.display_name} plugin cannot be initialized here: {done.note}"
        )
