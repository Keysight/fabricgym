"""Prompting shared by the commands that ask the setup questions."""

from collections.abc import Iterable

from rich.console import Console
from rich.prompt import Prompt

from fabricgym._config.installation.components import Question
from fabricgym._config.installation.wizard import answer_error

# Prompts never wrap, so a long default path stays whole on one line.
prompts = Console(soft_wrap=True)


def ask_questions(questions: Iterable[Question]) -> dict[str, str]:
    """Ask each question that applies, in order; the answers by key."""
    answers: dict[str, str] = {}
    for q in questions:
        if not q.applies(answers):
            continue
        while True:
            text = Prompt.ask(
                q.prompt,
                default=q.default,
                choices=list(q.choices) or None,
                show_default=bool(q.default),
                console=prompts,
            )
            error = answer_error(q, text)
            if error is None:
                break
            prompts.print(error, markup=False, highlight=False, style="red")
        answers[q.key] = text
    return answers
