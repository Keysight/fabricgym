import pytest
from typer.testing import CliRunner

from fabricgym._application.impairments.ledger import Ledger, LedgerEntry, Owner
from fabricgym._cli.impairments import impairments_app
from tests.fabric_paths_helpers import pin, pinned_paths

pytestmark = pytest.mark.unit
runner = CliRunner()


def _seed(tmp_path, monkeypatch):
    lab = tmp_path / "lab-a" / "fabric"
    lab.mkdir(parents=True)
    lib = tmp_path / "repo" / "fabric"
    lib.mkdir(parents=True)
    pin(monkeypatch, pinned_paths(lib, lab))
    monkeypatch.setattr("fabricgym._cli.impairments._paths", lambda: pinned_paths(lib, lab))
    Ledger(lab, "clos@lab").add(
        LedgerEntry("up1", "tests.fake", {"target": {"id": "up1"}}, 1, Owner.current("r"))
    )
    return lab


def test_list_shows_entry_and_owner_state(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    result = runner.invoke(impairments_app, ["list"])
    assert result.exit_code == 0, result.output
    assert "clos@lab" in result.output and "up1" in result.output and "live" in result.output


def test_forget_requires_confirmation(tmp_path, monkeypatch):
    lab = _seed(tmp_path, monkeypatch)
    result = runner.invoke(impairments_app, ["forget", "clos@lab", "up1"], input="n\n")
    assert result.exit_code == 1
    assert Ledger(lab, "clos@lab").entries()
    result = runner.invoke(impairments_app, ["forget", "clos@lab", "up1", "--yes"])
    assert result.exit_code == 0 and not Ledger(lab, "clos@lab").entries()


def test_recover_refuses_live_owner(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    result = runner.invoke(impairments_app, ["recover", "clos@lab"])
    assert result.exit_code == 1 and "live run" in result.output


def test_corrupt_ledger_reported_by_list_and_recover(tmp_path, monkeypatch):
    lab = _seed(tmp_path, monkeypatch)
    Ledger(lab, "clos@lab").path.write_text("entries: [1]\n")
    result = runner.invoke(impairments_app, ["list"])
    assert result.exit_code == 1 and "corrupt" in result.output
    result = runner.invoke(impairments_app, ["recover", "clos@lab"])
    assert result.exit_code == 1 and "corrupt" in result.output


def test_unknown_name_exits_1(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    result = runner.invoke(impairments_app, ["recover", "nope"])
    assert result.exit_code == 1 and "No impairment ledger" in result.output
