"""Plain-data error and finding types shared across gcodile.

Lives in `gcodile.model` with zero non-stdlib dependencies so every layer—including the
independent verifier and future native bindings—shares one canonical error model.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Finding:
    level: str  # "ERROR" | "WARNING" | "INFO"
    text: str
    code: str = ""   # a stable canonical name from `gcodile.model.findings.FINDING_CODES`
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
