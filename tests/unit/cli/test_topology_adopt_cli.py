from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.fabric_paths_helpers import library_only
from tests.unit.cli.helpers import write_credentials, write_minimal_bound

runner = CliRunner()


@pytest.fixture(autouse=True)
def _library_only(monkeypatch):
    """Path inputs outside every hierarchy fall to the write target; ignore the real config."""
    library_only(monkeypatch)


class TestTopologyAdoptDiffMode:
    def test_no_diff_prints_no_changes(self, tmp_path):
        bound_path = tmp_path / "b.yaml"
        write_minimal_bound(bound_path)
        creds_path = tmp_path / "creds.yaml"
        write_credentials(creds_path)

        with (
            patch("fabricgym._infrastructure.fabric.adopt.probe_all") as mock_probe,
            patch("fabricgym._cli.fabric.build_node_executors") as mock_be,
        ):
            from fabricgym._domain.fabric.bound import BoundTopology

            existing = BoundTopology.load_yaml(bound_path)
            mock_probe.return_value = existing
            mock_be.return_value = ({}, {})

            r = runner.invoke(
                app,
                [
                    "fabric",
                    "adopt",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )
        assert r.exit_code == 0, r.output
        assert "no changes" in r.output.lower()


class TestTopologyAdoptApply:
    def test_apply_writes_back(self, tmp_path):
        bound_path = tmp_path / "b.yaml"
        write_minimal_bound(bound_path, with_l3=False)
        creds_path = tmp_path / "creds.yaml"
        write_credentials(creds_path)

        from fabricgym._domain.fabric.bound import BoundTopology

        existing = BoundTopology.load_yaml(bound_path)
        # Build a "discovered" version with L3 populated
        discovered_node = existing.nodes[0].model_copy(
            update={
                "interfaces": [
                    existing.nodes[0]
                    .interfaces[0]
                    .model_copy(update={"ip": "32.1.1.0", "prefix_len": 31})
                ],
                "bgp_asn": 65003,
                "router_id": "10.0.0.3",
            }
        )
        discovered = existing.model_copy(update={"nodes": [discovered_node]})

        with (
            patch("fabricgym._infrastructure.fabric.adopt.probe_all", return_value=discovered),
            patch("fabricgym._cli.fabric.build_node_executors", return_value=({}, {})),
        ):
            r = runner.invoke(
                app,
                [
                    "fabric",
                    "adopt",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--apply",
                ],
            )

        assert r.exit_code == 0, r.output
        reloaded = BoundTopology.load_yaml(bound_path)
        assert reloaded.nodes[0].interfaces[0].ip == "32.1.1.0"
        assert reloaded.nodes[0].bgp_asn == 65003

    def test_apply_atomicity_on_probe_failure(self, tmp_path):
        bound_path = tmp_path / "b.yaml"
        write_minimal_bound(bound_path)
        creds_path = tmp_path / "creds.yaml"
        write_credentials(creds_path)

        original_text = bound_path.read_text()
        with (
            patch(
                "fabricgym._infrastructure.fabric.adopt.probe_all",
                side_effect=RuntimeError("ssh down"),
            ),
            patch("fabricgym._cli.fabric.build_node_executors", return_value=({}, {})),
        ):
            r = runner.invoke(
                app,
                [
                    "fabric",
                    "adopt",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--apply",
                ],
            )

        assert r.exit_code != 0
        assert bound_path.read_text() == original_text  # unchanged


class TestTopologyAdoptErrors:
    def test_missing_credentials(self, tmp_path):
        bound_path = tmp_path / "b.yaml"
        # Write bound without `credentials:` field
        write_minimal_bound(bound_path)
        text = bound_path.read_text().replace("credentials: physical-lab\n", "")
        bound_path.write_text(text)

        r = runner.invoke(app, ["fabric", "adopt", "--topology", str(bound_path)])
        assert r.exit_code != 0
        assert "No credentials available" in r.output

    def test_bgpd_unreachable_surfaces_node_and_stderr(self, tmp_path):
        from fabricgym._infrastructure.fabric.nos_adapter import BgpdUnreachable

        bound_path = tmp_path / "b.yaml"
        write_minimal_bound(bound_path)
        creds_path = tmp_path / "creds.yaml"
        write_credentials(creds_path)

        with (
            patch(
                "fabricgym._infrastructure.fabric.adopt.probe_all",
                side_effect=BgpdUnreachable(
                    node="spine-a", stderr="Failure to communicate[13] to bgpd"
                ),
            ),
            patch("fabricgym._cli.fabric.build_node_executors", return_value=({}, {})),
        ):
            r = runner.invoke(
                app,
                [
                    "fabric",
                    "adopt",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert r.exit_code != 0
        assert "spine-a" in r.output
        assert "Failure to communicate" in r.output
