"""The parts of griffe the generator uses, pinned."""

from griffe import DocstringSectionKind, ExprName, GriffeLoader, Kind


def test_griffe_surface(module_dir):
    (module_dir / "throwaway_g.py").write_text(
        '"""Module doc."""\n'
        "from dataclasses import dataclass\n\n"
        "class Other:\n    pass\n\n"
        "@dataclass\nclass Thing:\n"
        '    """A thing.\n\n    Args:\n        n: how many.\n    """\n\n'
        "    other: Other\n"
        '    """The other one."""\n'
        "    n: int = 3\n\n"
        "def f(a: Other, b: int = 2) -> str:\n"
        '    """Do it.\n\n    Args:\n        a: the input.\n\n    Returns:\n        Text.\n    """\n'
        '    return ""\n'
    )
    mod = GriffeLoader(docstring_parser="google").load("throwaway_g")
    thing = mod["Thing"]
    assert thing.kind is Kind.CLASS
    other = thing.members["other"]
    assert other.docstring.value == "The other one."
    names = [t for t in other.annotation.iterate(flat=True) if isinstance(t, ExprName)]
    assert names and names[0].canonical_path == "throwaway_g.Other"
    f = mod["f"]
    assert f.kind is Kind.FUNCTION
    assert [p.name for p in f.parameters] == ["a", "b"]
    assert str(f.parameters["b"].default) == "2"
    kinds = [s.kind for s in f.docstring.parse("google")]
    assert DocstringSectionKind.parameters in kinds and DocstringSectionKind.returns in kinds
