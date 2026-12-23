"""The setup questions and the settings file their answers go to (docs/site/contributing/design/installation.md#setup).

The questions are the ones the wizard has always asked, as data: each ``key`` is the
dotted settings path its answer is written to in ``<workspace>/config/fabricgym.local.yaml``,
and every answer is a string, parsed here. Two keys are not plain paths: ``hosts`` answers
a host name and ``hosts.user`` the SSH user for it, written together as
``hosts: {<name>: {user: <user>}}``; an empty ``hosts`` skips both.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

import yaml

from fabricgym._config.installation.components import Question
from fabricgym._config.installation.errors import InstallationError

LOCAL_SETTINGS: Final = "config/fabricgym.local.yaml"

_HOST = "hosts"
_HOST_USER = "hosts.user"
_YES_NO: Final = ("yes", "no")

CORE_QUESTIONS: Final[tuple[Question, ...]] = (
    Question(
        _HOST,
        "SSH host that deploys connect to, such as the one Linux host of a nic-host "
        "platform (empty to skip; you are asked again when a deploy first needs it)",
        "",
    ),
    Question(_HOST_USER, "SSH username for that host", "", depends_on=_HOST),
    Question(
        "results.base_dir",
        "Where to store experiment results (runs, reports, experiments)?",
        "results",
    ),
    Question(
        "containerlab.cleanup_after_run",
        "Auto-cleanup containers after experiments?",
        "yes",
        _YES_NO,
    ),
    Question(
        "workload_defaults.message_sizes_mb",
        "Default message sizes in MB, comma-separated (256; 256,1024; 256,512,1024,2048; "
        "or your own)",
        "256",
    ),
    Question("workload_defaults.repetitions", "Repetitions per size", "1"),
    Question("workload_defaults.quiet", "Quiet mode by default?", "no", _YES_NO),
)

_HEADER: Final = (
    "# FabricGym local settings: yours, overriding config/fabricgym.yaml beside it.\n"
    "# Written by `fabricgym setup` from the wizard's answers; the refresh never\n"
    "# changes it. Every available setting: config/fabricgym.local.yaml.example.\n"
)


def _yes_no(text: str) -> bool:
    word = text.strip().lower()
    if word in ("yes", "y", "true"):
        return True
    if word in ("no", "n", "false"):
        return False
    raise ValueError("answer yes or no")


def _sizes(text: str) -> list[float]:
    sizes = [float(part) for part in text.split(",") if part.strip()]
    if not sizes or any(size <= 0 for size in sizes):
        raise ValueError("give one or more positive sizes, comma-separated")
    return sizes


def _repetitions(text: str) -> int:
    value = int(text)
    if value < 1:
        raise ValueError("give a whole number of at least 1")
    return value


_PARSERS: Final[dict[str, Callable[[str], Any]]] = {
    "containerlab.cleanup_after_run": _yes_no,
    "workload_defaults.message_sizes_mb": _sizes,
    "workload_defaults.repetitions": _repetitions,
    "workload_defaults.quiet": _yes_no,
}


def _number(value: object) -> str:
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _as_answer(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ",".join(_number(v) for v in value)
    return _number(value)


def _get(data: Mapping[str, Any], dotted: str) -> object:
    node: object = data
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _set(data: dict[str, Any], dotted: str, value: object) -> None:
    *parents, last = dotted.split(".")
    node = data
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    node[last] = value


def read_local(workspace: Path) -> dict[str, Any]:
    """The workspace's local settings, or ``{}`` when it has none."""
    path = workspace / LOCAL_SETTINGS
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise InstallationError(f"Cannot read {path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def with_current_defaults(
    questions: Sequence[Question], current: Mapping[str, Any]
) -> list[Question]:
    """``questions`` with each default replaced by the answer ``current`` holds, if any."""
    hosts = current.get(_HOST)
    host, user = "", ""
    if isinstance(hosts, Mapping) and hosts:
        host = str(next(iter(hosts)))
        entry = hosts[host]
        user = str(entry.get("user", "")) if isinstance(entry, Mapping) else ""
    out: list[Question] = []
    for q in questions:
        if q.key == _HOST:
            default = host or q.default
        elif q.key == _HOST_USER:
            default = user or q.default
        else:
            value = _get(current, q.key)
            default = q.default if value is None else _as_answer(value)
        out.append(replace(q, default=default))
    return out


def settings_from_answers(
    answers: Mapping[str, str], questions: Sequence[Question]
) -> dict[str, Any]:
    """The nested settings ``answers`` stand for; raise naming any unknown or bad answer."""
    known = {q.key: q for q in questions}
    unknown = sorted(set(answers) - set(known))
    if unknown:
        raise InstallationError(
            f"Unknown setup answers: {', '.join(unknown)}. Known: {', '.join(known)}."
        )
    settings: dict[str, Any] = {}
    for key, text in answers.items():
        if key in (_HOST, _HOST_USER):
            continue
        q = known[key]
        if q.choices and text not in q.choices and key not in _PARSERS:
            raise InstallationError(f"Setup answer {key}={text!r}: choose one of {q.choices}.")
        try:
            value = _PARSERS.get(key, str)(text)
        except ValueError as exc:
            raise InstallationError(f"Setup answer {key}={text!r}: {exc}.") from exc
        _set(settings, key, value)
    host = answers.get(_HOST, "").strip()
    if host:
        settings[_HOST] = {host: {"user": answers.get(_HOST_USER, "").strip()}}
    return settings


def answer_error(question: Question, text: str) -> str | None:
    """Why ``text`` is not an answer to ``question``, as ``settings_from_answers`` says it; else None."""
    try:
        settings_from_answers({question.key: text}, [question])
    except InstallationError as exc:
        return str(exc)
    return None


def _same(key: str, a: str, b: str) -> bool:
    """Whether two answers to ``key`` mean the same setting."""
    parser = _PARSERS.get(key)
    if parser is not None:
        try:
            return bool(parser(a) == parser(b))
        except ValueError:
            pass
    return a.strip() == b.strip()


def without_defaults(answers: Mapping[str, str], questions: Sequence[Question]) -> dict[str, str]:
    """``answers`` minus those equal to their question's default, so a new settings file
    pins only what was chosen. ``hosts.user`` goes with ``hosts``."""
    defaults = {q.key: q.default for q in questions}
    kept = {
        key: text
        for key, text in answers.items()
        if key != _HOST_USER and not _same(key, text, defaults.get(key, ""))
    }
    if _HOST in kept and _HOST_USER in answers:
        kept[_HOST_USER] = answers[_HOST_USER]
    return kept


def changed_answers(
    answers: Mapping[str, str], questions: Sequence[Question], current: Mapping[str, Any]
) -> dict[str, tuple[str, str]]:
    """The answers that differ from ``current``, as key to (current answer, given answer).

    A rerun of setup writes these to the local settings file (``update_local``); the
    answers that match stay as they are.
    """
    now = {q.key: q.default for q in with_current_defaults(questions, current)}
    return {
        key: (now.get(key, ""), text)
        for key, text in answers.items()
        if not _same(key, now.get(key, ""), text)
    }


def write_local(workspace: Path, settings: Mapping[str, Any]) -> None:
    """Write a new local settings file holding the config version and ``settings``.

    Only for a file that does not exist yet; a rerun of setup changes it with
    ``update_local``, and the refresh never touches it (docs/site/contributing/design/installation.md#setup).
    """
    from fabricgym._config.settings import CURRENT_CONFIG_VERSION

    path = workspace / LOCAL_SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"config_version": CURRENT_CONFIG_VERSION, **settings}
    path.write_text(_HEADER + yaml.safe_dump(body, sort_keys=False))


def unanswered(questions: Sequence[Question], local: Mapping[str, Any]) -> list[Question]:
    """Core's questions whose setting ``local`` does not hold yet, for `config upgrade`.

    The host questions are left out (a host is asked for when first used), and so are a
    plugin's, which core's config version does not cover.
    """
    core = {q.key for q in CORE_QUESTIONS} - {_HOST, _HOST_USER}
    return [q for q in questions if q.key in core and _get(local, q.key) is None]


def upgrade_local(workspace: Path, settings: Mapping[str, Any]) -> None:
    """Add ``settings`` to the existing local settings file and bring its config version
    up to date. Settings the file already holds win over ``settings``."""
    from fabricgym._config.settings import CURRENT_CONFIG_VERSION, _deep_merge

    path = workspace / LOCAL_SETTINGS
    header = _HEADER if path.is_file() and path.read_text().startswith(_HEADER) else ""
    body = _deep_merge(dict(settings), read_local(workspace))
    body["config_version"] = CURRENT_CONFIG_VERSION
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + yaml.safe_dump(body, sort_keys=False))


def update_local(
    workspace: Path, changed: Mapping[str, str], questions: Sequence[Question]
) -> None:
    """Write the ``changed`` answers into the existing local settings file.

    Every other setting stays, the ones the wizard does not ask about included. A changed
    host replaces the host the wizard offered (the first), extra fields included, and keeps
    the others; a changed user alone updates just that field; an empty
    host answer leaves ``hosts`` alone. Comments are not kept, the header is.
    """
    from fabricgym._config.settings import _deep_merge

    path = workspace / LOCAL_SETTINGS
    body = read_local(workspace)
    answers = dict(changed)
    if _HOST in answers or _HOST_USER in answers:
        for q in with_current_defaults(questions, body):
            if q.key in (_HOST, _HOST_USER):
                answers.setdefault(q.key, q.default)
    settings = settings_from_answers(answers, questions)
    new_host = settings.pop(_HOST, None)
    body = _deep_merge(body, settings)
    if new_host:
        hosts = body.get(_HOST)
        hosts = hosts if isinstance(hosts, dict) else {}
        kept = list(hosts.items())[1:]
        if _HOST in changed:
            body[_HOST] = {**new_host, **{k: v for k, v in kept if k not in new_host}}
        else:  # only the user changed: the host's other fields stay
            body[_HOST] = _deep_merge(hosts, new_host)
    path.write_text(_HEADER + yaml.safe_dump(body, sort_keys=False))
