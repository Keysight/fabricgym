import pytest

from fabricgym._config.fabric_paths import ReservedTopologyName, check_reserved_names, resolve_label
from tests.fabric_paths_helpers import pinned_paths

pytestmark = pytest.mark.unit


def _tree(tmp_path):
    lab = tmp_path / "lab" / "fabric"
    (lab / "deployed").mkdir(parents=True)
    (lab / "deployed" / "rack.yaml").write_text("file_kind: deployed_topology\nname: rack\n")
    return pinned_paths(tmp_path / "repo" / "fabric", lab), lab


@pytest.mark.parametrize(
    "rel,text",
    [
        ("deployed/localhost.yaml", "file_kind: deployed_topology\nname: localhost\n"),
        ("bound/mine.yaml", "file_kind: bound_topology\nname: localhost\n"),
        ("specs/x.yaml", "fabric: localhost\ntopology: flat\n"),
        ("bound/localhost@site.yaml", "file_kind: bound_topology\nname: localhost@site\n"),
    ],
)
def test_reserved_file_blocks_any_label(tmp_path, rel, text):
    paths, lab = _tree(tmp_path)
    (lab / rel).parent.mkdir(parents=True, exist_ok=True)
    (lab / rel).write_text(text)
    with pytest.raises(ReservedTopologyName, match=rel.split("/")[-1]):
        resolve_label(paths, "rack", "deployed")


def test_node_named_localhost_is_not_a_topology_name(tmp_path):
    paths, lab = _tree(tmp_path)
    (lab / "deployed" / "other.yaml").write_text("name: other\nnodes:\n  - name: localhost\n")
    check_reserved_names(paths)  # indented node names are not the topology name


def test_a_non_utf8_yaml_file_does_not_crash_label_resolution(tmp_path):
    paths, lab = _tree(tmp_path)
    (lab / "deployed" / "binary.yaml").write_bytes(b"\xff\xfe\x00name: rack\n")
    check_reserved_names(paths)  # skipped like an unreadable file
    assert resolve_label(paths, "rack", "deployed") == lab / "deployed" / "rack.yaml"
