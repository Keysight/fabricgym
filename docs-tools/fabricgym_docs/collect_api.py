"""Collect the public API: every namespace, every export, its members.

An export is resolved to the object it names through the namespace shim's
static ``_EXPORTS`` map where it has one, else the runtime object's own
module, else — for a submodule export — the submodule. griffe supplies what
only the source has (docstrings, attribute docstrings, annotations with
canonical paths); the runtime supplies what only it has (whether a class is
a dataclass or a Pydantic model, a Pydantic field's description).
"""

from __future__ import annotations

import dataclasses
import enum
import importlib
import inspect
import re
import types
import typing
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from griffe import Alias, GriffeLoader, Kind

from fabricgym._api_meta import NAMESPACES

from .config import SHARED_HOMES, SharedHome
from .docstrings import ParsedDoc, parse_docstring


@dataclass
class Member:
    name: str
    kind: str
    annotation: object
    default: str | None
    doc: ParsedDoc
    signature: str = ""


@dataclass
class ApiObject:
    qualname: str
    aliases: tuple[str, ...]
    namespace: str
    name: str
    defining: str
    kind: str
    doc: ParsedDoc
    signature: str
    fields: list[Member] = field(default_factory=list)
    methods: list[Member] = field(default_factory=list)
    params: list[Member] = field(default_factory=list)
    returns: object = None
    homes: tuple[str, ...] = ()
    shared_home: str | None = None
    page: str = ""
    source: str = ""


@dataclass
class Namespace:
    name: str
    doc: ParsedDoc
    stability: str
    since: str
    exports: tuple[str, ...]
    submodules: dict[str, str]
    page: str


@dataclass
class Api:
    namespaces: list[Namespace]
    objects: list[ApiObject]
    errors: list[str]


def ns_dir(namespace: str) -> str:
    return namespace.removeprefix("fabricgym.").replace(".", "/")


def home_dir(home: SharedHome) -> str:
    """A shared home's reference directory, inside the namespace it is under."""
    return f"reference/{ns_dir(home.under)}/{home.slug}"


def _target(mod: types.ModuleType, name: str) -> tuple[str, str] | None:
    """(module, attribute) an export names, or None for a submodule export."""
    exports = getattr(mod, "_EXPORTS", {})
    if name in exports:
        t = exports[name]
        return (t, name) if isinstance(t, str) else (t[0], t[1])
    obj = getattr(mod, name)
    if isinstance(obj, types.ModuleType):
        return None
    module = getattr(obj, "__module__", None)
    qual = getattr(obj, "__qualname__", None)
    if module and qual and not isinstance(obj, (str, int, float, tuple, dict)):
        return module, qual
    return mod.__name__, name


def _kind(obj: object, g: Any) -> str:
    if inspect.isclass(obj):
        if issubclass(obj, BaseException):
            return "exception"
        if issubclass(obj, enum.Enum):
            return "enum"
        if getattr(obj, "_is_protocol", False):
            return "protocol"
        if hasattr(obj, "model_fields"):
            return "model"
        if dataclasses.is_dataclass(obj):
            return "dataclass"
        return "class"
    if getattr(g, "kind", None) is Kind.FUNCTION or inspect.isfunction(obj):
        return "function"
    if typing.get_origin(obj) is not None or isinstance(obj, types.UnionType):
        return "type alias"
    return "constant"


def _source(g: Any) -> str:
    """Package-relative source path (``fabricgym/...``), independent of the cwd."""
    try:
        return str(g.relative_package_filepath.as_posix())
    except Exception:  # no file behind it
        return ""


def _doc_of(g: Any) -> ParsedDoc:
    ds = getattr(g, "docstring", None)
    return parse_docstring(ds.value if ds else None)


def _final(g: Any) -> Any:
    if isinstance(g, Alias):
        try:
            return g.final_target
        except Exception:  # an alias to something griffe cannot load
            return g
    return g


def _param_text(p: Any) -> str:
    text = str(p.name)
    if p.annotation is not None:
        text += f": {p.annotation}"
    if p.default is not None:
        text += f" = {p.default}"
    return text


def _signature(name: str, g: Any) -> str:
    params = [p for p in g.parameters if p.name not in ("self", "cls")]
    ret = f" -> {g.returns}" if g.returns is not None else ""
    return f"{name}({', '.join(_param_text(p) for p in params)}){ret}"


def _methods(g: Any) -> list[Member]:
    out = []
    for name, m in g.members.items():
        m = _final(m)
        if name.startswith("_") or getattr(m, "kind", None) is not Kind.FUNCTION:
            continue
        kind = "property" if "property" in getattr(m, "labels", set()) else "method"
        out.append(Member(name, kind, m.returns, "", _doc_of(m), _signature(name, m)))
    return out


_ADDRESS = re.compile(r" at 0x[0-9a-fA-F]+")


def _render_default(value: object, errors: list[str], where: str, source: str | None = None) -> str:
    """A default as text that is the same in every process: functions and
    classes by ``__qualname__``, everything else by ``repr``; a result that
    still carries a memory address is an error, never emitted."""
    qual = getattr(value, "__qualname__", None)
    if isinstance(qual, str) and not isinstance(value, (str, int, float, bool, tuple, dict, list)):
        return qual
    text = repr(value)
    if _ADDRESS.search(text) and source and not _ADDRESS.search(source):
        return source  # a sentinel object: the name the source gives it
    if _ADDRESS.search(text):
        errors.append(f"{where} has a default that renders with a memory address: {text}")
        return ""
    return text


def _source_default(gm: Any) -> str | None:
    value = getattr(gm, "value", None)
    return None if value is None else str(value)


def _dataclass_fields(obj: Any, g: Any, errors: list[str], where: str) -> list[Member]:
    out = []
    for f in dataclasses.fields(obj):
        if f.name.startswith("_"):
            continue
        gm = _final(g.members.get(f.name)) if f.name in g.members else None
        if f.default is not dataclasses.MISSING:
            default: str | None = _render_default(
                f.default, errors, f"{where}.{f.name}", _source_default(gm)
            )
        elif f.default_factory is not dataclasses.MISSING:
            default = f"{getattr(f.default_factory, '__name__', 'factory')}()"
        else:
            default = None
        annotation = gm.annotation if gm is not None else str(f.type)
        out.append(
            Member(
                f.name, "field", annotation, default, _doc_of(gm) if gm is not None else ParsedDoc()
            )
        )
    return out


def _model_fields(obj: Any, g: Any, errors: list[str], where: str) -> list[Member]:
    out = []
    for name, f in obj.model_fields.items():
        gm = _final(g.members.get(name)) if name in g.members else None
        if f.description and gm is not None and getattr(gm, "docstring", None):
            errors.append(
                f"{where}.{name} is documented twice, in Field(description=...) and an attribute "
                "docstring; keep one"
            )
        default = None if f.is_required() else _render_default(f.default, errors, f"{where}.{name}")
        doc = (
            parse_docstring(f.description)
            if f.description
            else (_doc_of(gm) if gm is not None else ParsedDoc())
        )
        extra = f.json_schema_extra if isinstance(f.json_schema_extra, dict) else {}
        if "since" in extra:
            doc = dataclasses.replace(
                doc, since=str(extra["since"]), since_count=doc.since_count + 1
            )
        annotation = gm.annotation if gm is not None else str(f.annotation)
        out.append(Member(name, "field", annotation, default, doc))
    return out


def _class_attributes(g: Any) -> list[Member]:
    out = []
    for name, m in g.members.items():
        m = _final(m)
        if name.startswith("_") or getattr(m, "kind", None) is not Kind.ATTRIBUTE:
            continue
        out.append(
            Member(
                name, "field", m.annotation, None if m.value is None else str(m.value), _doc_of(m)
            )
        )
    return out


def _page_names(names: Sequence[str]) -> dict[str, str]:
    """File stem per export: its name, unless another export in the same
    directory differs from it only by case, in which case the lower-case
    one gets a suffix, so a case-insensitive filesystem keeps both."""
    lower = defaultdict(list)
    for n in names:
        lower[n.lower()].append(n)
    out = {}
    for n in names:
        clash = len(lower[n.lower()]) > 1 and not n[:1].isupper()
        out[n] = f"{n}-{'function' if not n.isupper() else 'value'}" if clash else n
    return out


def collect_api(
    namespaces: Mapping[str, tuple[str, str]] = NAMESPACES,
    shared_homes: Sequence[SharedHome] = SHARED_HOMES,
) -> Api:
    loader = GriffeLoader(docstring_parser="google")
    pkg = loader.load("fabricgym")
    errors: list[str] = []
    homes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    runtime: dict[str, object] = {}
    ns_out: list[Namespace] = []
    for ns in sorted(namespaces):
        stability, since = namespaces[ns]
        mod = importlib.import_module(ns)
        subs: dict[str, str] = {}
        for name in sorted(mod.__all__):
            target = _target(mod, name)
            if target is None:
                subs[name] = getattr(mod, name).__name__
                continue
            defining = f"{target[0]}.{target[1]}"
            homes[defining].append((ns, name))
            runtime[defining] = getattr(mod, name)
        ns_out.append(
            Namespace(
                ns,
                parse_docstring(mod.__doc__),
                stability,
                since,
                tuple(sorted(mod.__all__)),
                subs,
                f"reference/{ns_dir(ns)}/index.md",
            )
        )

    shared_by_name = {n: h for h in shared_homes for n in h.names}
    errors += [
        f"shared home {h.slug} is under {h.under}, which does not export it"
        for h in shared_homes
        if h.under not in h.namespaces
    ]
    placed: list[tuple[str, str, str, ApiObject]] = []  # (dir, name, defining, object)
    for defining in sorted(homes):
        where = sorted(homes[defining])
        ns_set = {ns for ns, _ in where}
        name = where[0][1]
        shared = None
        if len(ns_set) > 1:
            home = shared_by_name.get(name)
            if home is None or not ns_set <= home.namespaces:
                errors.append(
                    f"{name} is exported from {' and '.join(sorted(ns_set))} with no shared home "
                    "declared for it in fabricgym_docs/config.py"
                )
                continue
            shared = home
        try:
            g = _final(pkg[defining.removeprefix("fabricgym.")])
        except KeyError:
            errors.append(f"griffe cannot find {defining}, exported as {where[0][0]}.{name}")
            continue
        obj = runtime[defining]
        kind = _kind(obj, g)
        o = ApiObject(
            qualname=f"{where[0][0]}.{name}",
            aliases=tuple(f"{ns}.{n}" for ns, n in where[1:]),
            namespace=where[0][0],
            name=name,
            defining=defining,
            kind=kind,
            doc=_doc_of(g),
            signature="",
            homes=tuple(sorted(ns_set)),
            shared_home=shared.slug if shared else None,
            source=_source(g),
        )
        if kind == "function":
            o.signature = _signature(name, g)
            o.params = [
                Member(
                    p.name,
                    "param",
                    p.annotation,
                    None if p.default is None else str(p.default),
                    ParsedDoc(
                        summary=o.doc.params.get(p.name, ""),
                        body=o.doc.param_bodies.get(p.name, ""),
                    ),
                )
                for p in g.parameters
                if p.name not in ("self", "cls")
            ]
            o.returns = g.returns
        elif kind == "dataclass":
            o.fields, o.methods = _dataclass_fields(obj, g, errors, o.qualname), _methods(g)
        elif kind == "model":
            o.fields, o.methods = _model_fields(obj, g, errors, o.qualname), _methods(g)
        elif kind in ("class", "protocol", "exception", "enum"):
            o.fields, o.methods = _class_attributes(g), _methods(g)
        else:
            value = getattr(g, "value", None)
            o.signature = (
                f"{name}: {g.annotation} = {value}"
                if getattr(g, "annotation", None)
                else f"{name} = {value}"
            )
        directory = home_dir(shared) if shared else f"reference/{ns_dir(o.namespace)}"
        placed.append((directory, name, defining, o))

    by_dir: dict[str, list[str]] = defaultdict(list)
    for directory, name, _, _ in placed:
        by_dir[directory].append(name)
    stems = {d: _page_names(names) for d, names in by_dir.items()}
    objects = []
    for directory, name, _, o in placed:
        o.page = f"{directory}/{stems[directory][name]}.md"
        objects.append(o)
    return Api(ns_out, objects, errors)
