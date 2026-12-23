"""The setup questions' answers, checked one at a time (docs/site/contributing/design/installation.md#setup)."""

import pytest

from fabricgym._config.installation.wizard import CORE_QUESTIONS, answer_error

pytestmark = pytest.mark.unit


def test_answer_error_names_the_problem_or_is_none():
    reps = next(q for q in CORE_QUESTIONS if q.key == "workload_defaults.repetitions")

    assert answer_error(reps, "2") is None
    assert (
        answer_error(reps, "0")
        == "Setup answer workload_defaults.repetitions='0': give a whole number of at least 1."
    )


def test_a_host_answer_is_always_good():
    host = next(q for q in CORE_QUESTIONS if q.key == "hosts")

    assert answer_error(host, "anything at all") is None
