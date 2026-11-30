"""F-Engrave 1.78 (scorchworks.com), run only as an external program: its batch mode, headless on Xvfb.

F-Engrave is GPL-3.0-or-later. The source zip is downloaded at run time into bench/.cache/fengrave (checked against
the SHA-256 below) and run with `python f-engrave.py -b -g <settings> -f <drawing.dxf>`; none of its code is
copied or ported, and nothing of it is committed. Settings go in as F-Engrave's own `(fengrave_set ...)` lines.

Batch mode runs the V-carving only: F-Engrave's V clean-up (its way to clear floors) is a GUI action, so this
runner's floors are not cleared, unlike the lab run of 2026-11-19 (which used it).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from bench.engines import CACHE, Output, Unavailable

URL = "https://www.scorchworks.com/Fengrave/F-Engrave-1.78_src.zip"
SHA256 = "8ce1a216c26ac828c38482ebc89161ced9b612a7e59eea398e9637d08406e5e0"   # pinned at first download, 2026-11-29
HOME = CACHE / "fengrave"
ZIP = HOME / "F-Engrave-1.78_src.zip"
SRC = HOME / "src"
VENV = HOME / "venv"


def fetch() -> Path:
    HOME.mkdir(parents=True, exist_ok=True)
    if not ZIP.exists():
        try:
            with urllib.request.urlopen(URL, timeout=60) as r:
                data = r.read()
        except OSError as e:
            raise Unavailable(f"F-Engrave: cannot download {URL} ({e})") from e
        ZIP.write_bytes(data)
    digest = hashlib.sha256(ZIP.read_bytes()).hexdigest()
    if digest != SHA256:
        ZIP.unlink()
        raise Unavailable(f"F-Engrave: {ZIP.name} has SHA-256 {digest}, expected {SHA256}")
    script = next(SRC.glob("*/f-engrave.py"), None)
    if script is None:
        with zipfile.ZipFile(ZIP) as z:
            z.extractall(SRC)
        script = next(SRC.glob("*/f-engrave.py"), None)
    if script is None:
        raise Unavailable("F-Engrave: f-engrave.py not found in the zip")
    return script


def python() -> Path:
    """A venv with pyclipper (F-Engrave's one dependency besides tkinter), made once in the cache."""
    py = VENV / "bin" / "python"
    if not py.exists():
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True, capture_output=True)
        p = subprocess.run([str(py), "-m", "pip", "install", "-q", "pyclipper"], capture_output=True, text=True)
        if p.returncode != 0:
            shutil.rmtree(VENV, ignore_errors=True)
            raise Unavailable(f"F-Engrave: cannot install pyclipper ({p.stderr.strip()[-200:]})")
    if subprocess.run([str(py), "-c", "import tkinter, pyclipper"], capture_output=True).returncode != 0:
        raise Unavailable("F-Engrave: its Python lacks tkinter or pyclipper (install python3-tk)")
    return py


def display_wrapper() -> list[str]:
    """F-Engrave opens a Tk window even in batch mode: run it on a virtual X display."""
    if shutil.which("xvfb-run"):
        return ["xvfb-run", "-a"]
    raise Unavailable("F-Engrave: Xvfb is not installed (xvfb-run not found; e.g. apt install xvfb)")


def dxf(geom, path: Path) -> None:
    """An R12 DXF of LINE entities in mm: every ring and line of the drawing as drawn (invalid ones too)."""
    out = ["0", "SECTION", "2", "ENTITIES"]
    rings = []
    for g in getattr(geom, "geoms", [geom]):
        if g.geom_type == "Polygon":
            rings += [g.exterior, *g.interiors]
        elif g.geom_type in ("LineString", "LinearRing"):
            rings.append(g)
    for r in rings:
        pts = list(r.coords)
        for (x0, y0, *_), (x1, y1, *_) in zip(pts, pts[1:]):
            out += ["0", "LINE", "8", "0", "10", f"{x0:.6f}", "20", f"{y0:.6f}", "30", "0.0",
                    "11", f"{x1:.6f}", "21", f"{y1:.6f}", "31", "0.0"]
    out += ["0", "ENDSEC", "0", "EOF"]
    path.write_text("\n".join(out) + "\n", encoding="ascii")


def settings(cond, safe_z: float) -> str:
    from bench import cases
    values = {
        "units": "mm", "cut_type": "v-carve", "input_type": "image", "useIMGsize": 1, "YSCALE": 100,
        "XSCALE": 100, "origin": "Default", "outer": 0, "bit_shape": "VBIT", "v_bit_angle": cond.angle,
        "v_bit_dia": cond.diameter, "v_depth_lim": -cond.max_depth, "v_max_cut": -cases.STEPDOWN,
        "v_rough_stk": 0.1, "FEED": cases.FEED, "PLUNGE": cases.PLUNGE, "ZSAFE": safe_z, "ZCUT": -0.1,
        "v_step_len": 0.254, "accuracy": 0.0254, "arc_fit": "none", "no_comments": 1, "allowance": 0.0,
        "v_check_all": "all",
    }
    return "".join(f"(fengrave_set {k} {v} )\n" for k, v in values.items())


def run(shape, cond, out: Path, *, timeout: float = 1200, **_: object) -> Output:
    from bench import cases
    from gcodile.config import load_machine
    script = fetch()
    wrap = display_wrapper()
    py = python()
    mach = load_machine(cases.MACHINE)
    assert mach.mill is not None
    out.mkdir(parents=True, exist_ok=True)
    dxf(shape.drawing, out / "drawing.dxf")
    (out / "settings.ngc").write_text(settings(cond, mach.mill.safe_z), encoding="ascii")
    env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    t = time.perf_counter()
    try:
        p = subprocess.run([*wrap, str(py), str(script), "-b", "-g", str(out / "settings.ngc"), "-f",
                            str(out / "drawing.dxf")], capture_output=True, text=True, timeout=timeout,
                           cwd=out, env=env)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"F-Engrave: timeout after {timeout:g} s") from e
    seconds = time.perf_counter() - t
    lines = [ln for ln in p.stdout.splitlines() if ln and not ln.startswith("(F-Engrave Batch Mode)")]
    if p.returncode != 0 or not any(ln.startswith("G") for ln in lines):
        raise RuntimeError(f"F-Engrave: exit {p.returncode}, no G-code: {(p.stderr or p.stdout).strip()[-400:]}")
    nc = out / "fengrave.nc"
    nc.write_text("\n".join(lines) + "\n", encoding="ascii", errors="replace")
    return Output([(nc, "vbit")], seconds, [], {"note": "batch mode: no V clean-up"})
