"""The design a job should leave, as data for the milled-result review (`milled.analyse`).

This is where the operations are read: `milled` itself knows no generator (ADR 0001). A job's cuts and, for each
pocket, the part its cutter can reach become a `milled.Design`.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from shapely.geometry import MultiLineString

from .milled import WOOD, Cut, Design, Reach
from .model.vprofile import VProfile
from .ops import Pocket, Profile, Trace, prepare_pockets
from .problems import InputError
from .vcarve import VCarve, VEngrave

if TYPE_CHECKING:
    from .job import Job


def cuts_of(job: Job) -> list[Cut]:
    """One cut for each operation that is measured, in job coordinates. Other ops are skipped."""
    out: list[Cut] = []
    for op in job.operations:
        op = op.as_drawn() if hasattr(op, "as_drawn") else op
        r = job.tool(op.tool).radius
        if isinstance(op, Pocket):
            out.append(Cut("pocket", op.shape, op.depth, r, op.label))
        elif isinstance(op, Profile) and op.side in ("outside", "inside"):
            out.append(Cut("outline" if op.side == "outside" else "hole", op.shape, op.depth, r, op.label))
        elif isinstance(op, Profile) and op.side == "on":  # a groove: the cutter's width along the line, to a depth
            out.append(Cut("pocket", op.shape.exterior.buffer(r), op.depth, r, op.label))
        elif isinstance(op, Trace):  # single-stroke lines: the cutter's width along them
            lines = MultiLineString([list(getattr(ln, "coords", ln)) for ln in op.lines])
            out.append(Cut("pocket", lines.buffer(r), op.depth, r, op.label))
        elif isinstance(op, VEngrave):
            profile = VProfile.from_tool(job.tool(op.tool))
            out.append(Cut("carve", op.region(), op.depth_limit(profile, job.stock.thickness), r, op.label))
        elif isinstance(op, VCarve):
            out.append(Cut("carve", op.region, op.max_depth, r, op.label))
    return out


def reach_of(job: Job) -> list[Reach]:
    """For each pocket, re-derived from the job and not from whether its generator used relief: the drawn
    pocket's part that its cutter can reach, edge relief included."""
    out: list[Reach] = []
    for op in prepare_pockets(job).operations:
        op = op.as_drawn() if hasattr(op, "as_drawn") else op
        if not isinstance(op, Pocket):
            continue
        radius = job.tool(op.tool).radius
        reachable = op.cutting_shape().buffer(-radius, quad_segs=16).buffer(radius, quad_segs=16)
        out.append(Reach(op.label, reachable.intersection(op.shape), op.depth))
    return out


def design_of(job: Job) -> Design:
    """The design of a resolved job (`job.resolved`): the stock, the material's colour, the cuts, the reach."""
    st = job.stock
    if job.materials is None:
        raise InputError("the job's materials are not loaded: call resolved(job), or pass `materials=`")
    material = job.materials.get(st.material)
    color = getattr(material, "color", "") or WOOD
    return Design(job.name, st.bounds, st.thickness, cuts_of(job), reach_of(job), color)
