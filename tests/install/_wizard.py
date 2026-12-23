"""Typing answers to setup's wizard under a pseudo-terminal, one guide question at a time."""

from __future__ import annotations

from collections.abc import Mapping

from ._checks import GuideQuestion, prompt_line
from ._pty import PtySession

# Prompts in configuration.md, "The setup questions", by their first words. The SSH
# username is asked only when a host is named.
HOST = "SSH host that deploys connect to"
HOST_USER = "SSH username"
RESULTS = "Where to store experiment results"
REPETITIONS = "Repetitions per size"
QUIET = "Quiet mode"
BOOTSTRAP_ANSWER = "Bootstrap directory"


def find_question(questions: list[GuideQuestion], start: str) -> GuideQuestion:
    return next(q for q in questions if q.prompt.startswith(start))


def answer_questions(
    s: PtySession,
    questions: list[GuideQuestion],
    answers: Mapping[str, str],
    *,
    until: str | None = None,
) -> None:
    """Answer ``questions`` in order, each prompt shown with nothing asked in between.

    ``answers`` maps a prompt's first words to what is typed; any other gets Enter.
    Stops at the prompt starting ``until``, leaving it unanswered.
    """
    for q in questions:
        if q.prompt.startswith(HOST_USER) and not answers.get(HOST):
            continue
        before = s.expect_text(prompt_line(q))
        assert not [line for line in before.splitlines() if line.endswith(": ")], before
        if until is not None and q.prompt.startswith(until):
            return
        s.answer(next((a for start, a in answers.items() if q.prompt.startswith(start)), ""))
