"""TrialContext / ArtifactHandle round-trip."""

import pytest

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.trial_artifacts import ArtifactHandle, TrialContext

pytestmark = pytest.mark.unit


def test_save_bytes_round_trip(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    handle = ctx.save_artifact("dump", b"\x00payload")
    assert handle.name == "dump"
    assert handle.path == tmp_path / "dump.bin"
    assert handle.read_bytes() == b"\x00payload"
    with pytest.raises(ValueError):
        handle.read_dataframe()


def test_save_dataframe_round_trip(tmp_path):
    pd = pytest.importorskip("pandas")
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    frame = pd.DataFrame({"metric": [1.0, 2.0]})
    handle = ctx.save_artifact("sweep", frame)
    assert handle.path == tmp_path / "sweep.csv"
    assert handle.read_dataframe()["metric"].tolist() == [1.0, 2.0]


def test_duplicate_name_rejected(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    ctx.save_artifact("dump", b"one")
    with pytest.raises(WorkloadError):
        ctx.save_artifact("dump", b"two")


@pytest.mark.parametrize("name", ["../escape", "probe\n", "", ".hidden", "-lead", "a/b"])
def test_bad_name_rejected(tmp_path, name):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    with pytest.raises(WorkloadError, match="invalid artifact name"):
        ctx.save_artifact(name, b"x")


def test_unsupported_payload_rejected(tmp_path):
    # An arbitrary object, not a mapping: mappings are a supported
    # payload (written as JSON), so they no longer stand in for "type we
    # don't handle".
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    with pytest.raises(WorkloadError, match="unsupported artifact payload"):
        ctx.save_artifact("nope", object())


def test_handles_property_collects(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    ctx.save_artifact("a", b"1")
    ctx.save_artifact("b", b"2")
    assert sorted(ctx.handles) == ["a", "b"]
    assert all(isinstance(h, ArtifactHandle) for h in ctx.handles.values())


def test_handles_is_a_copy(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    ctx.save_artifact("a", b"1")
    ctx.handles.clear()
    assert sorted(ctx.handles) == ["a"]


# --- JSON and text payloads ---------------------------------------------


def test_save_mapping_round_trip(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    handle = ctx.save_artifact("request", {"dscp": 3, "pfc": [3]})
    assert handle.path == tmp_path / "request.json"
    import json

    assert json.loads(handle.read_bytes()) == {"dscp": 3, "pfc": [3]}


def test_save_sequence_round_trip(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    handle = ctx.save_artifact("sizes", [128, 256])
    assert handle.path == tmp_path / "sizes.json"


def test_save_str_round_trip(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    handle = ctx.save_artifact("notes", "two lines\nof text\n")
    assert handle.path == tmp_path / "notes.txt"
    assert handle.read_bytes() == b"two lines\nof text\n"


def test_unserializable_mapping_is_a_named_error(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    with pytest.raises(WorkloadError, match="not JSON-serializable"):
        ctx.save_artifact("bad", {"path": object()})


# --- attaching a file written out of band --------------------------------


def test_attach_registers_an_existing_file(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    written = tmp_path / "trial_request.json"
    written.write_text('{"a": 1}')

    handle = ctx.attach_artifact("trial_request", written)

    assert handle.path == written
    assert ctx.handles["trial_request"].read_bytes() == b'{"a": 1}'


def test_attach_rejects_a_missing_file(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    with pytest.raises(WorkloadError, match="does not exist"):
        ctx.attach_artifact("ghost", tmp_path / "nope.json")


def test_attach_shares_the_name_namespace_with_save(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    written = tmp_path / "dump.json"
    written.write_text("{}")
    ctx.save_artifact("dump", b"x")

    with pytest.raises(WorkloadError, match="already saved"):
        ctx.attach_artifact("dump", written)


def test_attach_rejects_a_directory(tmp_path):
    ctx = TrialContext(artifacts_dir=tmp_path, repetition=0)
    (tmp_path / "subdir").mkdir()
    with pytest.raises(WorkloadError, match="not a file"):
        ctx.attach_artifact("subdir", tmp_path / "subdir")


def test_impairments_default_to_an_empty_mapping(tmp_path):
    a = TrialContext(artifacts_dir=tmp_path, repetition=0)
    b = TrialContext(artifacts_dir=tmp_path, repetition=0)
    assert dict(a.impairments) == {}
    assert a.impairments is not b.impairments
