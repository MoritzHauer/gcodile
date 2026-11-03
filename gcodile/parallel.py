"""Jobs built side by side: the layers of a stack and the sheet loads of a plan do not depend on each other.

start() starts build_job for each (job, folder, view3d) in worker processes and returns at once; the caller works on
meanwhile and collects the builds in order with .results(). call() does the same for any module-level function
(a laser build). build_jobs() is start(...).results().
The results are the same as one after the other; the G-code files are byte for byte the same.
GCODILE_WORKERS sets the number of processes (1 = all in this process, as before; default: the CPU cores, at most 8).
Workers are started from a clean server process (forkserver), not forked from this one: the web app runs
threads, and forking a process with threads can hang. Such a worker runs the main script's top level again,
so a script without `if __name__ == "__main__":` is built in its own process, one job after the other.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .job import Job

_POOL: ProcessPoolExecutor | None = None
_SIZE = 0


def workers() -> int:
    v = os.environ.get("GCODILE_WORKERS", "").strip()
    if v:
        return max(1, int(v))
    return max(1, min(8, os.cpu_count() or 1))


def _main_is_safe() -> bool:
    """A worker may import the main module: fine for `gcodile`, `python -m ...`, pytest and guarded scripts."""
    main = sys.modules.get("__main__")
    path = getattr(main, "__file__", None)
    if path is None or getattr(main, "__spec__", None) is not None:
        return True
    try:
        return "__main__" in Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _pool(n: int) -> ProcessPoolExecutor:
    global _POOL, _SIZE
    if _POOL is None or n != _SIZE:
        if _POOL is not None:
            _POOL.shutdown(wait=False, cancel_futures=True)
        methods = mp.get_all_start_methods()
        ctx = mp.get_context("forkserver" if "forkserver" in methods else "spawn")
        if ctx.get_start_method() == "forkserver":
            ctx.set_forkserver_preload(["gcodile.job"])  # imported once in the server, not in every worker
        _POOL, _SIZE = ProcessPoolExecutor(n, mp_context=ctx), n
    return _POOL


def _run(task: tuple):
    fn, args, kwargs, catch = task
    try:
        return fn(*args, **kwargs)
    except catch as e:  # the caller reports it for this task and goes on with the others
        return e


class Pending:
    """Jobs started with start(): the builds come with results(), in order."""

    def __init__(self, tasks: list[tuple], futures: list | None):
        self.tasks, self.futures = tasks, futures

    def results(self) -> list:
        global _POOL
        if self.futures is None:
            return [_run(t) for t in self.tasks]
        try:
            return [f.result() for f in self.futures]
        except BrokenProcessPool:  # a worker died (out of memory, killed): start over here, one by one
            _POOL = None
            return [_run(t) for t in self.tasks]


def call(calls: list[tuple], catch: tuple[type[Exception], ...] = ()) -> Pending:
    """Start fn(*args, **kwargs) for every (fn, args, kwargs) in worker processes, and return at once. `fn` must be
    a module-level function (it is sent by name). An exception of a type in `catch` comes back in that call's
    place instead of being raised. Without workers the calls run in results()."""
    tasks = [(fn, tuple(args), dict(kwargs), catch) for fn, args, kwargs in calls]
    if not tasks or workers() <= 1 or not _main_is_safe():
        return Pending(tasks, None)
    pool = _pool(workers())
    return Pending(tasks, [pool.submit(_run, t) for t in tasks])


def start(tasks: list[tuple[Job, Path, bool]], catch: tuple[type[Exception], ...] = ()) -> Pending:
    """build_job(job, out, view3d=view3d) for every (job, out, view3d), started in workers (see call)."""
    from .job import build_job
    return call([(build_job, (job, Path(out)), {"view3d": view3d}) for job, out, view3d in tasks], catch)


def build_jobs(tasks: list[tuple[Job, Path, bool]], catch: tuple[type[Exception], ...] = ()) -> list:
    """build_job(job, out, view3d=...) for every task, side by side; the builds in order (see start)."""
    return start(tasks, catch).results()
