"""The installation description (``fabricgym-schema.json``) is pinned to the code.

Format 2 is a contract the tools that read it pin (docs/site/contributing/design/installation.md). Each
test checks one claim the description makes against the code that acts on it.
"""

from __future__ import annotations

import json
import re
import tomllib
import typing
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from fabricgym._cli import _tree
from fabricgym._cli._exit_codes import EXIT_NEEDS_ACCEPTANCE, EXIT_PLUGIN_NAMESPACE_CHANGED
from fabricgym._cli._installation_description import (
    CHOICE_SOURCES,
    DESCRIPTION_FILE,
    FORMAT,
    describe,
)
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.credentials import CREDENTIAL_MODELS
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.discovered import SiteDiscovered, discovered_path
from fabricgym._domain.fabric.layout import KINDS, bound_label, kind_named
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.site_logins import (
    LOGIN_PATHS,
    PLACEHOLDER_LOGIN,
    login_fields,
    login_labels,
)
from fabricgym._domain.fabric.spec import FabricSpec
from tests.fabric_paths_helpers import pinned_paths, shipped_platforms_library

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
IMPLICIT = {"fabric", "site", "label", "lab"}
SAMPLE = {"fabric": "clos", "site": "s1", "label": "clos@s1", "lab": "/labs/lab1"}


def _implicit(d: dict[str, Any], kind: str) -> set[str]:
    """Always-implicit placeholders plus the kind's own pattern parts (credentials: name)."""
    parts = {
        part
        for pattern in _kinds(d)[kind]["patterns"]
        for part in re.findall(r"\{(\w+)\}", pattern["path"])
    }
    return IMPLICIT | parts


# The model each kind's file is loaded with, for kinds that carry references.
MODELS: dict[str, Any] = {
    "fabric-spec": FabricSpec,
    "site": SiteSpec,
    "site-discovered": SiteDiscovered,
    "bound-topology": BoundTopology,
    "deployed-topology": DeployedTopology,
}


@pytest.fixture(scope="module")
def d() -> dict[str, Any]:
    return describe("0.0.0")


def _kinds(d: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k["kind"]: k for k in d["kinds"]}


def _classify(d: dict[str, Any], rel: str) -> tuple[str, dict[str, str]] | None:
    """Classify a lab-relative path the way a viewer does: by the description alone."""
    hits = []
    for k in d["kinds"]:
        for p in k["patterns"]:
            regex = "".join(
                f"(?P<{tok[1:-1]}>{d['part_pattern']})" if tok.startswith("{") else re.escape(tok)
                for tok in re.split(r"(\{\w+\})", p["path"])
                if tok
            )
            m = re.fullmatch(regex, rel)
            if m:
                hits.append((k["kind"], {**p.get("defaults", {}), **m.groupdict()}))
    assert len(hits) <= 1, f"{rel} matches more than one pattern: {hits}"
    return hits[0] if hits else None


def _commands(d: dict[str, Any]) -> Iterator[tuple[str, str, list[Any], dict[str, Any]]]:
    """(kind, role, argv, placeholders) for every argv the description holds."""
    for k in d["kinds"]:
        for role in ("producer", "preview", "scaffold", "teardown", "forget"):
            cmd = k.get(role)
            if cmd is None:
                continue
            placeholders = cmd.get("placeholders", {})
            yield k["kind"], role, cmd["argv"], placeholders
            if "needs_acceptance" in cmd:
                yield (
                    k["kind"],
                    f"{role}+accept",
                    cmd["argv"] + cmd["needs_acceptance"]["add_argv"],
                    placeholders,
                )
            if "plan" in cmd:
                yield k["kind"], f"{role}.plan", cmd["plan"], placeholders
        if "argv" in k.get("staleness", {}):
            yield k["kind"], "staleness", k["staleness"]["argv"], {}


def _flatten(argv: list[Any]) -> list[str]:
    """Every token, optional groups included (the fullest command a viewer can run)."""
    out: list[str] = []
    for tok in argv:
        out.extend(_flatten(tok) if isinstance(tok, list) else [tok])
    return out


def _fill(tok: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: SAMPLE.get(m.group(1), f"v-{m.group(1)}"), tok)


def _resolve(argv: list[str]) -> tuple[_tree.Command, list[str]]:
    """Walk the real Typer app's command tree down the leading command words.

    ``_tree`` reads what the apps declare; typer no longer supports reaching
    the click objects underneath (tests/unit/cli/test_typer_public_api.py)."""
    from fabricgym._cli.main import app

    cmd = _tree.command_tree(app, "fabricgym")
    rest = list(argv)
    while cmd.is_group and rest and rest[0] in cmd.commands:
        cmd = cmd.commands[rest.pop(0)]
    assert not cmd.is_group, f"{argv}: {rest[:1]} is not a subcommand"
    return cmd, rest


def _parse(cmd: _tree.Command, args: list[str]) -> tuple[dict[str, str], list[str]]:
    """Split ``args`` as click would: a boolean option is a flag, any other
    option takes the next token, and the rest are positional arguments."""
    by_opt = {o: p for p in cmd.params if p.kind == "option" for o in p.opts}
    values: dict[str, str] = {}
    positional: list[str] = []
    rest = list(args)
    while rest:
        tok = rest.pop(0)
        if tok.startswith("-"):
            param = by_opt[tok]
            if param.type_name != "boolean":
                assert rest, f"{tok} needs a value"
                values[param.name] = rest.pop(0)
        else:
            positional.append(tok)
    return values, positional


def test_every_kind_is_described_in_layout_order(d: dict[str, Any]) -> None:
    assert d["format"] == FORMAT == 2
    assert [k["kind"] for k in d["kinds"]] == [k.kind for k in KINDS]
    for k in d["kinds"]:
        layout = kind_named(k["kind"])
        assert [p["path"] for p in k["patterns"]] == [p.template for p in layout.patterns]
        assert k["origin"] == layout.origin
        assert k["schema"] == layout.schema
        assert k["shared"] is layout.shared
        assert "secrets" in k


def test_shared_kinds_are_the_setup_labs_share(d: dict[str, Any]) -> None:
    """Shared setup may live in the workspace for every lab; a pipeline's own files may not."""
    shared = {k["kind"] for k in d["kinds"] if k["shared"]}
    assert shared == {"credentials", "profile", "platform", "config-template"}


def test_every_schema_file_exists(d: dict[str, Any]) -> None:
    schemas = [k["schema"] for k in d["kinds"]] + [f["schema"] for f in d["installation_files"]]
    for schema in filter(None, schemas):
        assert (REPO / schema).is_file(), schema
    # A null schema is only for a kind or file with no model.
    assert {k["kind"] for k in d["kinds"] if k["schema"] is None} == {"config-template"}
    assert all(f["schema"] is not None for f in d["installation_files"])


def test_patterns_match_what_the_code_writes(
    d: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._cli.fabric import _resolve_output, fabric_app

    fabric_dir = tmp_path / "fabric"
    rel = lambda p: p.relative_to(fabric_dir).as_posix()  # noqa: E731

    assert _classify(d, rel(discovered_path("s1", fabric_dir))) == (
        "site-discovered",
        {"site": "s1"},
    )
    for site, stem in (("s1", "clos@s1"), ("local", "clos")):
        assert bound_label("clos", site) == stem
        bound = kind_named("bound-topology").path(fabric="clos", site=site)
        assert _classify(d, bound) == ("bound-topology", {"fabric": "clos", "site": site})
        # deploy -o {label}: the deployed file mirrors its bound file.
        deployed = _resolve_output(stem, "deployed", SimpleNamespace(fabric_dir=fabric_dir))  # type: ignore[arg-type]
        assert _classify(d, rel(deployed)) == (
            "deployed-topology",
            {"fabric": "clos", "site": site},
        )

    paths = pinned_paths(shipped_platforms_library(tmp_path), fabric_dir)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    runner = CliRunner()
    assert runner.invoke(fabric_app, ["init", "clos"]).exit_code == 0
    assert runner.invoke(fabric_app, ["init", "s1", "--site"]).exit_code == 0
    written = sorted(rel(p) for p in fabric_dir.rglob("*") if p.is_file())
    assert [_classify(d, w) for w in written] == [
        ("site", {"site": "s1"}),
        ("fabric-spec", {"fabric": "clos"}),
    ]


def test_producers_name_real_commands_and_flags(d: dict[str, Any]) -> None:
    seen = set()
    for kind, role, argv, _ in _commands(d):
        seen.add((kind, role))
        tokens = [_fill(t) for t in _flatten(argv)]
        cmd, rest = _resolve(tokens)
        opts = {o for p in cmd.params for o in (*p.opts, *p.secondary_opts)}
        for tok in rest:
            if tok.startswith("-"):
                assert tok in opts, f"{kind} {role}: {tok} is not an option of {argv[:2]}"
        # Every filled value lands in an option or an argument (none swallowed
        # by a flag, none left over for an argument the command lacks).
        _, positional = _parse(cmd, rest)
        arguments = [p for p in cmd.params if p.kind == "argument"]
        assert len(positional) <= len(arguments), f"{kind} {role}: extra {positional}"
        for p in arguments[len(positional) :]:
            assert not p.required, f"{kind} {role}: missing argument {p.name}"
    assert {
        ("site-discovered", "producer"),
        ("bound-topology", "producer"),
        ("bound-topology", "preview"),
        ("bound-topology", "staleness"),
        ("deployed-topology", "producer"),
        ("deployed-topology", "producer+accept"),
        ("deployed-topology", "teardown"),
        ("deployed-topology", "teardown.plan"),
        ("deployed-topology", "forget"),
        ("deployed-topology", "forget.plan"),
        ("fabric-spec", "scaffold"),
        ("site", "scaffold"),
        ("credentials", "scaffold"),
    } <= seen


def test_bound_preview_is_build_with_print(d: dict[str, Any]) -> None:
    bound = _kinds(d)["bound-topology"]
    assert bound["preview"]["argv"] == [*bound["producer"]["argv"], "--print"]
    assert bound["preview"]["effect"] == "local"
    assert bound["preview"]["placeholders"] == bound["producer"]["placeholders"]


def test_bound_build_keeps_the_topology_name(d: dict[str, Any]) -> None:
    producer = _kinds(d)["bound-topology"]["producer"]
    assert ["--name", "{name}"] in producer["argv"]
    assert producer["placeholders"]["name"] == {
        "from": "field",
        "kind": "bound-topology",
        "field": "name",
        "optional": True,
    }


def test_scaffolds_name_the_file_they_write(d: dict[str, Any]) -> None:
    # `fabric init`'s name argument is optional (a bare `init` shows help), so
    # the producer test cannot tell a scaffold that lost its name part.
    kinds = _kinds(d)
    assert "{fabric}" in kinds["fabric-spec"]["scaffold"]["argv"]
    assert "{site}" in kinds["site"]["scaffold"]["argv"]
    assert "{name}" in kinds["credentials"]["scaffold"]["argv"]


def test_credentials_scaffold_is_credentials_init(d: dict[str, Any]) -> None:
    scaffold = _kinds(d)["credentials"]["scaffold"]
    assert scaffold["argv"] == ["credentials", "init", "{name}", "--lab-dir", "{lab}"]
    assert scaffold["effect"] == "local"


def test_site_scaffold_takes_optional_platform_and_endpoints(d: dict[str, Any]) -> None:
    scaffold = _kinds(d)["site"]["scaffold"]
    assert ["--where", "{where}"] in scaffold["argv"]
    assert ["--endpoints", "{endpoints}"] in scaffold["argv"]
    user = {"from": "user", "pattern": "^[a-z0-9-]+$", "optional": True}
    for name in ("where", "endpoints"):
        assert {k: scaffold["placeholders"][name][k] for k in user} == user


def test_needs_acceptance_exit_code_is_the_cli_constant(d: dict[str, Any]) -> None:
    deploy = _kinds(d)["deployed-topology"]["producer"]
    assert deploy["needs_acceptance"] == {"exit_code": EXIT_NEEDS_ACCEPTANCE, "add_argv": ["--yes"]}


def test_plugin_namespace_changed_exit_code_is_published_at_the_top_level(
    d: dict[str, Any],
) -> None:
    # Exit 4 applies to every command, so it is not tied to one producer.
    assert d["exit_codes"] == {"plugin_namespace_changed": EXIT_PLUGIN_NAMESPACE_CHANGED}
    assert d["format"] == 2


def test_placeholders_are_declared_or_implicit(d: dict[str, Any]) -> None:
    kinds = _kinds(d)
    for kind, role, argv, placeholders in _commands(d):
        used = set(re.findall(r"\{(\w+)\}", " ".join(_flatten(argv))))
        implicit = _implicit(d, kind)
        assert used - implicit <= set(placeholders), f"{kind} {role}: undeclared {used - implicit}"
        assert not implicit & set(placeholders), f"{kind} {role}: declares an implicit placeholder"
        for name, p in placeholders.items():
            assert p["from"] in {"field", "user"}
            if p["from"] == "field":
                assert p["field"] in MODELS[p["kind"]].model_fields
                assert p["kind"] in kinds
            else:
                assert re.compile(p["pattern"])
            if p.get("optional"):
                # An optional value sits in an optional group, dropped when unset.
                groups = [t for t in argv if isinstance(t, list)]
                assert any(f"{{{name}}}" in g for g in groups), f"{kind} {role}: {name}"


def _kind_entry(kind: str) -> dict[str, Any]:
    return _kinds(describe("0"))[kind]


def _alternatives(schema: dict[str, Any], node: dict[str, Any]) -> list[dict[str, Any]]:
    """The object/array alternatives a schema node stands for ($ref, anyOf and oneOf followed:
    a credential store's entries are a oneOf of its kinds)."""
    if "$ref" in node:
        return _alternatives(schema, schema["$defs"][node["$ref"].rsplit("/", 1)[1]])
    for key in ("anyOf", "oneOf"):
        if key in node:
            return [alt for n in node[key] for alt in _alternatives(schema, n)]
    return [node]


def schema_has_path(schema: dict[str, Any], path: str) -> bool:
    """Whether ``path`` (slash-separated, ``*`` for any key or index) exists in ``schema``."""
    nodes = _alternatives(schema, schema)
    for seg in path.split("/"):
        nxt: list[dict[str, Any]] = []
        for n in nodes:
            if seg == "*":
                child = n.get("additionalProperties") or n.get("items")
                if isinstance(child, dict):
                    nxt += _alternatives(schema, child)
            elif seg in n.get("properties", {}):
                nxt += _alternatives(schema, n["properties"][seg])
        nodes = nxt
    return bool(nodes)


def credential_paths(model: type[BaseModel], prefix: str = "") -> set[str]:
    """Paths of every `credentials`/`credential_ref` field below the model's top level."""
    found: set[str] = set()
    for name, field in model.model_fields.items():
        here = f"{prefix}{name}"
        if prefix and name in {"credentials", "credential_ref"}:
            found.add(here)
        stack: list[tuple[Any, str]] = [(field.annotation, f"{here}/")]
        while stack:
            ann, at = stack.pop()
            if typing.get_origin(ann) is dict:
                stack.append((typing.get_args(ann)[1], f"{at}*/"))
            elif isinstance(ann, type) and issubclass(ann, BaseModel):
                found |= credential_paths(ann, at)
            else:
                stack += [(a, at) for a in typing.get_args(ann)]
    return found


def test_format_is_2() -> None:
    assert describe("0")["format"] == 2


def test_references_have_the_path_shape(d: dict[str, Any]) -> None:
    kinds = _kinds(d)
    for k in d["kinds"]:
        for r in k.get("references", []):
            assert set(r) <= {"path", "kind", "entry_of"}, r
            assert r["kind"] in kinds
            if "entry_of" in r:
                assert any(o["path"] == r["entry_of"] for o in k["references"])


def test_fabric_spec_profile_references_are_nested() -> None:
    spec = _kind_entry("fabric-spec")
    assert {"path": "roles/*/profile", "kind": "profile"} in spec["references"]
    assert {"path": "nodes/*/profile", "kind": "profile"} in spec["references"]
    assert {"path": "defaults/profile", "kind": "profile"} in spec["references"]


def test_site_references_cover_platform_store_and_logins() -> None:
    site = _kind_entry("site")
    assert {"path": "where", "kind": "platform"} in site["references"]
    assert {"path": "credentials", "kind": "credentials"} in site["references"]
    assert {
        "path": "inventory/chassis/credentials",
        "kind": "credentials",
        "entry_of": "credentials",
    } in site["references"]


def test_bound_topology_references_the_store() -> None:
    assert _kind_entry("bound-topology")["references"] == [
        {"path": "credentials", "kind": "credentials"}
    ]


def test_every_reference_and_choice_path_exists_in_its_schema(d: dict[str, Any]) -> None:
    for kind in d["kinds"]:
        for entry in kind.get("references", []) + kind.get("choices", []):
            schema = json.loads((REPO / kind["schema"]).read_text())
            assert schema_has_path(schema, entry["path"]), (kind["kind"], entry["path"])


def test_every_credentials_field_in_the_site_model_is_a_reference() -> None:
    assert credential_paths(SiteSpec) <= {r["path"] for r in _kind_entry("site")["references"]}


def test_login_paths_are_the_entry_references_of_the_site() -> None:
    entries = {r["path"] for r in _kind_entry("site")["references"] if "entry_of" in r}
    assert entries == set(LOGIN_PATHS)
    assert credential_paths(SiteSpec) == set(LOGIN_PATHS)


def test_login_labels_reads_every_login_path() -> None:
    site = SiteSpec.model_validate(
        {
            "site": "s1",
            "credentials": "store1",
            "inventory": {
                "credentials": "a",
                "chassis": {"kind": "k", "host": "h", "credentials": "b"},
            },
            "nodes": {"leaf1": {"credential_ref": "c", "gnmi": {"credential_ref": "d"}}},
        }
    )
    assert login_labels(site) == {"a", "b", "c", "d"}


def test_login_labels_skip_empty_and_placeholder_logins() -> None:
    """A scaffold's `""` and placeholder are not logins: no store entry is made for them."""
    site = SiteSpec.model_validate(
        {
            "site": "s1",
            "inventory": {
                "credentials": PLACEHOLDER_LOGIN,
                "chassis": {"kind": "k", "host": "h", "credentials": ""},
            },
            "nodes": {"leaf1": {"credential_ref": "c"}},
        }
    )
    assert login_labels(site) == {"c"}
    assert login_fields(site) == [
        ("inventory/credentials", PLACEHOLDER_LOGIN),
        ("inventory/chassis/credentials", ""),
        ("nodes/leaf1/credential_ref", "c"),
    ]
    assert login_labels(SiteSpec(site="s2")) == set()


def test_choices_have_the_shape_and_files_sources_name_kinds(d: dict[str, Any]) -> None:
    kinds = _kinds(d)
    for k in d["kinds"]:
        for c in k.get("choices", []):
            assert set(c) == {"path", "source"}
            if c["source"].startswith("files:"):
                assert c["source"][6:] in kinds


def test_every_reference_is_also_a_choice() -> None:
    for k in describe("0")["kinds"]:
        choices = {(c["path"], c["source"]) for c in k.get("choices", [])}
        for r in k.get("references", []):
            want = (
                "entries:credentials"
                if "entry_of" in r
                else "platforms"
                if r["kind"] == "platform"
                else f"files:{r['kind']}"
            )
            assert (r["path"], want) in choices, (k["kind"], r)


def test_where_takes_the_platforms_source_only() -> None:
    """`platforms` lists the platform files; a `files:platform` beside it would repeat
    the values and offer a Create for a kind with no scaffold."""
    site = _kind_entry("site")["choices"]
    assert [c["source"] for c in site if c["path"] == "where"] == ["platforms"]
    assert not [c for k in describe("0")["kinds"] for c in k.get("choices", [])
                if c["source"] == "files:platform"]  # fmt: skip


def test_choice_sources_are_known() -> None:
    for kind in describe("0")["kinds"]:
        for c in kind.get("choices", []):
            assert c["source"] in CHOICE_SOURCES or c["source"].startswith("files:")


def test_fixed_choices_are_declared() -> None:
    site = {(c["path"], c["source"]) for c in _kind_entry("site")["choices"]}
    assert ("where", "platforms") in site
    assert ("inventory/chassis/kind", "chassis-kinds") in site
    assert ("topology", "templates") in {
        (c["path"], c["source"]) for c in _kind_entry("fabric-spec")["choices"]
    }
    assert ("credentials/*/method", "credential-methods") in {
        (c["path"], c["source"]) for c in _kind_entry("credentials")["choices"]
    }


def test_inputs_name_described_kinds(d: dict[str, Any]) -> None:
    kinds = _kinds(d)
    for k in d["kinds"]:
        for i in k.get("inputs", []):
            assert i["kind"] in kinds
            assert i["by"] in {"parts", "hash"}
            if i["by"] == "hash":
                assert i["field"] in MODELS[k["kind"]].model_fields
    deployed = kinds["deployed-topology"]
    assert deployed["staleness"] == {"by": "hash", "field": "bound_source_hash"}


def test_secret_pointers_exist_in_schema(d: dict[str, Any]) -> None:
    secrets = _kinds(d)["credentials"]["secrets"]
    assert "credentials/*/password" in secrets
    schema = json.loads((REPO / "fabric/schemas/credentials.json").read_text())
    defs = schema["$defs"]
    for pointer in secrets:
        top, star, name = pointer.split("/")
        assert (top, star) == ("credentials", "*")
        assert top in schema["properties"]
        owners = [m.__name__ for m in CREDENTIAL_MODELS if name in defs[m.__name__]["properties"]]
        assert owners, pointer
        for owner in owners:
            assert defs[owner]["properties"][name].get("format") == "password", (owner, name)
    others = [k for k in d["kinds"] if k["kind"] != "credentials"]
    assert all(k["secrets"] == [] for k in others)


def test_part_pattern_refuses_option_like_names(d: dict[str, Any]) -> None:
    pattern = d["part_pattern"]
    assert re.fullmatch(pattern, "-rf") is None
    assert re.fullmatch(pattern, "--help") is None
    assert re.fullmatch(pattern, "clos")
    assert re.fullmatch(pattern, "my-clos")
    for bad in ("a.b", "x@y", "a/b", ""):
        assert re.fullmatch(pattern, bad) is None


def test_shipped_excludes_itself_and_local_files(d: dict[str, Any]) -> None:
    shipped = d["shipped"]
    assert shipped == sorted(shipped)
    assert DESCRIPTION_FILE not in shipped
    assert not [s for s in shipped if ".local." in s and not s.endswith(".example")]
    assert "config/fabricgym.yaml" in shipped
    assert "config/schemas/labs.json" in shipped


def test_committed_file_matches_describe() -> None:
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    committed = json.loads((REPO / DESCRIPTION_FILE).read_text())
    assert committed["fabricgym_version"] == version
    assert committed == describe(version)


def test_nos_fields_take_the_nos_source() -> None:
    """A spec's `nos` resolves through `kind_for_nos_name` (NOS names and aliases);
    a profile's `kind` is a device kind: two sources."""
    spec = {(c["path"], c["source"]) for c in _kind_entry("fabric-spec")["choices"]}
    for path in ("defaults/nos", "roles/*/nos", "nodes/*/nos"):
        assert (path, "nos") in spec
    profile = {(c["path"], c["source"]) for c in _kind_entry("profile")["choices"]}
    assert profile == {("kind", "nos-kinds")}
    assert {"nos", "nos-kinds"} <= CHOICE_SOURCES


def test_lab_commands_name_a_real_command_with_real_options(d: dict[str, Any]) -> None:
    assert d["lab_commands"] == {
        "choices": {
            "argv": ["lab", "choices", "--lab-dir", "{lab}", "--json"],
            "effect": "local",
        },
        "status": {
            "argv": ["lab", "status", "--lab-dir", "{lab}", "--json"],
            "effect": "local",
        },
        "init": {
            "argv": ["lab", "init", "--type", "{type}", "--lab-dir", "{lab}"],
            "effect": "local",
        },
        "remove": {
            "argv": ["lab", "remove", "{path}", "--lab-dir", "{lab}"],
            "effect": "local",
        },
    }
    for name, command in d["lab_commands"].items():
        tokens = [
            t.replace("{lab}", "/lab").replace("{type}", "t").replace("{path}", "p")
            for t in command["argv"]
        ]
        cmd, rest = _resolve(tokens)
        opts = {o for p in cmd.params for o in (*p.opts, *p.secondary_opts)}
        assert {t for t in rest if t.startswith("-")} <= opts, name
        values, positional = _parse(cmd, rest)
        assert values["lab_dir"] == "/lab" and positional == (["p"] if name == "remove" else [])


def test_lab_status_reads_the_kinds_the_description_lists(d: dict[str, Any]) -> None:
    from fabricgym._cli._installation_description import described_kinds

    assert described_kinds() == {k["kind"]: k for k in d["kinds"]}


def test_lab_commands_name_init(d: dict[str, Any]) -> None:
    assert d["lab_commands"]["init"]["argv"][:3] == ["lab", "init", "--type"]


def test_lab_commands_name_remove(d: dict[str, Any]) -> None:
    assert d["lab_commands"]["remove"]["argv"][:3] == ["lab", "remove", "{path}"]
