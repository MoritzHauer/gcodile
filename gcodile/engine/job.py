"""The job family of protocol v3: `job.validate`, `job.plan`, `job.package`, `job.clear` (protocol-v3.md).

They read the job document of versions 1, 2 and 3 (`jobdoc.read`) and share the build with the legacy
`gcodile package` (`package.to_job`, `package.make`), so a v2 job makes the same files through either. The answer is
the v3 result (`results.result`) with the v2 fields (`errors`, `warnings`, `files`, `router`, `checker`) derived
from it while hosts read v2. The findings' texts name no host UI (`package.Problem.v3_text`); `errors` and
`warnings` keep today's sentences, Inkscape's menus and page included, for the unchanged extension.

`job.package` follows "Output on refusal, cancel and crash": it clears the job's files, builds into a hidden staging
folder inside `out_dir` (`.gcodile-stage-<name>-*`), and only on success moves the files in, removes the job's files
the run no longer makes, and writes the setup sheet and its result (`<name>.result.json`) last. A refusal leaves its
result and the failure previews; a cancel or a crash leaves nothing of that job. Stale staging folders are removed by
the next run.

Cancel: the handlers call `ctx.cancel.check()` between their own steps and at every progress step of the build
(`_teller`), and `_build` passes `ctx.cancel` into `package.make`, so the generators' long loops stop between their
steps too (`gcodile.model.cancel`).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import package
from ..model.errors import InputError
from ..package import Problem, Result
from . import BadRequest, Context, method
from .jobdoc import JOB_VERSIONS, JobDoc, read
from .results import digest, finding, result

__all__ = ["JOB_VERSIONS", "RESULT", "STAGE", "clear_job"]

STAGE = ".gcodile-stage-"          # the staging folders inside out_dir: STAGE + name + "-" + 8 random characters
RESULT = "{name}.result.json"      # the v3 result `job.package` writes next to the files
STALE = 3600.0                     # seconds: another job's staging folder this old is left over from a crash


# ---------------------------------------------------------------- reading and the answer

def _prepare(params: Any) -> tuple[JobDoc, Any, list[Problem]]:
    """The read document, its Job (None when refused) and the refusals, each with the request's operation index."""
    doc = read(params)
    problems = list(doc.problems)
    job = None
    if doc.data["operations"] or not problems:
        try:
            job, found = package.to_job(doc.data)
        except InputError as e:   # an unknown machine, a broken profile
            job, found = None, [Problem(e.finding().text, code=e.code if e.code != InputError.code else "job.input")]
        problems += [_reindex(p, doc) for p in found]
    if job is not None and (want := doc.params.get("dialect")) and doc.version == 3:
        have = job.machine.as_mill().dialect
        if want != have:
            problems.append(Problem(f"The machine '{job.machine.id}' writes the '{have}' dialect, not '{want}'.",
                                    code="job.dialect"))
    return doc, (job if not problems else None), sorted(problems, key=_order)


def _order(p: Problem) -> tuple[int, int]:
    return (0, -1) if p.op is None else (1, p.op)


def _reindex(p: Problem, doc: JobDoc) -> Problem:
    """A to_job problem (index into the read operations) with the request's operation index."""
    if p.op is None:
        return p
    return replace(p, op=doc.index[p.op])


def _where(p: Problem, doc: JobDoc) -> dict:
    """shape_id, op and label of a problem: from its operation, or from the operation its label names."""
    op = p.op
    if op is None and p.label:
        op = next((i for i, o in enumerate(doc.ops)
                   if isinstance(o, dict) and p.label in (o.get("label"), o.get("id"))), None)
    where: dict[str, Any] = {}
    if op is not None:
        where["op"] = op
        sid = doc.ops[op].get("id") if isinstance(doc.ops[op], dict) else None
        if isinstance(sid, str) and sid:
            where["shape_id"] = sid
    if p.label:
        where["label"] = p.label
    return where


def _findings(doc: JobDoc, res: Result) -> list[dict]:
    out = [finding("error", p.code or "job.input", p.v3_text, **_where(p, doc)) for p in res.errors]
    out += [finding("warning", p.code or "build.toolpath", p.v3_text, **_where(p, doc)) for p in res.warnings]
    built = res.built
    if built is not None:   # what the v2 fields leave out: the checker's and the milled result's notes
        for o in built.outputs:
            out += [finding("info", f.code or "build.toolpath", f.text) for f in o.findings if f.level == "INFO"]
        for f in built.milled.findings if built.milled else []:
            if f.level == "INFO":
                out.append(finding("info", f.code or "build.milled", f.text))
    return out


def _artefacts(res: Result, name: str, folder: Path | None, written: bool) -> list[dict]:
    """Every file of the run with its role; `folder` is where they are now (None: none were written)."""
    arts: list[dict] = []
    built = res.built
    there = (lambda f: folder is not None and (folder / f).is_file())
    if built is not None and res.ok:
        for n, o in enumerate(built.outputs, 1):
            arts.append({"role": "router", "name": o.nc.name, "cutter": o.tool.id, "order": n,
                         "minutes": round(o.minutes, 1)})
    if built is not None:
        for n, o in enumerate(built.outputs, 1):
            if o.preview and there(o.preview.name):
                arts.append({"role": "preview", "name": o.preview.name, "cutter": o.tool.id, "order": n})
    for f in (f"{name}_milled.png", f"{name}_milled.jpg"):
        if there(f):
            arts.append({"role": "milled", "name": f})
    if res.ok and there(f"{name}.svg"):
        arts.append({"role": "parts", "name": f"{name}.svg"})
    if res.ok and there("SETUP.md"):
        arts.append({"role": "setup", "name": "SETUP.md"})
    if written:
        arts.append({"role": "result", "name": RESULT.format(name=name)})
    return arts


def _answer(doc: JobDoc, res: Result, artefacts: list[dict]) -> dict:
    extra: dict[str, Any] = {"errors": [p.as_dict() for p in res.errors],
                             "warnings": [p.as_dict() for p in res.warnings],
                             "files": res.files, "router": res.router or [], "checker": res.checker}
    if res.backends is not None:
        extra["backends"] = res.backends
    return result(res.ok, _findings(doc, res), artefacts=artefacts,
                  minutes=None if res.minutes is None else round(res.minutes, 1), zero_point=res.zero_point,
                  input_digest=digest(doc.params), **extra)


def _teller(ctx: Context):
    """The build's progress callback: tells the host, then stops the build there if the host cancelled."""
    def tell(step: str, cutter: str | None = None) -> None:
        ctx.progress(step, cutter=cutter)
        ctx.cancel.check()
    return tell


def _build(doc: JobDoc, job: Any, folder: Path, ctx: Context) -> Result:
    return package.make(doc.data, folder, progress=_teller(ctx), job=job, cancel=ctx.cancel)


# ---------------------------------------------------------------- the methods

@method("job.validate")
def validate(params: dict, ctx: Context) -> dict:
    """Check a job without building it: the findings of reading it and of `to_job`, no files, no minutes."""
    ctx.progress("Reading the drawing")
    doc, job, problems = _prepare(params)
    ctx.cancel.check()
    return _answer(doc, Result(job is not None, errors=problems), [])


@method("job.plan")
def plan(params: dict, ctx: Context) -> dict:
    """The job's files in order, with cutters and minutes, and the findings of building it; writes no file into
    `out_dir`. (It builds in a private temporary folder and discards it: minutes come from the real G-code.)"""
    tell = _teller(ctx)
    tell("Reading the drawing")
    doc, job, problems = _prepare(params)
    if job is None:
        return _answer(doc, Result(False, errors=problems), [])
    with tempfile.TemporaryDirectory(prefix="gcodile-plan-") as tmp:
        res = _build(doc, job, Path(tmp), ctx)
        arts = _artefacts(res, doc.name, Path(tmp), written=False)
    res.files, res.router = {}, [{**r, "nc": "", "preview": ""} for r in res.router or []]
    return _answer(doc, res, arts)


@method("job.package")
def package_(params: dict, ctx: Context) -> dict:
    """Build the job and write its files into `ctx.out_dir`, through a staging folder (see the module)."""
    if ctx.out_dir is None:
        raise BadRequest("job.package writes files: it needs an out_dir (--out)")
    out = Path(ctx.out_dir)
    tell = _teller(ctx)
    tell("Reading the drawing")
    doc, job, problems = _prepare(params)
    name = doc.name
    out.mkdir(parents=True, exist_ok=True)
    _remove_stale_stages(out, name)
    clear_job(out, name)   # nothing of an earlier run may look current next to this one's answer
    ctx.cancel.check()     # a cancel during the reading wins over a refusal: no result file for a cancelled request
    if job is None:
        answer = _answer(doc, Result(False, errors=problems), _artefacts(Result(False), name, None, written=True))
        _write_result(out, name, answer)
        return answer
    stage = Path(tempfile.mkdtemp(prefix=f"{STAGE}{name}-", dir=out))
    try:
        res = _build(doc, job, stage, ctx)
        ctx.cancel.check()
        _publish(stage, out, name, res)
    except BaseException:   # a cancel or a crash: nothing of this job may stay to be run by mistake
        shutil.rmtree(stage, ignore_errors=True)
        clear_job(out, name)
        raise
    shutil.rmtree(stage, ignore_errors=True)
    answer = _answer(doc, res, _artefacts(res, name, out, written=True))
    _write_result(out, name, answer)
    return answer


@method("job.clear")
def clear(params: dict, ctx: Context) -> dict:
    """Remove the job's files from `ctx.out_dir` (what `package.clear` matches, its result, its staging folders).
    `params` is the job document, or just `{"name": ...}`."""
    if ctx.out_dir is None:
        raise BadRequest("job.clear needs an out_dir (--out)")
    if not isinstance(params, dict) or not isinstance(params.get("name", "router"), str):
        raise BadRequest("job.clear takes the job document or {\"name\": ...}")
    name = package._name(params.get("name", "router"))
    out = Path(ctx.out_dir)
    before = set(os.listdir(out)) if out.is_dir() else set()
    clear_job(out, name)
    after = set(os.listdir(out)) if out.is_dir() else set()
    return result(True, [], input_digest=digest(params), removed=sorted(before - after))


# ---------------------------------------------------------------- the files

def _own_stage(name: str) -> re.Pattern[str]:
    """The staging folders of job `name` exactly: job `t` never matches job `t-2`'s folder."""
    return re.compile(re.escape(STAGE + name) + "-[a-z0-9_]{8}")


def clear_job(out: Path, name: str) -> None:
    """Remove exactly the files of job `name` in `out`: what `package.clear` matches, its result, its staging
    folders. Nothing else."""
    if not out.is_dir():
        return
    package.clear(out, name)
    (out / RESULT.format(name=name)).unlink(missing_ok=True)
    own = _own_stage(name)
    for d in out.glob(STAGE + "*"):
        if own.fullmatch(d.name) and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)


def _remove_stale_stages(out: Path, name: str) -> None:
    """Staging folders left by a crash: this job's always, another job's once it is older than `STALE`."""
    if not out.is_dir():
        return
    now = time.time()
    own = _own_stage(name)
    for d in out.glob(STAGE + "*"):
        try:
            old = now - d.stat().st_mtime > STALE
        except OSError:
            continue
        if d.is_dir() and (old or own.fullmatch(d.name)):
            shutil.rmtree(d, ignore_errors=True)


def _publish(stage: Path, out: Path, name: str, res: Result) -> None:
    """Move the staged files into `out`: everything but the setup sheet first, then remove the job's files this run
    did not make, then the setup sheet. The answer's paths are rewritten from the staging folder to `out`."""
    made = sorted(p.name for p in stage.iterdir() if p.is_file())
    for f in made:
        if f != "SETUP.md":
            os.replace(stage / f, out / f)
    package.clear(out, name, keep=tuple(made))
    if "SETUP.md" in made:
        os.replace(stage / "SETUP.md", out / "SETUP.md")
    moved = lambda p: str(out / Path(p).name) if p else p
    res.files = {k: moved(v) for k, v in res.files.items()}
    if res.router is not None:
        res.router = [{**r, "nc": moved(r["nc"]), "preview": moved(r["preview"])} for r in res.router]


def _write_result(out: Path, name: str, answer: dict) -> None:
    path = out / RESULT.format(name=name)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(answer, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
