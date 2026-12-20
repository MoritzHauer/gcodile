"""Jobs built side by side: the layers of a stack and the sheet loads of a plan do not depend on each other.

start() starts build_job for each (job, folder, view3d) in worker processes and returns at once; the caller works on
meanwhile and collects the builds in order with .results(). call() does the same for any module-level function
(a laser build). build_jobs() is start(...).results().
The results are the same as one after the other; the G-code files are byte for byte the same.
GCODILE_WORKERS sets the number of processes (1 = all in this process, as before; default: the CPU cores, at most 8).
Workers are started from a clean server process (forkserver), not forked from this one: the web app runs
threads, and forking a process with threads can hang. Such a worker runs the main script's top level again,
so a script without `if __name__ == "__main__":` is built in its own process, one job after the other.

Cancel (`gcodile.model.cancel`): start() and call() take `cancel` (default: the caller's current token). The
token is a thread-bound object and does not cross into the worker processes. Without workers each call runs
under it; with workers, no further work is submitted once it is set, and results() raises `Cancelled` and
cancels the futures that have not started. A build already running in a worker cannot be stopped from here:
it finishes in its process and its result is dropped.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sys
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import TYPE_CHECKING

from .model import cancel as cancels
from .model.cancel import CancelToken

if TYPE_CHECKING:
    from .job import Job

_POOL: ProcessPoolExecutor | None = None
_SIZE = 0
POLL = 0.1   # s: how often results() looks at the cancel token while it waits for the workers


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
    except cancels.Cancelled:
        raise
    except catch as e:  # the caller reports it for this task and goes on with the others
        return e


class Pending:
    """Jobs started with start(): the builds come with results(), in order."""

    def __init__(self, tasks: list[tuple], futures: list | None, cancel: CancelToken | None = None):
        self.tasks, self.futures = tasks, futures
        self.cancel = cancel if cancel is not None else cancels.current()

    def _here(self) -> list:
        with cancels.using(self.cancel):
            out = []
            for t in self.tasks:
                cancels.check()
                out.append(_run(t))
            return out

    def results(self) -> list:
        global _POOL
        if self.futures is None:
            return self._here()
        try:
            left = set(self.futures)
            while left:
                if self.cancel.cancelled:
                    for f in self.futures:
                        f.cancel()   # only those that have not started; a running build finishes in its worker
                    self.cancel.check()
                _, left = wait(left, timeout=POLL, return_when=FIRST_COMPLETED)
            return [f.result() for f in self.futures]
        except BrokenProcessPool:  # a worker died (out of memory, killed): start over here, one by one
            _POOL = None
            return self._here()


def call(calls: list[tuple], catch: tuple[type[Exception], ...] = (), cancel: CancelToken | None = None) -> Pending:
    """Start fn(*args, **kwargs) for every (fn, args, kwargs) in worker processes, and return at once. `fn` must be
    a module-level function (it is sent by name). An exception of a type in `catch` comes back in that call's
    place instead of being raised. Without workers the calls run in results().
    `cancel` (default: the current token, `gcodile.model.cancel.current()`) stops the work, see the module."""
    token = cancel if cancel is not None else cancels.current()
    tasks = [(fn, tuple(args), dict(kwargs), catch) for fn, args, kwargs in calls]
    if not tasks or workers() <= 1 or not _main_is_safe():
        return Pending(tasks, None, token)
    pool = _pool(workers())
    futures: list[Future] = []
    for t in tasks:
        if token.cancelled:   # stop submitting, and take back what has not started
            for f in futures:
                f.cancel()
            token.check()
        futures.append(pool.submit(_run, t))
    return Pending(tasks, futures, token)


def start(tasks: list[tuple[Job, Path, bool]], catch: tuple[type[Exception], ...] = (),
          cancel: CancelToken | None = None) -> Pending:
    """build_job(job, out, view3d=view3d) for every (job, out, view3d), started in workers (see call)."""
    from .job import build_job
    return call([(build_job, (job, Path(out)), {"view3d": view3d}) for job, out, view3d in tasks], catch, cancel)


def build_jobs(tasks: list[tuple[Job, Path, bool]], catch: tuple[type[Exception], ...] = (),
               cancel: CancelToken | None = None) -> list:
    """build_job(job, out, view3d=...) for every task, side by side; the builds in order (see start)."""
    return start(tasks, catch, cancel).results()
