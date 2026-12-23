import dataclasses

from fabricgym_docs.check import problems
from fabricgym_docs.collect_api import collect_api
from fabricgym_docs.docstrings import parse_docstring


def test_version_rules():
    api = collect_api()
    o = api.objects[0]
    o.doc = dataclasses.replace(parse_docstring("X."), since="v9.9.9", since_count=1)
    errors, _ = problems(api, "v0.16.0")
    assert any("v9.9.9" in e and "newer" in e for e in errors)
    o.doc = dataclasses.replace(parse_docstring("X."), since="soon", since_count=1)
    assert any("not a version" in e for e in problems(api, "v0.16.0")[0])
    o.doc = dataclasses.replace(parse_docstring("X."), since="v0.16.0", since_count=2)
    assert any("Since: lines" in e for e in problems(api, "v0.16.0")[0])


def test_member_older_than_parent():
    api = collect_api()
    o = next(x for x in api.objects if x.fields)
    o.doc = dataclasses.replace(parse_docstring("X."), since="v0.17.0", since_count=1)
    o.fields[0].doc = dataclasses.replace(parse_docstring("Y."), since="v0.16.0", since_count=1)
    assert any("earlier than" in e for e in problems(api, "v0.18.0")[0])


def test_undocumented_count_is_within_the_baseline():
    from fabricgym_docs.check import BASELINE

    _, missing = problems(collect_api(), "v0.16.0")
    assert missing <= int(BASELINE.read_text())


def test_placeholder_summary_counts_as_missing():
    api = collect_api()
    o = api.objects[0]
    o.doc = dataclasses.replace(parse_docstring("A real summary."), since="v0.16.0", since_count=1)
    before = problems(api, "v0.16.0")[1]
    o.doc = dataclasses.replace(parse_docstring("Undocumented."), since="v0.16.0", since_count=1)
    assert problems(api, "v0.16.0")[1] == before + 1


def _member_api():
    api = collect_api()
    o = next(x for x in api.objects if x.fields)
    o.doc = dataclasses.replace(parse_docstring("X."), since="v0.16.0", since_count=1)
    return api, o


def test_member_version_rules():
    for since, count, text in (
        ("v9.9.9", 1, "newer"),
        ("soon", 1, "not a version"),
        ("v0.16.0", 2, "Since: lines"),
    ):
        api, o = _member_api()
        o.fields[0].doc = dataclasses.replace(parse_docstring("Y."), since=since, since_count=count)
        assert any(o.fields[0].name in e and text in e for e in problems(api, "v0.16.0")[0]), since


def test_member_checked_under_untagged_parent():
    api, o = _member_api()
    o.doc = parse_docstring("X.")
    o.fields[0].doc = dataclasses.replace(parse_docstring("Y."), since="v9.9.9", since_count=1)
    assert any("newer" in e for e in problems(api, "v0.16.0")[0])


def test_param_version_rules():
    api = collect_api()
    o = next(x for x in api.objects if x.params)
    o.params[0].doc = dataclasses.replace(parse_docstring("Y."), since="soon", since_count=1)
    assert any("not a version" in e for e in problems(api, "v0.16.0")[0])


def test_local_version_suffix_is_ignored():
    from fabricgym_docs.check import _key

    assert _key("v0.16.0+branch.x") == _key("v0.16.0.dev3") == (0, 16, 0)


def test_detail_gaps_count_undescribed_members_and_bodiless_objects():
    from fabricgym_docs.check import detail_gaps

    api = collect_api()
    before = detail_gaps(api)
    o = next(
        x
        for x in api.objects
        if x.kind == "dataclass" and x.doc.has_detail and any(f.doc.summary for f in x.fields)
    )
    field = next(f for f in o.fields if f.doc.summary)
    field.doc = parse_docstring("")
    o.doc = parse_docstring("Only a summary.")
    after = detail_gaps(api)
    assert after["fields"] == before["fields"] + 1
    assert after["bodies"] == before["bodies"] + 1


def test_detail_gaps_exempt_constants_enums_exceptions_and_aliases_from_bodies():
    from fabricgym_docs.check import detail_gaps

    api = collect_api()
    before = detail_gaps(api)["bodies"]
    for o in api.objects:
        if o.kind in ("constant", "enum", "exception", "type alias"):
            o.doc = parse_docstring("Only a summary.")
    assert detail_gaps(api)["bodies"] == before


def test_detail_gaps_are_within_the_baseline():
    from fabricgym_docs.check import DETAIL_BASELINE, detail_gaps

    assert sum(detail_gaps(collect_api()).values()) <= int(DETAIL_BASELINE.read_text())


def _since(since: str):
    api = collect_api()
    api.objects[0].doc = dataclasses.replace(parse_docstring("X."), since=since, since_count=1)
    return api


def _newer(errors: list[str]) -> list[str]:
    return [e for e in errors if "newer" in e]


def test_between_releases_the_next_patch_minor_or_major_passes():
    for since in ("v0.19.1", "v0.20.0", "v1.0.0"):
        assert _newer(problems(_since(since), "v0.19.0")[0]) == [], since


def test_between_releases_a_version_past_the_next_fails():
    for since in ("v0.19.2", "v0.21.0", "v1.0.1", "v1.1.0", "v2.0.0"):
        errors = _newer(problems(_since(since), "v0.19.0")[0])
        assert any(since in e and "next release" in e for e in errors), since


def test_a_release_build_refuses_anything_newer_than_itself():
    errors = _newer(problems(_since("v1.1.0"), "v1.0.0", release=True)[0])
    assert any("v1.1.0" in e and "being built, v1.0.0" in e for e in errors)
    assert _newer(problems(_since("v1.0.0"), "v1.0.0", release=True)[0]) == []


def test_a_dev_version_counts_from_its_release():
    assert _newer(problems(_since("v1.0.0"), "v1.0.0.dev0")[0]) == []
    assert _newer(problems(_since("v1.1.0"), "v1.0.0.dev0")[0]) != []


def test_a_tag_pipeline_is_a_release_build(monkeypatch):
    from fabricgym_docs.check import is_release_build

    monkeypatch.delenv("GITHUB_REF_TYPE", raising=False)
    assert not is_release_build()
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    assert not is_release_build()
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    assert is_release_build()
