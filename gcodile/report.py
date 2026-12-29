"""Human-facing outputs: SVG of the parts and the setup sheet (SETUP.md)."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from shapely.geometry.base import BaseGeometry

from .check import checker_names
from .config import Stock

if TYPE_CHECKING:
    from .job import Job, Output
    from .milled import Milled


def write_svg(parts: list[BaseGeometry], stock: Stock, path: Path) -> None:
    """Parts on the stock (the SVG's origin at its front-left corner), mm units, Y flipped for SVG.
    Importable in Estlcam, Inkscape, LightBurn."""
    ox, oy = stock.origin

    def ring_d(coords) -> str:
        pts = [f"{x + ox:.3f},{stock.size_y - y - oy:.3f}" for x, y in coords]
        return "M " + " L ".join(pts) + " Z"

    paths = []
    for g in parts:
        for poly in getattr(g, "geoms", [g]):
            d = " ".join(ring_d(r.coords) for r in [poly.exterior, *poly.interiors])
            paths.append(f'  <path d="{d}" style="fill:none;stroke:#000;stroke-width:0.3"/>')
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{stock.size_x}mm" height="{stock.size_y}mm" '
        f'viewBox="0 0 {stock.size_x} {stock.size_y}">\n'
        + "\n".join(paths) + "\n</svg>\n", encoding="utf-8")


def setup_sheet(job: Job, outputs: list[Output], milled: Milled | None = None) -> str:
    st, m = job.stock, job.machine
    errors = sum(f.level == "ERROR" for o in outputs for f in o.findings)
    accel = "with acceleration" if m.as_mill().acceleration else "ignores acceleration, expect longer"
    from . import medial
    from .vcarve import VCarve, VEngrave
    # ADR 0016: which engines drew the V-carving
    engines = medial.backends() if any(isinstance(op, (VCarve, VEngrave)) for op in job.operations) else None
    lines = [
        f"# Setup sheet: {job.name}",
        "",
        "_Generated - do not edit by hand. Change `job.py` and rebuild._",
        "",
        f"**Status:** {'DO NOT RUN - see errors below' if errors else 'all checks passed'}",
        "",
        f"**Machine:** {m.title} (`{m.id}`)",
        *(["", f"**Engines:** geometry {engines['geometry']}, Voronoi {engines['voronoi']}"] if engines else []),
        # the checker that judged the files (ADR 0015): the native one, or the Python rules for input it does not take
        *(["", f"**Checked by:** `{checker}`"] if (checker := checker_names(o.checker for o in outputs)) else []),
        "",
        "## Stock",
        f"- {st.material}, **{st.size_x:g} x {st.size_y:g} mm**, thickness **{st.thickness:g} mm** (measure it!)",
        "- Clamp outside the toolpath (see the preview)",
        "",
        "## Zero point",
        *(["- **X0 Y0 = front-left corner** of the stock"] if st.origin == (0.0, 0.0) else
          [f"- **X0 Y0 = front-left corner of the cut's outer edge** (where the cutter reaches furthest left and "
           f"front), not of the stock: {st.origin[0]:g} mm right of and {st.origin[1]:g} mm behind the stock's "
           f"front-left corner when the part sits in the middle of the stock",
           "- No move goes below X0 or Y0: the cutter's edge just touches X0 and Y0 at its furthest left and front"]),
        "- **Z0 = top surface** of the stock (touch off with a sheet of paper)",
        "",
    ]
    if job.air_frame:
        lines += [
            "## Air frame",
            "- Every file first traces the outer bound of its cuts **3 mm above the stock** (nothing is cut), then waits "
            "**3 s** before the job starts.",
            "- Watch that the frame stays on the stock and clear of the clamps. If it does not: **press stop** "
            "during the frame or the 3 s wait.",
            "",
        ]
    if any(getattr(getattr(op, "op", op), "direction", "") == "climb" for op in job.operations):   # a Placed has .op
        lines += [
            "## Climb cut",
            "- Outlines run clockwise and pocket walls counter-clockwise, for a spindle that turns clockwise. The cutter "
            "can **grab and pull the part**: clamp it so that nothing can move.",
            "- Not yet tried on this machine: make a **test cut** in scrap first.",
            "",
        ]
    if job.arcs:
        lines += [
            "## Arcs",
            "- Runs of short cuts that lie on an arc are written as **G2/G3** (within 0.002 mm of the lines). "
            "Not yet tried on this machine: watch the first arcs and stop if the controller reports an error.",
            "",
        ]
    for n, o in enumerate(outputs, 1):
        lines += [
            f"## File {n}: `{o.nc.name}`",
            f"- Tool: **{o.tool.id}** (D {o.tool.diameter:g} mm, {o.tool.flutes} flutes, {o.tool.type})",
            f"- Spindle: **{o.rpm} rpm** "
            + ("(set by the G-code)" if m.as_mill().spindle_control == "gcode" else "(**set by hand**)"),
            f"- Estimated run time: **{o.minutes:.1f} min** (ESTIMATE, {accel})",
            f"- Preview: `{o.preview.name}`",
            "",
            "Checks:",
            "",
            *[f"- {f}" for f in o.findings],
            "",
        ]
        if n > 1:
            lines += ["> Tool change: insert the new tool, **set Z zero again**, keep X/Y.", ""]
    if milled:
        lines += [
            "## Milled result",
            f"Simulated stock after all files: `{milled.figure.name}` (left: top view, design cut lines in blue, "
            "red where no cutter reaches; right: 3D view).",
            "",
            *[f"- {f}" for f in milled.findings],
            *[f"- {f.label}: {f.missed:.0f} mm² not reached" for f in milled.features if f.missed >= 1],
            "",
        ]
    if job.notes:
        lines += ["## Notes", *[f"- {t}" for t in job.notes], ""]
    lines += [
        "## At the machine",
        f"Procedure and troubleshooting: `{m.docs}`." if m.docs else "No machine notes yet.",
        "",
        "**First run of a new file:** set Z zero 10 mm above the stock and run it as an air cut, "
        "then zero Z again.",
        "",
    ]
    return "\n".join(lines)
