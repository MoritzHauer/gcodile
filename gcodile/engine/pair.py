"""Protocol v3's pair family: the V-inlay, its two boards made and checked as one (protocol-v3.md "Message families").

    pair.validate   the pair's quick checks (cutters, depths, room, the outline the tip can cut); no files
    pair.package    both boards into `ctx.out_dir`, as `gcodile inlay` makes them (`inlay_package`)
    pair.outline    the outline the V-bit can make of the drawing and what it loses; no files (`inlay_outline`)
    pair.clear      remove the pair's files from `ctx.out_dir`, by the rule `gcodile inlay` clears with

The params are the pair document itself (`pair.json`, version 1), read as v3 readers read: unknown keys are left out,
not refused (`read_inlay(strict=False)`; `gcodile inlay` stays strict). `pair.package` also takes the request keys
`allow_long_job` (bool) and `previews` (a list; the pair has no data previews yet, so the answer's `previews` stays
empty and its pictures are files in `artefacts`).

Output (protocol-v3.md "Output on refusal, cancel and crash"): the pair's files of an earlier run are removed first,
the new ones are made in `out_dir/.gcodile-stage-pair-*` and moved in only once every check passed. A refusal leaves
only `result.json` (today's inlay result, which `gcodile inlay` writes too); a cancel or a crash leaves nothing of
the pair. The answer is the v3 result (`results.result`) with the pair's own keys: `machine`, `checker`, `depths`,
`fit`, `notes` and `board_minutes`. Its schema: `gcodile/data/schemas/pair-result-v3.schema.json`.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from .. import inlay_package as pkg
from ..inlay import check_pair
from ..inlay_model import FORMAT, VERSION, InlayProblem, host_neutral, is_pair, read_inlay, region_label
from ..inlay_outline import make_outline
from ..problems import InputError
from . import BadRequest, Context, method
from .results import digest, finding, result

# the file roles of a made pair, by name; every .nc file is a router file
ROLES = {"SETUP.md": "setup", "pair.json": "input", "checks.json": "report", "plug_trim.svg": "trim",
         "result.json": "result"}
# outline notes that say the outline is not the drawing; the others are information
OUTLINE_WARNINGS = {"OUTLINE_LOSS", "OUTLINE_FILLED", "OUTLINE_GONE"}


def _document(params: Any) -> dict:
    """The params as a pair document, or a bad request: not an object, not a pair, or a request key of the wrong type."""
    if not isinstance(params, dict):
        raise BadRequest("The params of a pair method must be a JSON object: the pair document.")
    if not is_pair(params):
        text = f"This is not a {FORMAT} document of version {VERSION}."
        raise BadRequest(text, [finding("error", "INLAY_FILE", text)])
    if not isinstance(params.get("allow_long_job", False), bool):
        text = "'allow_long_job' must be true or false."
        raise BadRequest(text, [finding("error", "INLAY_FILE", text)])
    if not isinstance(params.get("previews", []), list):
        text = "'previews' must be a list of preview names."
        raise BadRequest(text, [finding("error", "INLAY_FILE", text)])
    return params


def _out(ctx: Context, name: str) -> Path:
    if ctx.out_dir is None:
        raise BadRequest(f"{name} writes files: it needs an output folder (out_dir, `--out`).")
    return Path(ctx.out_dir)


def _shape_ids(data: dict) -> dict[str, str]:
    """A drawn shape's label (as the pair's sentences name it) -> its `source_id`, where it has one."""
    ids: dict[str, str] = {}
    regions = data.get("regions")
    for n, r in enumerate(regions if isinstance(regions, list) else [], 1):
        if isinstance(r, dict) and r.get("source_id"):
            ids.setdefault(region_label(r, n), str(r["source_id"]))
    return ids


def _finding(problem: dict, ids: dict[str, str], severity: str = "error") -> dict:
    """An inlay problem or outline note (`{"code", "text", "label", "at"?}`) as a v3 finding. `at`, the point in mm
    on the base board it is about, is kept as an additional key."""
    label = problem.get("label") or None
    text = host_neutral(problem["code"], problem["text"])   # v3: no Inkscape menus; result.json keeps them
    out = finding(severity, problem["code"], text, shape_id=ids.get(label) if label else None, label=label)
    if "at" in problem:
        out["at"] = problem["at"]
    return out


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _role(name: str) -> str:
    if name.endswith(".nc"):
        return "router"
    if name.endswith(".png"):
        return "preview"
    return ROLES.get(name, "other")


def _artefacts(res: pkg.InlayResult) -> list[dict]:
    """Every file of the pair in the folder: the router files in the order to cut them, then the rest, then the
    result file. A pair that was not made has only its result file."""
    out: list[dict] = []
    if res.ok:
        for order, f in enumerate(res.files, 1):
            out.append({"role": "router", "name": f.name, "sha256": f.sha256, "cutter": f.cutter, "board": f.board,
                        "order": order, "minutes": round(f.minutes, 1)})
        routers = {f.name for f in res.files}
        out += [{"role": _role(n), "name": n, "sha256": sha} for n, sha in res.manifest.items() if n not in routers]
    path = res.out / "result.json"
    if path.is_file():
        out.append({"role": "result", "name": path.name, "sha256": _sha(path)})
    return out


def _answer(res: pkg.InlayResult, params: dict, ids: dict[str, str]) -> dict:
    legacy = res.as_dict()
    return result(res.ok, [_finding(p.as_dict(), ids) for p in res.problems], artefacts=_artefacts(res),
                  minutes=round(res.minutes(), 1) if res.files else None, zero_point=pkg.ZERO,
                  input_digest=digest(params), machine=res.machine, checker=res.checker, depths=legacy["depths"],
                  fit=legacy["fit"], notes=list(res.notes),
                  board_minutes={"pocket": round(res.minutes("pocket"), 1), "plug": round(res.minutes("plug"), 1)})


def _stepper(ctx: Context) -> pkg.Step:
    def step(what: str, cutter: str | None = None) -> None:
        ctx.cancel.check()
        ctx.progress(what, cutter)
        ctx.cancel.check()
    return step


@method("pair.validate")
def validate(params: dict, ctx: Context) -> dict:
    """The pair's quick checks, without planning a cutter path and without files. `ok` does not promise the pair:
    the paths' checks and the fit run only in `pair.package`."""
    data = _document(params)
    ids, step = _shape_ids(data), _stepper(ctx)
    step("Reading the pair", None)
    problems: list[dict] = []
    depths: dict = {}
    try:
        spec = read_inlay(data, strict=False)
        step("Checking the pair", None)
        depths = pkg.depths_of(check_pair(spec, cancel=ctx.cancel))
    except InputError as e:
        problems.append(InlayProblem.of(e).as_dict())
    return result(not problems, [_finding(p, ids) for p in problems], input_digest=digest(params), depths=depths)


@method("pair.package")
def package(params: dict, ctx: Context) -> dict:
    """Both boards into `ctx.out_dir`, made, checked and moved in as `gcodile inlay` does."""
    data = _document(params)
    out = _out(ctx, "pair.package")
    ids, step = _shape_ids(data), _stepper(ctx)
    try:
        step("Reading the pair", None)
        try:
            spec = read_inlay(data, strict=False)
        except InputError as e:
            res = pkg.refuse(out, e, machine=str(data.get("machine") or ""))
        else:
            res = pkg.make_inlay_package(spec, out, data.get("allow_long_job", False), step, cancel=ctx.cancel)
    except BaseException:
        if out.is_dir():
            pkg.clear(out)      # cancelled or crashed before the build began: no earlier pair may look current
        raise
    return _answer(res, params, ids)


@method("pair.outline")
def outline(params: dict, ctx: Context) -> dict:
    """The outline a pair of this drawing would really have, per drawn shape, and what it loses. No files; the
    boards' thicknesses may be missing. Warnings say why the pair refuses the drawing as it is."""
    data = _document(params)
    ids, step = _shape_ids(data), _stepper(ctx)
    step("Finding the outline the V-bit can cut", None)
    ans = make_outline(data, strict=False)
    findings = [_finding(p, ids, "warning") for p in ans["drawing"]]
    for note in ans["notes"]:
        if note["code"] == "OUTLINE_GONE" and not ans["shapes"]:
            severity = "error"      # nothing at all can be made: this is why
        else:
            severity = "warning" if note["code"] in OUTLINE_WARNINGS else "info"
        findings.append(_finding(note, ids, severity))
    findings += [_finding(p, ids) for p in ans["problems"]]
    return result(ans["ok"], findings, input_digest=digest(params), tip_mm=ans.get("tip_mm"),
                  needed_mm=ans.get("needed_mm"), shapes=ans["shapes"])


@method("pair.clear")
def clear(params: dict, ctx: Context) -> dict:
    """Remove the pair's files and stale staging folders from `ctx.out_dir`, as `gcodile inlay` does before it
    builds; nothing else. For a host whose engine was ended or crashed. The params are not needed."""
    if not isinstance(params, dict):
        raise BadRequest("The params of a pair method must be a JSON object.")
    out = _out(ctx, "pair.clear")
    before = set(os.listdir(out)) if out.is_dir() else set()
    if out.is_dir():
        pkg.clear(out)
    after = set(os.listdir(out)) if out.is_dir() else set()   # the stale staging folders it removed count too
    return result(True, [], input_digest=digest(params), removed=sorted(before - after))
