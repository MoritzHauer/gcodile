"""What a project build returns: the job or stack built, the plan, the viewer. Its own module, so that `project`
(which builds) and `viewer` (which reads it) both import it and not each other."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .job import Built, Job
from .plan import Plan
from .problems import Finding
from .stack import Stack, StackBuild


@dataclass
class ProjectBuild:
    name: str
    out: Path
    project: Job | Stack
    plan: Plan
    own: Built | None = None            # a plain Job on its own stock
    stack: StackBuild | None = None
    viewer: Path | None = None

    @property
    def findings(self) -> list[Finding]:
        """Everything that was found: stack, own files, plan and sheet files."""
        own = [f for o in (self.own.outputs if self.own else []) for f in o.findings]
        own += self.own.milled.findings if self.own and self.own.milled else []
        sheets = [] if self.plan.own is not None else self.plan.file_findings   # the own files are counted once
        return (self.stack.findings if self.stack else []) + own + self.plan.findings + sheets
