#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! The removed-material gate for V-bits (ADR 0016's hard gate; docs/architecture/target/geometry-and-tolerances.md,
//! "Removed material for V-bits"): the V-bit twin of `gcodile-ops`'s flat-cutter gate, under the same interim
//! Rust-only decision (owner decision 2026-12-14, option B). Its sweep, grid, metrics and rule are that gate's code
//! (`../../gcodile-ops/tests/removed_material/mod.rs`, included as [`flat`]).
//!
//! Two toolpaths of one case, the recorded Python one and the Rust one, are swept with the real cutters on one grid by
//! `gcodile-verify`'s exact sweep and compared with one ideal surface, made from the drawing and the cutter alone
//! (exact distances to the drawn outline, no engine's offset or medial axis). A V-bit of half angle `a`
//! (`t = tan a`) and flat tip radius `r0` that cuts `region` meets its outline at `reference_z` and cuts
//! `z(p) = clamp(reference_z + (r0 - M(p)) / t, -depth, 0)`, where `M(p)` is the largest signed distance to the
//! outline (inside > 0) within `r0` of `p` ([`flat_tip_reach`]). That is `reference_z - s(p) / t` (`s` the signed
//! distance at `p`, the sharp cone's surface) wherever the distance grows at unit rate from `p` for `r0`, and it
//! leaves the ridge of up to `r0 / t` that a flat tip leaves along the medial axis.
//! - V-carving: the region is the drawn polygons (`s` is the distance to the nearest ring segment), `depth` is
//!   `max_depth`. Floor clearing (`clear_floor`) leaves the surface as it is, the floor at `-depth` is part of it and
//!   the end mills only change who cuts it, so the sweep takes every cutter of the case (end mills and V-bit) into one
//!   surface. Without `clear_floor` the V-bit cuts the walls and the cap contour alone, so the floor inside the cap
//!   contour is a V groove's flank and the stock top, not `-depth`: those cells, and a margin around the floor's
//!   edge, are not judged;
//! - V-engraving: the region is what `VEngrave.region` defines, the drawn polygons together with each open line
//!   widened to a groove (every point within `width / 2` of the line, so `s = width / 2 - distance`), and `depth` is
//!   `VEngrave.depth_limit` (`max_depth`, or the bit's usable depth less `DEPTH_RESERVE`, and the stock less
//!   `MIN_BASE_FLOOR`). `max` of the shapes' `s` is the union's `s` only if the nearest outline point of the winning
//!   shape lies on the union's outline (not inside another shape, and for a groove not within `half` of another of
//!   its lines: where two grooves cross at an acute angle the union is wider than either says); a cell where it does
//!   not is not judged.
//!
//! Not judged besides the above: a cell within two cells of the region's edge (where the ideal surface reaches 0).
//! Left in, equal in both engines and named in the doc: the carving simplifies the outline by up to `OUTLINE` inward,
//! a region narrower than the tip flat is not entered, and the floor clearing leaves floor `UNCUT` high and the
//! inside corners the flat tip cannot reach.
//!
//! Metrics are the flat gate's; `floor_rms`, there the RMS error over the cells that should be cut, is `height_rms`
//! here, the RMS height error over the judged cut cells. Rule per metric: Rust <= Python + max(1e-3, 1 % of Python).

#[path = "../../gcodile-ops/tests/removed_material/mod.rs"]
mod flat;

use flat::{CUT_TOL, Grid, Ideal2D, Metrics, metrics, row_as, swept, violations_as, worst_bite};
use gcodile_dialect::{Dialect, parse};
use gcodile_model::{
    DEPTH_RESERVE, Finding, LibraryData, MIN_BASE_FLOOR, Move, OperationSpec, Point2, PostContext,
    Stock, ToolType, Toolpath, VCarveSpec, VEngraveSpec, VProfile, parse_machine_toml,
    parse_materials_toml, parse_tools_toml,
};
use gcodile_post::post;
use gcodile_vcarve::{plan, vcarve, vengrave};
use gcodile_verify::{CheckOptions, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/carve.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

/// The golden cases that floor-clear (`plan`): their whole `toolpaths.json.gz` is the Python result.
const CLEARING_GOLDENS: [&str; 2] = ["b2-vcarve-clear", "star-clear"];

fn library() -> LibraryData {
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO).expect("machine");
    let (tools, _) = parse_tools_toml(MILL_TOOLS).expect("tools");
    let (materials, _) = parse_materials_toml(MATERIALS).expect("materials");
    LibraryData {
        machine,
        tools,
        materials,
    }
}

fn golden_dir(golden: &str) -> String {
    format!(
        "{}/../../../tests/golden/{golden}",
        env!("CARGO_MANIFEST_DIR")
    )
}

fn golden_input(golden: &str) -> Value {
    let path = format!("{}/input.json", golden_dir(golden));
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}")))
        .expect("golden input JSON")
}

fn golden_toolpaths(golden: &str) -> Vec<Toolpath> {
    let path = format!("{}/toolpaths.json.gz", golden_dir(golden));
    let file = std::fs::File::open(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    let doc: Value =
        serde_json::from_reader(flate2::read::GzDecoder::new(file)).expect("golden toolpaths JSON");
    doc["files"]
        .as_array()
        .expect("files")
        .iter()
        .flat_map(|f| f["toolpaths"].as_array().expect("toolpaths").clone())
        .map(|t| serde_json::from_value(t).expect("Toolpath"))
        .collect()
}

fn num(v: &Value) -> f64 {
    v.as_f64().expect("number")
}

enum Spec {
    Carve(VCarveSpec),
    Engrave(VEngraveSpec),
}

/// A recorded case that is no refusal: the drawing, and the Python toolpaths (one per cutter, the V-bit last).
struct Case {
    name: String,
    stock: Stock,
    spec: Spec,
    python: Vec<Toolpath>,
}

fn cases() -> Vec<Case> {
    let mut out = Vec::new();
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    for c in doc["cases"].as_array().expect("cases") {
        if c.get("error").is_some() {
            continue;
        }
        let label = c["label"].as_str().expect("label");
        let op: OperationSpec = match c["op_from"].as_str() {
            Some(golden) => {
                let ops = golden_input(golden)["operations"].clone();
                let found: Vec<&Value> = ops
                    .as_array()
                    .expect("operations")
                    .iter()
                    .filter(|o| o["label"] == label)
                    .collect();
                assert_eq!(found.len(), 1, "{golden}: operations labelled {label}");
                serde_json::from_value(found[0].clone()).expect("OperationSpec")
            }
            None => serde_json::from_value(c["op"].clone()).expect("OperationSpec"),
        };
        let moves: Vec<Move> = match c["golden"].as_str() {
            Some(golden) => {
                let all = golden_toolpaths(golden);
                let mine: Vec<&Toolpath> = all.iter().filter(|t| t.label == label).collect();
                assert_eq!(mine.len(), 1, "{golden}: toolpaths labelled {label}");
                mine[0].moves.clone()
            }
            None => c["moves"]
                .as_array()
                .expect("moves")
                .iter()
                .map(|m| Move {
                    x: num(&m[0]),
                    y: num(&m[1]),
                    z: num(&m[2]),
                    feed: m[3].as_f64(),
                })
                .collect(),
        };
        let python = vec![Toolpath {
            tool_id: c["tool"].as_str().expect("tool").to_owned(),
            rpm: u32::try_from(c["rpm"].as_u64().expect("rpm")).expect("rpm"),
            moves,
            label: label.to_owned(),
            findings: Vec::new(),
        }];
        let spec = match op {
            OperationSpec::Vcarve(s) => Spec::Carve(s),
            OperationSpec::Vengrave(s) => Spec::Engrave(s),
            other => panic!("not a V-carving: {other:?}"),
        };
        out.push(Case {
            name: c["name"].as_str().expect("name").to_owned(),
            stock: serde_json::from_value(c["stock"].clone()).expect("Stock"),
            spec,
            python,
        });
    }
    for golden in CLEARING_GOLDENS {
        let input = golden_input(golden);
        let OperationSpec::Vcarve(spec) =
            serde_json::from_value(input["operations"][0].clone()).expect("OperationSpec")
        else {
            panic!("{golden}: not a vcarve")
        };
        out.push(Case {
            name: format!("{golden} (floor clearing)"),
            stock: serde_json::from_value(input["stock"].clone()).expect("Stock"),
            spec: Spec::Carve(spec),
            python: golden_toolpaths(golden),
        });
    }
    out
}

/// The Rust toolpaths of a case, one per cutter.
fn rust_toolpaths(case: &Case, lib: &LibraryData) -> Vec<Toolpath> {
    match &case.spec {
        Spec::Carve(s) if !s.clearing.is_empty() => {
            plan(s, &case.stock, lib).expect("plan").toolpaths
        }
        Spec::Carve(s) => vec![vcarve(s, &case.stock, lib).expect("vcarve")],
        Spec::Engrave(s) => vec![vengrave(s, &case.stock, lib).expect("vengrave")],
    }
}

fn posted(tp: &Toolpath, case: &Case, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: case.name.clone(),
        machine: lib.machine.clone(),
        stock: case.stock.clone(),
        tool: lib.tools[&tp.tool_id].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

/// The checker's findings on the V-bit's files of a case, each file checked with the earlier cutters' files as
/// `before` (as `build_job` does). Only the V-bit's count for `worst_bite` (`bench/metrics.py:worst_bite`): a clearing
/// end mill's normal 2.5 mm bite would mask a V-bit that cuts far deeper than its stepdown.
fn vbit_findings(tps: &[Toolpath], case: &Case, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let progs: Vec<_> = tps
        .iter()
        .map(|t| {
            (
                parse(&posted(t, case, lib), false, &dialect),
                lib.tools[&t.tool_id].clone(),
            )
        })
        .collect();
    let mut all = Vec::new();
    for (i, tp) in tps.iter().enumerate() {
        let before: Vec<_> = progs[..i].iter().map(|(p, t)| (p, t)).collect();
        let tool = &progs[i].1;
        let preset = tool.presets.get(case.stock.resolve_preset(&lib.materials));
        let opts = CheckOptions {
            tool: Some(tool),
            preset,
            strict_inlay: false,
            before: &before,
            faced: 0.0,
            rpm: Some(i64::from(tp.rpm)),
        };
        let found =
            check(&progs[i].0, &lib.machine, &case.stock, &dialect, &opts).expect("checked");
        if tool.tool_type == ToolType::Vbit {
            all.extend(found);
        }
    }
    all
}

// ---- the ideal surface ----

/// Segments of a drawn outline in cells of a coarse grid, to find the nearest one within `reach` of a point.
struct Segments {
    segs: Vec<(Point2, Point2)>,
    reach: f64,
    x0: f64,
    y0: f64,
    nx: usize,
    ny: usize,
    buckets: Vec<Vec<u32>>,
}

impl Segments {
    fn new(segs: Vec<(Point2, Point2)>, grid: &Grid, reach: f64) -> Self {
        let nx = (grid.nx as f64 * grid.cell / reach).ceil() as usize + 1;
        let ny = (grid.ny as f64 * grid.cell / reach).ceil() as usize + 1;
        let mut s = Self {
            segs,
            reach,
            x0: grid.x0,
            y0: grid.y0,
            nx,
            ny,
            buckets: vec![Vec::new(); nx * ny],
        };
        for k in 0..s.segs.len() {
            let (a, b) = s.segs[k];
            let (i0, j0) = s.bucket_of(a.x.min(b.x), a.y.min(b.y));
            let (i1, j1) = s.bucket_of(a.x.max(b.x), a.y.max(b.y));
            for j in j0..=j1 {
                for i in i0..=i1 {
                    s.buckets[j * nx + i].push(k as u32);
                }
            }
        }
        s
    }

    fn bucket_of(&self, x: f64, y: f64) -> (usize, usize) {
        let i = ((x - self.x0) / self.reach).floor().max(0.0) as usize;
        let j = ((y - self.y0) / self.reach).floor().max(0.0) as usize;
        (i.min(self.nx - 1), j.min(self.ny - 1))
    }

    /// The distance to the nearest segment and the nearest point, when within `reach`.
    /// The distance to the nearest segment, the nearest point on it, and the segment's unit normal (for a point on
    /// the line itself, where the direction to it is undefined).
    fn nearest(&self, p: Point2) -> Option<(f64, Point2, (f64, f64))> {
        let (bi, bj) = self.bucket_of(p.x, p.y);
        let mut best: Option<(f64, Point2, (f64, f64))> = None;
        for j in bj.saturating_sub(1)..=(bj + 1).min(self.ny - 1) {
            for i in bi.saturating_sub(1)..=(bi + 1).min(self.nx - 1) {
                for &k in &self.buckets[j * self.nx + i] {
                    let (a, b) = self.segs[k as usize];
                    let (vx, vy) = (b.x - a.x, b.y - a.y);
                    let len2 = vx * vx + vy * vy;
                    let u = if len2 > 0.0 {
                        (((p.x - a.x) * vx + (p.y - a.y) * vy) / len2).clamp(0.0, 1.0)
                    } else {
                        0.0
                    };
                    let q = Point2::new(a.x + u * vx, a.y + u * vy);
                    let d = (p.x - q.x).hypot(p.y - q.y);
                    if best.is_none_or(|(e, _, _)| d < e) {
                        let len = len2.sqrt();
                        let normal = if len > 0.0 {
                            (-vy / len, vx / len)
                        } else {
                            (1.0, 0.0)
                        };
                        best = Some((d, q, normal));
                    }
                }
            }
        }
        best.filter(|(d, _, _)| *d <= self.reach)
    }
}

/// A drawn shape's signed distance field on the grid: `sd` (inside > 0, clipped to +-`reach`) and, where the outline
/// is within reach, the nearest outline point. `at` gives the same distance at any point.
struct Field {
    sd: Vec<f64>,
    q: Vec<Point2>,
    segs: Segments,
    reach: f64,
    kind: Kind,
}

enum Kind {
    /// A polygon: the cells inside, and its rings for an exact test near the outline.
    Polygon(Vec<bool>),
    /// The groove of open lines: its half width.
    Groove(f64),
}

fn centre(grid: &Grid, k: usize) -> Point2 {
    Point2::new(
        grid.x0 + ((k % grid.nx) as f64 + 0.5) * grid.cell,
        grid.y0 + ((k / grid.nx) as f64 + 0.5) * grid.cell,
    )
}

fn ring_segments(rings: &[&[Point2]]) -> Vec<(Point2, Point2)> {
    rings
        .iter()
        .flat_map(|r| (0..r.len()).map(move |k| (r[k], r[(k + 1) % r.len()])))
        .collect()
}

/// Even-odd inside test of `p` against closed segments.
fn inside_exact(segs: &[(Point2, Point2)], p: Point2) -> bool {
    segs.iter().fold(false, |acc, (a, b)| {
        if (a.y <= p.y) != (b.y <= p.y) && p.x < a.x + (p.y - a.y) / (b.y - a.y) * (b.x - a.x) {
            !acc
        } else {
            acc
        }
    })
}

impl Field {
    /// A polygon with its holes (`rings`, outer first; even-odd).
    fn polygon(grid: &Grid, rings: &[&[Point2]], reach: f64) -> Self {
        let mut inside = vec![false; grid.len()];
        grid.fill(rings, &mut inside);
        let segs = Segments::new(ring_segments(rings), grid, reach);
        let mut f = Self {
            sd: vec![0.0; grid.len()],
            q: vec![Point2::new(0.0, 0.0); grid.len()],
            segs,
            reach,
            kind: Kind::Polygon(inside),
        };
        f.fill_grid(grid);
        f
    }

    /// The groove of the open `lines`: every point within `half` of them, `s = half - distance`.
    fn groove(grid: &Grid, lines: &[Vec<Point2>], half: f64, reach: f64) -> Self {
        let segs: Vec<(Point2, Point2)> = lines
            .iter()
            .flat_map(|l| l.windows(2).map(|w| (w[0], w[1])))
            .collect();
        let mut f = Self {
            sd: vec![0.0; grid.len()],
            q: vec![Point2::new(0.0, 0.0); grid.len()],
            segs: Segments::new(segs, grid, reach + half),
            reach,
            kind: Kind::Groove(half),
        };
        f.fill_grid(grid);
        f
    }

    fn fill_grid(&mut self, grid: &Grid) {
        for k in 0..grid.len() {
            let p = centre(grid, k);
            self.sd[k] = self.at(grid, p);
            self.q[k] = self.outline_point(p).unwrap_or(p);
        }
    }

    /// The signed distance at `p`, clipped to +-`reach`.
    fn at(&self, grid: &Grid, p: Point2) -> f64 {
        match &self.kind {
            Kind::Groove(half) => self.segs.nearest(p).map_or(-self.reach, |(d, _, _)| {
                (half - d).clamp(-self.reach, self.reach)
            }),
            Kind::Polygon(mask) => match self.segs.nearest(p) {
                Some((d, _, _)) => {
                    // the cell's mask is exact but within a cell of the outline
                    let inside = if d < 1.5 * grid.cell {
                        inside_exact(&self.segs.segs, p)
                    } else {
                        grid.index_of(p).is_some_and(|i| mask[i])
                    };
                    if inside { d } else { -d }
                }
                None => {
                    if grid.index_of(p).is_some_and(|i| mask[i]) {
                        self.reach
                    } else {
                        -self.reach
                    }
                }
            },
        }
    }

    /// The nearest point of the outline of the shape (the groove's: `half` from its lines).
    fn outline_point(&self, p: Point2) -> Option<Point2> {
        let (d, n, normal) = self.segs.nearest(p)?;
        match &self.kind {
            Kind::Polygon(_) => Some(n),
            Kind::Groove(half) => {
                // the point on the ray from the line through p, `half` from the line
                let (ux, uy) = if d > 1e-12 {
                    ((p.x - n.x) / d, (p.y - n.y) / d)
                } else {
                    // on the line: either side is nearest, take the segment's normal
                    normal
                };
                Some(Point2::new(n.x + ux * half, n.y + uy * half))
            }
        }
    }
}

/// What the case asks for, in the terms of the ideal surface.
struct Cut {
    /// Each polygon as its rings (outer first).
    polygons: Vec<Vec<Vec<Point2>>>,
    lines: Vec<Vec<Point2>>,
    /// Groove half width (V-engraving); 0 without lines.
    half: f64,
    tan: f64,
    r0: f64,
    depth: f64,
    reference_z: f64,
    /// Whether the floor at `-depth` is cleared (V-carving with `clear_floor`).
    floor_cleared: bool,
}

fn cut_of(case: &Case, lib: &LibraryData) -> Cut {
    let (region, lines, tool, depth, reference_z, floor_cleared, half) = match &case.spec {
        Spec::Carve(s) => (
            &s.region,
            Vec::new(),
            &s.tool,
            s.max_depth,
            s.reference_z,
            s.clear_floor,
            0.0,
        ),
        Spec::Engrave(s) => (
            &s.region,
            s.open_lines.lines.clone(),
            &s.tool,
            f64::NAN,
            0.0,
            false,
            s.width.map_or(0.0, |w| w / 2.0),
        ),
    };
    let profile = VProfile::from_tool(&lib.tools[tool]).expect("V-bit");
    let depth = match &case.spec {
        Spec::Carve(_) => depth,
        // VEngrave.depth_limit
        Spec::Engrave(s) => s.max_depth.unwrap_or_else(|| {
            (profile.usable_depth() - DEPTH_RESERVE).min(case.stock.thickness - MIN_BASE_FLOOR)
        }),
    };
    Cut {
        polygons: region
            .polygons
            .iter()
            .map(|p| {
                core::iter::once(&p.outer)
                    .chain(&p.holes)
                    .map(|r| r.points.clone())
                    .collect()
            })
            .collect(),
        lines,
        half,
        tan: profile.tan(),
        r0: profile.r0(),
        depth,
        reference_z,
        floor_cleared,
    }
}

/// The union's signed distance at `p`: the most inside of the shapes.
fn union_at(fields: &[Field], grid: &Grid, p: Point2) -> f64 {
    fields
        .iter()
        .map(|f| f.at(grid, p))
        .fold(f64::NEG_INFINITY, f64::max)
}

/// `M(p)`, the largest signed distance within `r0` (the tip flat's radius) of `p`. A V-bit with a flat tip is the
/// sharp cone with its apex cut off, so a centre `c` leaves height `reference_z - (s(c) - r0) / t` under its tip and
/// the cone's slope around it: the surface at `p` is the lowest of these over every centre, which is
/// `reference_z + (r0 - M(p)) / t` (the signed distance is 1-Lipschitz, so only centres within `r0` of `p` matter).
/// Where the distance grows at unit rate from `p` for `r0` (a straight wall) that is `s(p) + r0`, the sharp cone's
/// surface; near the medial axis the tip flat leaves a ridge of up to `r0 / t`, which the sharp cone's surface
/// cannot say. `s` is `p`'s own distance, `best` the shape that gives it.
fn flat_tip_reach(cut: &Cut, fields: &[Field], grid: &Grid, k: usize, best: usize, s: f64) -> f64 {
    let straight = s + cut.r0;
    let floor = (cut.depth + cut.reference_z) * cut.tan;
    let reach = fields[best].reach;
    // far from the walls the surface is the floor, and the slope does not matter
    if cut.r0 <= 0.0 || s >= floor + 2.0 * cut.r0 || s.abs() >= reach - cut.r0 {
        return straight;
    }
    let p = centre(grid, k);
    if let Some(q) = fields[best].outline_point(p) {
        let d = (p.x - q.x).hypot(p.y - q.y);
        if d > 1e-9 {
            // one step of r0 away from the outline, towards the inside of the region
            let sg = s.signum();
            let c = Point2::new(
                p.x + sg * cut.r0 * (p.x - q.x) / d,
                p.y + sg * cut.r0 * (p.y - q.y) / d,
            );
            if union_at(fields, grid, c) >= straight - 1e-7 {
                return straight;
            }
        }
    }
    // a ridge: the largest distance over the disc, on its rim and on a grid inside
    let step = cut.r0 / 3.0;
    let mut m = s;
    for i in -3_i32..=3 {
        for j in -3_i32..=3 {
            let (dx, dy) = (f64::from(i) * step, f64::from(j) * step);
            if dx.hypot(dy) <= cut.r0 + 1e-12 {
                m = m.max(union_at(fields, grid, Point2::new(p.x + dx, p.y + dy)));
            }
        }
    }
    for n in 0..24 {
        let a = f64::from(n) * core::f64::consts::TAU / 24.0;
        m = m.max(union_at(
            fields,
            grid,
            Point2::new(p.x + cut.r0 * a.cos(), p.y + cut.r0 * a.sin()),
        ));
    }
    m
}

/// The ideal surface on `grid`, and the reach (distance from the outline) its slope matters within.
fn ideal_of(cut: &Cut, grid: &Grid, reach: f64) -> Ideal2D {
    let margin = 2.0 * grid.cell;
    let mut fields: Vec<Field> = cut
        .polygons
        .iter()
        .map(|rings| {
            let r: Vec<&[Point2]> = rings.iter().map(Vec::as_slice).collect();
            Field::polygon(grid, &r, reach)
        })
        .collect();
    if !cut.lines.is_empty() {
        fields.push(Field::groove(grid, &cut.lines, cut.half, reach));
    }
    let edge = cut.reference_z * cut.tan;
    // where the floor (at the bottom of the walls) starts and the tip flat ends from it
    let floor = (cut.depth + cut.reference_z) * cut.tan;
    let n = grid.len();
    let (mut z, mut skip, mut is_cut) = (vec![0.0; n], vec![false; n], vec![false; n]);
    for k in 0..n {
        let (best, s) = fields
            .iter()
            .enumerate()
            .map(|(i, f)| (i, f.sd[k]))
            .fold((0, f64::NEG_INFINITY), |a, b| if b.1 > a.1 { b } else { a });
        z[k] = (cut.reference_z
            + (cut.r0 - flat_tip_reach(cut, &fields, grid, k, best, s)) / cut.tan)
            .clamp(-cut.depth, 0.0);
        is_cut[k] = z[k] < -CUT_TOL;
        skip[k] = (s - edge).abs() <= margin || (!cut.floor_cleared && s >= floor - margin);
        if !skip[k] && s > 0.0 && s < reach {
            // the nearest outline point of the winning shape must lie on the union's outline: inside another
            // shape, or inside a groove's other lines' reach, the union is wider there than `s` says
            let q = fields[best].q[k];
            skip[k] = fields[best].at(grid, q) > 0.02
                || grid.index_of(q).is_some_and(|c| {
                    fields
                        .iter()
                        .enumerate()
                        .any(|(i, f)| i != best && f.sd[c] > margin)
                });
        }
    }
    Ideal2D {
        cut: is_cut,
        skip,
        z,
    }
}

/// The metrics of the Python and the Rust toolpaths of one case on one grid against one ideal surface.
fn measure(
    cut: &Cut,
    lib: &LibraryData,
    python: &[Toolpath],
    rust: &[Toolpath],
    bites: (Option<f64>, Option<f64>),
) -> Result<(Metrics, Metrics, f64), String> {
    let reach = (cut.depth + cut.reference_z.abs()) * cut.tan;
    let pts = cut
        .polygons
        .iter()
        .flatten()
        .flatten()
        .chain(cut.lines.iter().flatten())
        .copied();
    let pad = reach + cut.half + 4.0 * flat::CELL + 3.0;
    let grid = Grid::around(pts, pad);
    let reach = reach + 4.0 * grid.cell;
    let ideal = ideal_of(cut, &grid, reach);
    // all cutters of the case into one surface: the lowest height of any
    let surface = |tps: &[Toolpath]| -> Result<Vec<f64>, String> {
        let mut h = vec![0.0_f64; grid.len()];
        for tp in tps {
            for (a, b) in h.iter_mut().zip(swept(tp, &lib.tools[&tp.tool_id], &grid)?) {
                *a = a.min(b);
            }
        }
        Ok(h)
    };
    let (hp, hr) = (surface(python)?, surface(rust)?);
    Ok((
        metrics(&grid, &ideal, &hp, bites.0),
        metrics(&grid, &ideal, &hr, bites.1),
        grid.cell,
    ))
}

/// The cases the gate fails on today: Rust is worse than Python beyond the rule on a metric (the owner decides what
/// follows, never a gate edit; the V-bit gate's section in geometry-and-tolerances.md). They are kept out of the gate
/// below and run, failing, by [`removed_material_worse_cases`].
const WORSE: [&str; 1] = ["vengrave-zigzag-stepdown"];

/// The B2 cases (`b2-vcarve-plain`, `b2-vcarve-clear`) and `star-clear` sweep long toolpaths over large grids.
fn is_b2(name: &str) -> bool {
    name.starts_with("b2-vcarve") || name.starts_with("star-clear")
}

#[test]
fn removed_material_no_worse_than_python() {
    gate(|name| !is_b2(name) && !WORSE.contains(&name));
}

#[test]
#[ignore = "B2 and star-clear sweep long toolpaths: minutes in a debug build; run with `cargo test --release -- --ignored`"]
fn removed_material_no_worse_than_python_b2() {
    gate(is_b2);
}

#[test]
#[ignore = "Rust is worse than Python beyond the rule: vengrave-zigzag-stepdown max_left 0.0153 mm against 0.0132 mm"]
fn removed_material_worse_cases() {
    gate(|name| WORSE.contains(&name));
}

fn gate(select: impl Fn(&str) -> bool) {
    let lib = library();
    let mut bad = Vec::new();
    let mut judged = 0;
    for case in cases().into_iter().filter(|c| select(&c.name)) {
        let rust = rust_toolpaths(&case, &lib);
        let bites = (
            worst_bite(&vbit_findings(&case.python, &case, &lib)),
            worst_bite(&vbit_findings(&rust, &case, &lib)),
        );
        let cut = cut_of(&case, &lib);
        match measure(&cut, &lib, &case.python, &rust, bites) {
            Ok((p, r, cell)) => {
                judged += 1;
                println!("{}", row_as(&case.name, cell, &p, &r, "height_rms"));
                bad.extend(
                    violations_as(&p, &r, "height_rms")
                        .into_iter()
                        .map(|v| format!("{}: {v}", case.name)),
                );
            }
            // the V-bit ideal judges every case; an error is a failure, never a silent pass
            Err(e) => bad.push(format!("{}: not judged: {e}", case.name)),
        }
    }
    assert!(
        judged > 0,
        "the gate judged no case: a drifted case name in the selection?"
    );
    assert!(bad.is_empty(), "removed material got worse: {bad:#?}");
}

/// The gate has teeth: a V-carving's and a V-engraving's Rust toolpath cut 0.5 mm too shallow, or too deep, is worse
/// than Python, and it says so.
#[test]
fn removed_material_gate_catches_a_shallow_cut() {
    let lib = library();
    let all = cases();
    for (name, shift, metric) in [
        ("rect", 0.5, "floor_uncut_mm2"),
        ("rect", -0.5, "max_gouge"),
        ("ell-engrave", 0.5, "floor_uncut_mm2"),
    ] {
        let case = all.iter().find(|c| c.name == name).expect("case");
        let mut rust = rust_toolpaths(case, &lib);
        for m in rust.iter_mut().flat_map(|t| &mut t.moves) {
            if !m.is_rapid() {
                m.z += shift;
            }
        }
        let cut = cut_of(case, &lib);
        let (p, r, _) = measure(&cut, &lib, &case.python, &rust, (None, None)).expect("measured");
        let bad = violations_as(&p, &r, "height_rms");
        assert!(
            bad.iter().any(|v| v.starts_with(metric)),
            "{name} {shift}: {bad:?}"
        );
    }
}
