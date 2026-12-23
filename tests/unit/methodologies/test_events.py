import json

import pytest

from fabricgym._methodologies.events import EventLog, PlanEvent
from fabricgym._methodologies.record import RecordError


def test_append_writes_one_json_line(tmp_path):
    log = EventLog(tmp_path / "x" / "experiment.jsonl")
    log.append("check", name="requires", ok=True)
    (line,) = (tmp_path / "x" / "experiment.jsonl").read_text().splitlines()
    event = json.loads(line)
    assert event["event"] == "check" and event["ok"] is True
    assert event["at"].endswith("Z") and len(event["at"]) == 20


def test_first_start_is_the_first(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    assert log.first_start_sha256() is None
    log.append("start", sha256="aaa")
    log.append("step", name="s")
    log.append("start", sha256="bbb")
    assert log.first_start_sha256() == "aaa"


def test_latest_plan_is_the_last(tmp_path):
    log = EventLog(tmp_path / "e.jsonl")
    assert log.latest_plan() is None
    log.append("plan", slots=["a"], complete=False, key="k1")
    log.append("plan", slots=["a", "b"], complete=False, key="k1")
    log.append("start", sha256="x")
    log.append("plan", slots=["a", "b", "c"], complete=True, key="k2")
    assert log.latest_plan() == PlanEvent(("a", "b", "c"), True, "k2")


def test_unreadable_line_names_file_and_line(tmp_path):
    path = tmp_path / "e.jsonl"
    path.write_text('{"event": "start", "sha256": "a"}\n{oops\n')
    with pytest.raises(RecordError, match=r"e\.jsonl:2"):
        EventLog(path).latest_plan()


@pytest.mark.parametrize(
    "line",
    [
        '{"event": "start"}',
        '{"event": "plan", "complete": true, "key": "k"}',
        '{"event": "plan", "slots": 3, "complete": true, "key": "k"}',
    ],
)
def test_malformed_event_names_file_and_line(tmp_path, line):
    path = tmp_path / "experiment.jsonl"
    path.write_text('{"event": "check"}\n' + line + "\n", encoding="utf-8")
    log = EventLog(path)
    with pytest.raises(RecordError, match=r"experiment\.jsonl:2: malformed"):
        log.first_start_sha256() if '"start"' in line else log.latest_plan()
