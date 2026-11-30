"""gcarve v0.1.35 (commit f4937d4) through a small headless harness of our own (`gcarve_harness/main.rs`).

gcarve's licence lets anyone download its source and build it for their own use, and forbids redistribution. So
the source is cloned at run time into bench/.cache/gcarve-src, the harness is built there with cargo, and nothing of
gcarve (code, binaries, outputs) is committed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from bench.engines import CACHE, Output, Unavailable

REPO = "https://github.com/fillinthe/gcarve.git"
COMMIT = "f4937d41f3f807e088b7a6bc49c585d2ba061f48"     # v0.1.35
SRC = CACHE / "gcarve-src"
BUILD = CACHE / "gcarve-bench"
HARNESS = Path(__file__).resolve().parent / "gcarve_harness" / "main.rs"
BINARY = BUILD / "target" / "release" / "gcarve-bench"
CARGO_TOML = """[package]
name = "gcarve-bench"
version = "0.1.0"
edition = "2021"
publish = false

[[bin]]
name = "gcarve-bench"
path = "src/main.rs"

[dependencies]
gcarve-core = {{ path = "{core}" }}
serde_json = "1"

[profile.release]
opt-level = 3

[workspace]
"""


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def fetch() -> None:
    """Clone gcarve at the pinned commit (once) and check that the checkout is that commit."""
    if shutil.which("git") is None:
        raise Unavailable("gcarve: git is not installed")
    if not (SRC / ".git").exists():
        SRC.parent.mkdir(parents=True, exist_ok=True)
        try:
            _git("clone", "--filter=blob:none", "--no-checkout", REPO, str(SRC))
            _git("checkout", "--detach", COMMIT, cwd=SRC)
        except subprocess.CalledProcessError as e:
            shutil.rmtree(SRC, ignore_errors=True)
            raise Unavailable(f"gcarve: cannot fetch {REPO} at {COMMIT[:7]} ({e.stderr.strip()[-200:]})") from e
    head = _git("rev-parse", "HEAD", cwd=SRC)
    if head != COMMIT:
        raise Unavailable(f"gcarve: bench/.cache/gcarve-src is at {head[:7]}, not the pinned {COMMIT[:7]}; delete it")


def build() -> Path:
    """Build the harness in the cache (cargo needs the network the first time, for the crates)."""
    fetch()
    if shutil.which("cargo") is None:
        raise Unavailable("gcarve: cargo is not installed (https://rustup.rs)")
    (BUILD / "src").mkdir(parents=True, exist_ok=True)
    toml = CARGO_TOML.format(core=(SRC / "rust" / "gcarve-core").as_posix())
    if not (BUILD / "Cargo.toml").exists() or (BUILD / "Cargo.toml").read_text() != toml:
        (BUILD / "Cargo.toml").write_text(toml)
    main = BUILD / "src" / "main.rs"
    if not main.exists() or main.read_bytes() != HARNESS.read_bytes():
        shutil.copy(HARNESS, main)
    p = subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=BUILD, capture_output=True, text=True)
    if p.returncode != 0 or not BINARY.exists():
        raise Unavailable(f"gcarve: harness build failed: {p.stderr.strip()[-600:]}")
    return BINARY


def contours(geom) -> list[dict]:
    """Every ring or line of a drawing as gcarve contours, in mm (the harness converts)."""
    from shapely.geometry import LinearRing, LineString, MultiLineString, MultiPolygon, Polygon
    out: list[dict] = []

    def ring(r, closed: bool) -> None:
        pts = [list(p[:2]) for p in r.coords]
        if closed and len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        out.append({"points": pts, "closed": closed})

    parts = list(getattr(geom, "geoms", [geom]))
    for g in parts:
        if isinstance(g, Polygon):
            ring(g.exterior, True)
            for h in g.interiors:
                ring(h, True)
        elif isinstance(g, LinearRing):
            ring(g, True)
        elif isinstance(g, (LineString, MultiLineString)):
            for ln in getattr(g, "geoms", [g]):
                ring(ln, False)
        elif isinstance(g, MultiPolygon):
            out.extend(contours(g))
    return out


def run(shape, cond, out: Path, *, mode: str = "vcarve", timeout: float = 1200, **extra) -> Output:
    from bench import cases
    from gcodile.config import load_machine
    binary = build()
    mach = load_machine(cases.MACHINE)
    assert mach.mill is not None
    out.mkdir(parents=True, exist_ok=True)
    spec = {"mode": mode, "contours": contours(shape.drawing), "board": list(shape.stock),
            "vbit": {"diameter": cond.diameter, "angle": cond.angle}, "clear_diameter": 4.0,
            "depth": cond.max_depth, "stepdown": cases.STEPDOWN, "feed": cases.FEED, "plunge": cases.PLUNGE,
            "rpm": cases.RPM, "safe_z": mach.mill.safe_z, "retract_z": min(2.0, mach.mill.safe_z), **extra}
    (out / "spec.json").write_text(json.dumps(spec))
    t = time.perf_counter()
    try:
        p = subprocess.run([str(binary), str(out / "spec.json"), str(out)], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"gcarve: timeout after {timeout:g} s") from e
    seconds = time.perf_counter() - t
    if p.returncode != 0:
        raise RuntimeError(f"gcarve: exit {p.returncode}: {p.stderr.strip()[-400:]}")
    res = json.loads((out / "result.json").read_text())
    files = [(Path(f["path"]), f["tool"]) for f in res["files"]]
    return Output(files, seconds, res["warnings"], {"engine_seconds": res["seconds"], "mirror_x": res["mirror_x"],
                                                     "halves": [f["half"] for f in res["files"]]})
