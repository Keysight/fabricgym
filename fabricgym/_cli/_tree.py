"""The command tree as the Typer apps declare it: commands, groups and their parameters.

The docs site's CLI reference and the tests that check the command list read
the tree from here. typer no longer supports extracting the click objects it
builds (its docs, "Vendored Click"), so this reads what the apps were given
instead: each ``Typer``'s registered commands, groups and callback, and each
command function's signature. Names, help and requiredness follow typer's own
rules for turning those into a CLI; the type names are click's (``text``,
``integer``, ...), which the docs have always shown.

``tests/unit/cli/test_cli_tree.py`` checks the tree against what each
command's ``--help`` lists, so a rule here that drifts from typer's fails there.
"""

from __future__ import annotations

import datetime
import enum
import inspect
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

import typer

# typer exports the functions that make these, not their classes.
_OPTION_INFO = type(typer.Option())
_ARGUMENT_INFO = type(typer.Argument())
_PARAMETER_INFO = (_OPTION_INFO, _ARGUMENT_INFO)
# What a Typer() or add_typer() setting holds when it was not given. typer
# annotates the placeholder as the setting's own type (str | None here), so
# the class is typed as Any's: mypy 2 otherwise narrows _value() to str.
_UNSET: type[Any] = type(typer.Typer().info.help)


@dataclass(frozen=True)
class Param:
    """A command's option or argument."""

    name: str  # the Python parameter name
    kind: Literal["option", "argument"]
    opts: tuple[str, ...]  # e.g. ("-t", "--topology"); empty for an argument
    secondary_opts: tuple[str, ...]  # e.g. ("--no-color",) for a --color/--no-color toggle
    type_name: str
    default: Any  # None when there is none
    required: bool
    hidden: bool
    help: str | None
    metavar: str | None = None  # as declared; None when typer derives one


@dataclass
class Command:
    """A command, or a group of commands when ``is_group``."""

    name: str
    help: str
    hidden: bool
    is_group: bool
    params: list[Param] = field(default_factory=list)
    commands: dict[str, Command] = field(default_factory=dict)  # registration order


def _given(value: Any) -> bool:
    return not isinstance(value, _UNSET)


def _value(value: Any) -> Any:
    return value.value if isinstance(value, _UNSET) else value


def _command_name(name: str) -> str:
    return name.lower().replace("_", "-")


def _solved(info: Any, attr: str) -> Any:
    """A group setting: the add_typer() value, else the callback's, else the Typer()'s."""
    value = getattr(info, attr)
    if _given(value):
        return value
    instance = info.typer_instance
    if instance is not None:
        for source in (instance.registered_callback, instance.info):
            candidate = getattr(source, attr, value) if source is not None else value
            if _given(candidate):
                return candidate
    return _value(value)


def _group_help(info: Any) -> str:
    """typer's precedence: an explicit help (add_typer, callback, Typer) before any docstring."""
    instance = info.typer_instance
    sources = [info]
    if instance is not None:
        sources += [s for s in (instance.registered_callback, instance.info) if s is not None]
    for source in sources:
        if _given(source.help):
            return inspect.cleandoc(source.help or "")
    for source in sources:
        callback = source.callback
        if _given(callback) and callback is not None:
            doc = inspect.getdoc(callback)
            if doc:
                return doc
    return _value(info.help) or ""


def _main_type(annotation: Any) -> Any:
    """The type a parameter converts to, without Optional or a list around it."""
    if get_origin(annotation) in (Union, types.UnionType):
        (annotation,) = [a for a in get_args(annotation) if a is not type(None)]
    if get_origin(annotation) is list:
        (annotation,) = get_args(annotation)
    return annotation


def _type_name(main_type: Any, info: Any) -> str:
    if main_type is bool:
        return "boolean"
    if main_type in (int, float):
        name = "integer" if main_type is int else "float"
        ranged = getattr(info, "min", None) is not None or getattr(info, "max", None) is not None
        return f"{name} range" if ranged else name
    if isinstance(main_type, type) and issubclass(main_type, Path):
        file_okay, dir_okay = getattr(info, "file_okay", True), getattr(info, "dir_okay", True)
        if file_okay and not dir_okay:
            return "file"
        if dir_okay and not file_okay:
            return "directory"
        return "path"
    if get_origin(main_type) is Literal or (
        isinstance(main_type, type) and issubclass(main_type, enum.Enum)
    ):
        return "choice"
    if main_type is datetime.datetime:
        return "datetime"
    if main_type is uuid.UUID:
        return "uuid"
    return "text"


def _params(callback: Any) -> list[Param]:
    out = []
    for p in inspect.signature(callback, eval_str=True).parameters.values():
        annotation = p.annotation
        info = None
        if get_origin(annotation) is Annotated:
            annotation, *meta = get_args(annotation)
            infos = [m for m in meta if isinstance(m, _PARAMETER_INFO)]
            if infos:
                info = infos[0]
        if isinstance(annotation, type) and issubclass(annotation, typer.Context):
            continue
        if annotation is inspect.Parameter.empty:
            annotation = str

        if info is not None and get_origin(p.annotation) is Annotated:
            # In Annotated, Option's first positional argument is a name, not a default.
            decls = tuple(info.param_decls or ())
            if isinstance(info, _OPTION_INFO) and info.default is not ...:
                decls = (info.default, *decls)
            default = ... if p.default is inspect.Parameter.empty else p.default
        elif isinstance(p.default, _PARAMETER_INFO):
            info = p.default
            decls = tuple(info.param_decls or ())
            default = info.default
        elif p.default is inspect.Parameter.empty:
            info, decls, default = typer.Argument(), (), ...
        else:
            info, decls, default = typer.Option(), (), p.default

        main_type = _main_type(annotation)
        required = default is ...
        common = {
            "name": p.name,
            "type_name": _type_name(main_type, info),
            "default": None if required else default,
            "required": required,
            "hidden": bool(info.hidden),
            "help": info.help,
            "metavar": info.metavar,
        }
        if isinstance(info, _ARGUMENT_INFO):
            out.append(Param(kind="argument", opts=(), secondary_opts=(), **common))
            continue
        if not decls:
            flag = _command_name(p.name)
            decls = (f"--{flag}/--no-{flag}",) if main_type is bool else (f"--{flag}",)
        opts: list[str] = []
        secondary: list[str] = []
        for decl in decls:
            first, _, second = decl.partition("/")
            opts.append(first.strip())
            if second:
                secondary.append(second.strip())
        out.append(
            Param(kind="option", opts=tuple(opts), secondary_opts=tuple(secondary), **common)
        )
    return out


def _leaf(info: Any) -> Command:
    callback = info.callback
    name = info.name or _command_name(callback.__name__)
    help_text = inspect.cleandoc(info.help) if info.help is not None else inspect.getdoc(callback)
    return Command(name, help_text or "", bool(info.hidden), False, _params(callback))


def _group(app: typer.Typer, info: Any, name: str) -> Command:
    callback = _solved(info, "callback")
    params = _params(callback) if callback is not None else []
    group = Command(name, _group_help(info), bool(_solved(info, "hidden")), True, params)
    for command_info in app.registered_commands:
        command = _leaf(command_info)
        group.commands[command.name] = command
    for group_info in app.registered_groups:
        sub_app = group_info.typer_instance
        assert sub_app is not None  # add_typer() always names the Typer it adds
        sub_name = _solved(group_info, "name") or _command_name(
            _solved(group_info, "callback").__name__
        )
        group.commands[sub_name] = _group(sub_app, group_info, sub_name)
    return group


def command_tree(app: typer.Typer, name: str | None = None) -> Command:
    """The tree of commands ``app`` declares, rooted at a group named ``name``."""
    info = type(app.info)(typer_instance=app)
    return _group(app, info, name or _value(app.info.name) or "")
