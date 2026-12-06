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

The types live in `gcodile.model.errors` and are re-exported here for backwards compatibility.
"""
from __future__ import annotations

from .model.errors import Finding, InputError, UnknownName, Unsupported, _restore, finding_of

__all__ = ["Finding", "InputError", "UnknownName", "Unsupported", "_restore", "finding_of"]
