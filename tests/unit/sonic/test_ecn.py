"""SONiC ECN marking: reads and writes of a queue's WRED binding in CONFIG_DB.

The commands run in a real bash against a stand-in `sonic-db-cli` that keeps a
dict CONFIG_DB in a JSON file, so quoting and batching are exercised as written.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fabricgym.fabric import NotSupportedByDriver, SwitchReadsDefault
from fabricgym.sonic import ecn
from fabricgym.sonic.driver import SONiCDriver

_FAKE_CLI = f"""#!{sys.executable}
import fnmatch, json, os, sys
path = os.environ["FAKE_CONFIG_DB"]
db = json.load(open(path))
assert sys.argv[1] == "CONFIG_DB", sys.argv
op, args = sys.argv[2], sys.argv[3:]
if os.environ.get("FAKE_FAIL") == op:
    sys.exit("database unavailable")
if op == "HGET":
    v = db.get(args[0], {{}}).get(args[1])
    print("" if v is None else v)
elif op == "HSET":
    entry = db.setdefault(args[0], {{}})
    pairs = args[1:]
    assert len(pairs) % 2 == 0
    for i in range(0, len(pairs), 2):
        entry[pairs[i]] = pairs[i + 1]
elif op == "HDEL":
    db.get(args[0], {{}}).pop(args[1], None)
elif op == "DEL":
    db.pop(args[0], None)
elif op == "EXISTS":
    print(1 if args[0] in db else 0)
elif op == "KEYS":
    for k in sorted(db):
        if fnmatch.fnmatchcase(k, args[0]):
            print(k)
elif op == "EVAL":
    # Only ecn's own scripts, recognised by their exact text, so a quoting
    # slip on the way through bash fails here. Each branch mirrors its script.
    script, numkeys, argv = args[0], args[1], args[2:]
    assert numkeys == "0", numkeys
    if script == {ecn._DROP_UNUSED_LUA!r}:
        name = argv[0]
        refs = {{name, "[WRED_PROFILE|" + name + "]"}}
        used = any(
            db[k].get("wred_profile") in refs for k in db if fnmatch.fnmatchcase(k, "QUEUE|*")
        )
        print(0 if used or db.pop("WRED_PROFILE|" + name, None) is None else 1)
    elif script == {ecn._READ_LUA!r}:
        queue, ports = argv[0], argv[1:]
        for p in ports:
            v = db.get("QUEUE|" + p + "|" + queue, {{}}).get("wred_profile")
            print("" if v is None else v)
        for k in db:
            if fnmatch.fnmatchcase(k, "QUEUE|*") and ("," in k or "-" in k):
                print(k)
    else:
        sys.exit("unknown script: " + script)
else:
    sys.exit("unsupported " + op)
json.dump(db, open(path, "w"))
"""


class FakeSession:
    """Runs each command in bash with the stand-in `sonic-db-cli` first on PATH."""

    def __init__(self, tmp_path: Path, db: dict) -> None:
        self.db_path = tmp_path / "config_db.json"
        self.db_path.write_text(json.dumps(db))
        bindir = tmp_path / "bin"
        bindir.mkdir()
        cli = bindir / "sonic-db-cli"
        cli.write_text(_FAKE_CLI)
        cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_CONFIG_DB": str(self.db_path),
        }
        self.commands: list[str] = []

    @property
    def db(self) -> dict:
        db: dict = json.loads(self.db_path.read_text())
        return db

    def execute_single(
        self, command: str, timeout: int | None = None
    ) -> subprocess.CompletedProcess:
        self.commands.append(command)
        return subprocess.run(
            ["bash", "-c", command], env=self.env, capture_output=True, text=True, check=False
        )

    def close(self) -> None:
        pass


LOSSLESS = {"wred_profile": "WRED_LOSSLESS_Q3", "scheduler": "SCHEDULER_Q3"}


def base_db() -> dict:
    return {
        "QUEUE|Ethernet0|3": dict(LOSSLESS),
        "QUEUE|Ethernet0|4": {"wred_profile": "WRED_LOSSLESS_Q4"},
        "QUEUE|Ethernet4|3": dict(LOSSLESS),
        "QUEUE|Ethernet12|3": {"scheduler": "SCHEDULER_Q3"},
        "WRED_PROFILE|WRED_LOSSLESS_Q3": {"ecn": "ecn_all", "green_min_threshold": "131072"},
        "WRED_PROFILE|WRED_LOSSLESS_Q4": {"ecn": "ecn_all"},
    }


@pytest.fixture
def session(tmp_path: Path) -> FakeSession:
    return FakeSession(tmp_path, base_db())


PROFILE_KEY = f"WRED_PROFILE|{ecn.MARK_ALL_PROFILE}"


def test_marking_reads_prior_or_none(tmp_path: Path) -> None:
    s = FakeSession(tmp_path, {"QUEUE|Ethernet0|3": {"wred_profile": "WRED_LOSSLESS_Q3"}})
    assert ecn.ecn_marking(s, ["Ethernet0", "Ethernet8"], 3) == {
        "Ethernet0": {"wred_profile": "WRED_LOSSLESS_Q3"},
        "Ethernet8": None,
    }


def test_marking_none_when_entry_has_no_wred_profile(session: FakeSession) -> None:
    assert ecn.ecn_marking(session, ["Ethernet12"], 3) == {"Ethernet12": None}


def test_marking_refuses_a_bad_port_name(session: FakeSession) -> None:
    with pytest.raises(ValueError, match="not a port name"):
        ecn.ecn_marking(session, ["Ethernet0; rm -rf /"], 3)
    assert session.commands == []


def test_mark_all_profile_fields() -> None:
    assert ecn.MARK_ALL_PROFILE == "WRED_FABRICGYM_MARK_ALL"
    assert ecn.MARK_ALL_FIELDS == {
        "ecn": "ecn_all",
        **{f"{c}_{k}_threshold": "0" for c in ("green", "yellow", "red") for k in ("min", "max")},
        **{f"{c}_drop_probability": "100" for c in ("green", "yellow", "red")},
        **{f"wred_{c}_enable": "true" for c in ("green", "yellow", "red")},
    }


def test_set_repoints_only_targeted_queues(session: FakeSession) -> None:
    before = session.db
    ecn.set_ecn_mark_all(session, ["Ethernet0"], 3)
    after = session.db
    assert after["QUEUE|Ethernet0|3"]["wred_profile"] == ecn.MARK_ALL_PROFILE
    assert after["QUEUE|Ethernet0|3"]["scheduler"] == "SCHEDULER_Q3"
    assert after[PROFILE_KEY] == ecn.MARK_ALL_FIELDS
    for key in ("QUEUE|Ethernet4|3", "QUEUE|Ethernet0|4", "QUEUE|Ethernet12|3"):
        assert after[key] == before[key]


def test_set_creates_a_queue_entry_that_was_absent(session: FakeSession) -> None:
    ecn.set_ecn_mark_all(session, ["Ethernet8"], 3)
    assert session.db["QUEUE|Ethernet8|3"] == {"wred_profile": ecn.MARK_ALL_PROFILE}


def test_set_is_one_device_command(session: FakeSession) -> None:
    ecn.set_ecn_mark_all(session, ["Ethernet0", "Ethernet4"], 3)
    assert len(session.commands) == 1


def test_set_does_not_save_config(session: FakeSession) -> None:
    ecn.set_ecn_mark_all(session, ["Ethernet0"], 3)
    assert not any("config save" in c for c in session.commands)


def test_restore_round_trip_leaves_db_identical(session: FakeSession) -> None:
    before = session.db
    ports = ["Ethernet0", "Ethernet4"]
    prior = ecn.ecn_marking(session, ports, 3)
    ecn.set_ecn_mark_all(session, ports, 3)
    ecn.restore_ecn_marking(session, ports, 3, prior)
    assert session.db == before
    assert PROFILE_KEY not in session.db


def test_restore_none_prior_removes_field(session: FakeSession) -> None:
    before = session.db
    prior = ecn.ecn_marking(session, ["Ethernet12", "Ethernet8"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet12", "Ethernet8"], 3)
    ecn.restore_ecn_marking(session, ["Ethernet12", "Ethernet8"], 3, prior)
    after = session.db
    assert after["QUEUE|Ethernet12|3"] == before["QUEUE|Ethernet12|3"]
    assert "wred_profile" not in after.get("QUEUE|Ethernet8|3", {})
    assert PROFILE_KEY not in after


def test_profile_kept_while_other_ports_use_it(session: FakeSession) -> None:
    prior_a = ecn.ecn_marking(session, ["Ethernet0"], 3)
    prior_b = ecn.ecn_marking(session, ["Ethernet4"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet0"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet4"], 3)
    ecn.restore_ecn_marking(session, ["Ethernet0"], 3, prior_a)
    db = session.db
    assert PROFILE_KEY in db
    assert db["QUEUE|Ethernet0|3"]["wred_profile"] == "WRED_LOSSLESS_Q3"
    assert db["QUEUE|Ethernet4|3"]["wred_profile"] == ecn.MARK_ALL_PROFILE
    ecn.restore_ecn_marking(session, ["Ethernet4"], 3, prior_b)
    assert PROFILE_KEY not in session.db


def test_restore_is_idempotent(session: FakeSession) -> None:
    before = session.db
    prior = ecn.ecn_marking(session, ["Ethernet0", "Ethernet12"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet0", "Ethernet12"], 3)
    ecn.restore_ecn_marking(session, ["Ethernet0", "Ethernet12"], 3, prior)
    ecn.restore_ecn_marking(session, ["Ethernet0", "Ethernet12"], 3, prior)
    assert session.db == before


def test_restore_tolerates_profile_already_deleted_and_never_repointed(
    session: FakeSession,
) -> None:
    before = session.db
    prior = ecn.ecn_marking(session, ["Ethernet0", "Ethernet12"], 3)
    # Never set: the profile does not exist and no queue was repointed.
    ecn.restore_ecn_marking(session, ["Ethernet0", "Ethernet12"], 3, prior)
    assert session.db == before


def test_restore_leaves_a_foreign_profile_alone(session: FakeSession) -> None:
    prior = ecn.ecn_marking(session, ["Ethernet0"], 3)
    ecn.restore_ecn_marking(session, ["Ethernet0"], 3, prior)
    assert "WRED_PROFILE|WRED_LOSSLESS_Q3" in session.db


def test_restore_refuses_a_prior_for_another_port(session: FakeSession) -> None:
    with pytest.raises(ValueError, match="Ethernet0"):
        ecn.restore_ecn_marking(session, ["Ethernet0"], 3, {})


def test_restore_refuses_a_hostile_profile_name(session: FakeSession) -> None:
    with pytest.raises(ValueError, match="profile name"):
        ecn.restore_ecn_marking(session, ["Ethernet0"], 3, {"Ethernet0": {"wred_profile": "x; id"}})
    assert session.commands == []


def test_set_failure_raises(tmp_path: Path) -> None:
    s = FakeSession(tmp_path, {})
    s.env["PATH"] = "/usr/bin:/bin"  # no sonic-db-cli
    with pytest.raises(RuntimeError):
        ecn.set_ecn_mark_all(s, ["Ethernet0"], 3)


def test_driver_delegates(session: FakeSession) -> None:
    driver = SONiCDriver()
    prior = driver.ecn_marking(session, ["Ethernet0"], 3)  # type: ignore[arg-type]
    driver.set_ecn_mark_all(session, ["Ethernet0"], 3)  # type: ignore[arg-type]
    driver.restore_ecn_marking(session, ["Ethernet0"], 3, prior)  # type: ignore[arg-type]
    assert session.db["QUEUE|Ethernet0|3"]["wred_profile"] == "WRED_LOSSLESS_Q3"


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("ecn_marking", (["Ethernet0"], 3)),
        ("set_ecn_mark_all", (["Ethernet0"], 3)),
        ("restore_ecn_marking", (["Ethernet0"], 3, {})),
    ],
)
def test_defaults_raise_not_supported(method: str, args: tuple) -> None:
    with pytest.raises(NotSupportedByDriver) as err:
        getattr(SwitchReadsDefault(), method)(None, *args)
    assert err.value.method == method


def test_failed_read_raises_and_writes_nothing(session: FakeSession) -> None:
    before = session.db
    session.env["FAKE_FAIL"] = "EVAL"
    with pytest.raises(RuntimeError):
        ecn.ecn_marking(session, ["Ethernet0", "Ethernet4"], 3)
    assert session.db == before


def test_bracketed_profile_name_round_trips(tmp_path: Path) -> None:
    db = {"QUEUE|Ethernet0|3": {"wred_profile": "[WRED_PROFILE|AZURE_LOSSLESS]"}}
    s = FakeSession(tmp_path, db)
    prior = ecn.ecn_marking(s, ["Ethernet0"], 3)
    assert prior == {"Ethernet0": {"wred_profile": "[WRED_PROFILE|AZURE_LOSSLESS]"}}
    ecn.set_ecn_mark_all(s, ["Ethernet0"], 3)
    ecn.restore_ecn_marking(s, ["Ethernet0"], 3, prior)
    assert s.db == db


def test_read_refuses_an_unusable_profile_name(tmp_path: Path) -> None:
    s = FakeSession(tmp_path, {"QUEUE|Ethernet0|3": {"wred_profile": "a b;c"}})
    with pytest.raises(ValueError, match="unusable profile name"):
        ecn.ecn_marking(s, ["Ethernet0"], 3)


def test_restore_checks_the_profile_in_one_atomic_script(session: FakeSession) -> None:
    prior = ecn.ecn_marking(session, ["Ethernet0"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet0"], 3)
    session.commands.clear()
    ecn.restore_ecn_marking(session, ["Ethernet0"], 3, prior)
    (command,) = session.commands
    # One sonic-db-cli per queue write and one script: no per-key scan.
    assert command.count("sonic-db-cli") == 2
    assert command.count(" EVAL ") == 1
    assert command.endswith(f"' 0 {ecn.MARK_ALL_PROFILE}")
    assert "KEYS 'QUEUE|*'" not in command


def test_profile_kept_while_a_queue_names_it_bracketed(tmp_path: Path) -> None:
    db = {
        "QUEUE|Ethernet0|3": {"wred_profile": "WRED_LOSSLESS_Q3"},
        "QUEUE|Ethernet4|3": {"wred_profile": f"[WRED_PROFILE|{ecn.MARK_ALL_PROFILE}]"},
        PROFILE_KEY: dict(ecn.MARK_ALL_FIELDS),
    }
    s = FakeSession(tmp_path, db)
    ecn.restore_ecn_marking(
        s, ["Ethernet0"], 3, {"Ethernet0": {"wred_profile": "WRED_LOSSLESS_Q3"}}
    )
    assert PROFILE_KEY in s.db


def test_a_failed_reference_check_keeps_the_profile(session: FakeSession) -> None:
    prior = ecn.ecn_marking(session, ["Ethernet0"], 3)
    ecn.set_ecn_mark_all(session, ["Ethernet0"], 3)
    session.env["FAKE_FAIL"] = "EVAL"
    with pytest.raises(RuntimeError):
        ecn.restore_ecn_marking(session, ["Ethernet0"], 3, prior)
    assert PROFILE_KEY in session.db


@pytest.mark.parametrize(
    "key",
    [
        "QUEUE|Ethernet0|3-4",
        "QUEUE|Ethernet0|0,3",
        "QUEUE|Ethernet0,Ethernet4|3",
        "QUEUE|Ethernet4,Ethernet0|2-5",
    ],
)
def test_marking_refuses_a_queue_a_ranged_or_listed_key_covers(tmp_path: Path, key: str) -> None:
    # Setting would add a per-queue key beside it, and restoring would delete
    # that key, which can unbind the queue's scheduler and WRED profile.
    s = FakeSession(tmp_path, {key: dict(LOSSLESS)})
    with pytest.raises(ValueError) as caught:
        ecn.ecn_marking(s, ["Ethernet8", "Ethernet0"], 3)
    message = str(caught.value)
    assert "Ethernet0" in message and "queue 3" in message and key in message
    assert s.db == {key: dict(LOSSLESS)}


@pytest.mark.parametrize(
    "key", ["QUEUE|Ethernet0|0-2", "QUEUE|Ethernet0,Ethernet4|4", "QUEUE|Ethernet8,Ethernet12|3"]
)
def test_marking_reads_past_a_ranged_key_that_does_not_cover(tmp_path: Path, key: str) -> None:
    s = FakeSession(tmp_path, {key: dict(LOSSLESS), "QUEUE|Ethernet0|3": {"wred_profile": "W"}})
    assert ecn.ecn_marking(s, ["Ethernet0"], 3) == {"Ethernet0": {"wred_profile": "W"}}


def test_marking_is_one_atomic_script(session: FakeSession) -> None:
    ecn.ecn_marking(session, ["Ethernet0", "Ethernet4"], 3)
    (command,) = session.commands
    assert command.startswith("sonic-db-cli CONFIG_DB EVAL '")
    assert command.endswith("' 0 3 Ethernet0 Ethernet4")


def test_a_dash_in_a_port_name_is_not_a_range(tmp_path: Path) -> None:
    s = FakeSession(tmp_path, {"QUEUE|Eth-1|3": {"wred_profile": "W"}})
    assert ecn.ecn_marking(s, ["Eth-1"], 3) == {"Eth-1": {"wred_profile": "W"}}
