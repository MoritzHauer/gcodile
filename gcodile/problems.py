"""The error model: how a problem reaches the user.

There is one kind of line for every problem gcodile reports: a `Finding`, "[LEVEL] text".
ERROR = do not run this (or: nothing was made), WARNING = look at it, INFO = facts.

- **Checks and notes on what was made** are findings in a list: the checker (`check`), the milled result
  (`milled`), and what an operation tells about its own toolpath (`Toolpath.findings`, e.g. a V-carving that
  leaves thin strokes uncut). The build goes on; the files carry them (CLI lines, SETUP.md, result JSON).
- **Input that cannot be made** raises `InputError` (or a subclass): a depth the bit cannot reach, an unknown
  tool, a drawing the generator refuses, a workflow step that does not fit the project (`WorkflowError`), an
  inlay pair that cannot be made (`InlayProblem`), an unusable job.json (`package.JobFileError`). It is a
  `ValueError`, so code that caught those before still does. Each entry point (every `gcodile` subcommand, the
  app, the engine calls of the Inkscape extensions) turns it into one ERROR finding line and a non-zero exit
  (or its JSON answer), with no traceback.
- **Anything else is a bug** and keeps its traceback: entry points never catch plain `ValueError`,
  `KeyError` or `Exception` to make it look like an input problem.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Finding:
    level: str  # "ERROR" | "WARNING" | "INFO"
    text: str
    code: str = ""   # a stable name for findings a caller reacts to ("CUT_TOO_DEEP", "UNCHECKED_CODE")
    value: float | None = None

    def __str__(self) -> str:
        return f"[{self.level}] {self.text}"


class InputError(ValueError):
    """Input that cannot be made into toolpaths or files: the message says what and how to fix it."""

    code = "INPUT"

    def __init__(self, text: str = "", code: str | None = None):
        super().__init__(text)
        if code is not None:
            self.code = code

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""

    def finding(self) -> Finding:
        return Finding("ERROR", str(self), self.code)

    def __reduce__(self):
        # a worker process sends it back pickled: keep the class, the message and the attributes (code, ...)
        return _restore, (type(self), self.args, self.__dict__)


def _restore(cls: type, args: tuple, state: dict) -> InputError:
    e: InputError = Exception.__new__(cls)
    e.args = args
    e.__dict__.update(state)
    return e


class UnknownName(InputError, KeyError):
    """A machine, tool or other name that is not known (also a `KeyError`, as before)."""


class Unsupported(InputError, NotImplementedError):
    """Something gcodile cannot do yet for this input, e.g. a laser job in the mill pipeline."""


def finding_of(e: BaseException) -> Finding | None:
    """The ERROR finding of an expected input problem, or None for a bug (which keeps its traceback)."""
    return e.finding() if isinstance(e, InputError) else None
