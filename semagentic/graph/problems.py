"""One thing wrong with a workflow, as a sentence and as a code with its values.

The checks in :mod:`semagentic.graph.spec` report each problem as a sentence
written for the command line and the files: it names keys such as
``can_interact`` and paths such as ``prompts/<task>.md``. The browser editor
says the same problem in its own terms, with the names its user sees. It cannot
do that reliably by reading the sentence, so each problem also carries a
``code`` naming the kind of problem and ``params`` holding the values in the
sentence.

A :class:`Problem` is a ``str`` whose value is the sentence, so everything that
joins, prints, compares or logs problems as text keeps working unchanged.
"""

from __future__ import annotations

from typing import Dict, Iterable, List


class Problem(str):
    """A problem's sentence, with the ``code`` of its kind and the ``params`` in it."""

    code: str
    params: Dict[str, str]

    def __new__(cls, code: str, text: str, **params: str) -> "Problem":
        problem = super().__new__(cls, text)
        problem.code = code
        problem.params = {key: str(value) for key, value in params.items()}
        return problem

    def to_dict(self) -> dict:
        """The problem as a client is sent it: its code, its values, and the sentence."""
        return {"code": self.code, "params": dict(self.params), "text": str(self)}


def problem_details(problems: Iterable[str]) -> List[dict]:
    """Each of ``problems`` as :meth:`Problem.to_dict` gives it. A plain sentence has no code."""
    return [
        problem.to_dict() if isinstance(problem, Problem) else {"code": "", "params": {}, "text": str(problem)}
        for problem in problems
    ]
