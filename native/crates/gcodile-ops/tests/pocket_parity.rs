#![allow(
    clippy::disallowed_types,
    clippy::disallowed_methods,
    clippy::float_cmp
)]
//! `gcodile_ops::pocket` against the Python engine's `Pocket.generate`, on the cases recorded by
//! `scripts/record_ops_fixtures.py` in `tests/fixtures/pocket.json`: every Pocket the golden corpus generates
//! (`pocket-and-trace`, the floor clearing of `b2-vcarve-clear` and `star-clear`, the two flat-cutter pockets of
//! `notch-inlay-nc`), and synthetic ones for vertex rotations and windings, islands, several regions, rings that
//! split and vanish, the 0.1 µm mitre seam, pass counts, cutters, material, link and ramp options, and the refusals.
//!
//! The gates (`docs/architecture/target/geometry-and-tolerances.md`, ADR 0016):
//! - every case: the same tool, rpm, label, feeds, rapid heights and count, every pass level and the final depth;
//! - every case but the three in [`OFFSET_DIFFERS`]: the golden rule of `tests/test_goldens.py`, the same moves with
//!   every coordinate and feed within `GEOM_TOL` = 1e-6 mm (held because `gcodile-geom` gives GEOS's offset vertices
//!   on these cases, and the cut order is canonical in both engines), and the same G-code bytes: the Rust toolpath
//!   and the Python toolpath posted by `gcodile-post`;
//! - [`OFFSET_DIFFERS`]: curved shapes where `gcodile-geom`'s offset ring places a few vertices (cusps, a doubled
//!   vertex 5 µm apart) up to about 7 µm off GEOS's, which densifies and ramps differently; held, as ADR 0016 asks
//!   of offsets, to the diagnostic bound and to everything below, not move for move;
//! - every case: the toolpath shape (diagnostic), the Hausdorff distance against the Python toolpath within
//!   max(0.02 mm, 0.002 x the tool radius), and the rapids within it;
//! - every case: the laps (split at rapids and lifted links) in the same order, with the same count per depth level
//!   (a missing or extra ring fails), the same direction (sign of the signed area) and their start and bounding-box
//!   centre within that bound; the move count within 3 % of Python's;
//! - the stepover: every vertex of every offset ring `gcodile-geom` gives lies on the cut at the final depth (within
//!   the bound: `_simplify` merges points up to 1e-3 mm off a line, and its merges add up);
//! - the cutting shape: its area within 1e-6 mm², and its part and hole counts, as GEOS's (the seam);
//! - checker verdict: the Rust toolpath, posted (precision 3, arcs off) and checked by `gcodile-verify`, gives the
//!   Python checker's findings on the Python toolpath, and so does the Python toolpath posted and checked the same
//!   way.

mod removed_material;

use std::collections::BTreeMap;

use gcodile_dialect::{Dialect, parse};
use gcodile_geom::{ArcSteps, BufferStyle, Join, area, buffer};
use gcodile_model::{
    Finding, LibraryData, Move, PocketSpec, Point2, PostContext, Stock, Toolpath,
    parse_machine_toml, parse_materials_toml, parse_tools_toml,
};
use gcodile_ops::{OpsError, SEAM, cutting_shape, pocket};
use gcodile_post::post;
use gcodile_verify::{CheckOptions, check};
use serde_json::Value;

const FIXTURE: &str = include_str!("fixtures/pocket.json");
const SHAPEOKO: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const MILL_TOOLS: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const GRBL: &str = include_str!("../../../../gcodile/data/dialects/grbl.toml");

/// `tests/test_goldens.py`'s `GEOM_TOL`: coordinates, feeds and finding values.
const GEOM_TOL: f64 = 1e-6;
/// The golden pockets whose offset rings from `gcodile-geom` leave GEOS's by more than 1e-6 mm at a few vertices:
/// held to the diagnostic bound, the findings and the structure, not move for move (measured: Hausdorff 4.9e-6,
/// 6.9e-3 and 1.6e-3 mm).
const OFFSET_DIFFERS: [&str; 3] = [
    "pocket-and-trace: holes pocket with islands",
    "b2-vcarve-clear: V carving: floor clearing",
    "star-clear: V carving: floor clearing",
];

/// ADR 0016's diagnostic bound on the distance to a GEOS result: max(0.02 mm, 0.002 x the offset distance).
fn shape_bound(offset: f64) -> f64 {
    0.02_f64.max(0.002 * offset.abs())
}

fn library() -> LibraryData {
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO).expect("shapeoko-3-xxl.toml");
    let (tools, _) = parse_tools_toml(MILL_TOOLS).expect("mill.toml");
    let (materials, _) = parse_materials_toml(MATERIALS).expect("materials.toml");
    LibraryData {
        machine,
        tools,
        materials,
    }
}

struct Shape {
    area: f64,
    parts: usize,
    holes: usize,
}

struct Case {
    name: String,
    spec: PocketSpec,
    stock: Stock,
    expected: Result<(Toolpath, Shape, Vec<Finding>), String>,
}

fn cases() -> Vec<Case> {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture JSON");
    assert_eq!(doc["format"], "gcodile-ops-pocket-fixture");
    doc["cases"]
        .as_array()
        .expect("cases")
        .iter()
        .map(|c| {
            assert_eq!(c["machine_id"], "shapeoko-3-xxl");
            let mut op = c["op"].clone();
            let obj = op.as_object_mut().expect("op");
            assert_eq!(obj.remove("kind"), Some(Value::from("pocket")));
            let expected = match c.get("error") {
                Some(e) => Err(e.as_str().expect("error text").to_owned()),
                None => {
                    let s = &c["cutting_shape"];
                    Ok((
                        serde_json::from_value(c["toolpath"].clone()).expect("toolpath"),
                        Shape {
                            area: s["area"].as_f64().expect("area"),
                            parts: s["parts"].as_u64().expect("parts") as usize,
                            holes: s["holes"].as_u64().expect("holes") as usize,
                        },
                        serde_json::from_value(c["findings"].clone()).expect("findings"),
                    ))
                }
            };
            Case {
                name: c["name"].as_str().expect("name").to_owned(),
                spec: serde_json::from_value(op).expect("PocketSpec"),
                stock: serde_json::from_value(c["stock"].clone()).expect("Stock"),
                expected,
            }
        })
        .collect()
}

fn xyz(m: &Move) -> [f64; 3] {
    [m.x, m.y, m.z]
}

/// The largest distance from a point of `pts` to the polyline `line` (3D).
fn to_polyline(pts: &[[f64; 3]], line: &[[f64; 3]]) -> f64 {
    let mut worst: f64 = 0.0;
    for p in pts {
        let mut best = f64::INFINITY;
        for w in line.windows(2) {
            let (a, b) = (w[0], w[1]);
            let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
            let ap = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
            let den = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
            let t = if den > 0.0 {
                ((ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / den).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let d = [ap[0] - t * ab[0], ap[1] - t * ab[1], ap[2] - t * ab[2]];
            best = best.min((d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt());
        }
        if line.len() == 1 {
            let a = line[0];
            best = ((p[0] - a[0]).powi(2) + (p[1] - a[1]).powi(2) + (p[2] - a[2]).powi(2)).sqrt();
        }
        worst = worst.max(best);
    }
    worst
}

/// The symmetric Hausdorff distance between two toolpaths read as 3D polylines.
fn toolpath_hausdorff(a: &Toolpath, b: &Toolpath) -> f64 {
    let pa: Vec<[f64; 3]> = a.moves.iter().map(xyz).collect();
    let pb: Vec<[f64; 3]> = b.moves.iter().map(xyz).collect();
    to_polyline(&pa, &pb).max(to_polyline(&pb, &pa))
}

/// The largest coordinate or feed difference when both toolpaths have the same moves, rapid for rapid.
fn same_moves_within(a: &Toolpath, b: &Toolpath) -> Option<f64> {
    if a.moves.len() != b.moves.len() {
        return None;
    }
    let mut worst: f64 = 0.0;
    for (m, n) in a.moves.iter().zip(&b.moves) {
        match (m.feed, n.feed) {
            (None, None) => {}
            (Some(f), Some(g)) => worst = worst.max((f - g).abs()),
            _ => return None,
        }
        worst = worst.max(
            (m.x - n.x)
                .abs()
                .max((m.y - n.y).abs())
                .max((m.z - n.z).abs()),
        );
    }
    Some(worst)
}

/// The distinct heights of the feed moves, rounded to 1e-9 mm (the pass depths, ramp heights aside, and the tab top).
fn feed_heights(tp: &Toolpath) -> Vec<i64> {
    let mut z: Vec<i64> = tp
        .moves
        .iter()
        .filter(|m| !m.is_rapid())
        .map(|m| (m.z * 1e9).round() as i64)
        .collect();
    z.sort_unstable();
    z.dedup();
    z
}

/// The feeds used, rounded to 1e-6 mm/min.
fn feeds(tp: &Toolpath) -> Vec<i64> {
    let mut f: Vec<i64> = tp
        .moves
        .iter()
        .filter_map(|m| m.feed)
        .map(|f| (f * 1e6).round() as i64)
        .collect();
    f.sort_unstable();
    f.dedup();
    f
}

/// The rapid moves and where the feed moves start and end: everything but the cut itself.
fn rapids(tp: &Toolpath) -> Vec<Move> {
    tp.moves.iter().filter(|m| m.is_rapid()).copied().collect()
}

/// The toolpath alone in one file, as the golden corpus posts it: precision 3, arcs off.
fn posted(tp: &Toolpath, case: &Case, lib: &LibraryData) -> String {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let ctx = PostContext {
        job_name: case.name.clone(),
        machine: lib.machine.clone(),
        stock: case.stock.clone(),
        tool: lib.tools[&case.spec.tool].clone(),
        air_frame: false,
        arcs: false,
        precision: 3,
    };
    post(&ctx, std::slice::from_ref(tp), &dialect).expect("posted")
}

fn findings_of(tp: &Toolpath, case: &Case, lib: &LibraryData) -> Vec<Finding> {
    let dialect = Dialect::from_toml(GRBL).expect("grbl.toml");
    let tool = lib.tools[&case.spec.tool].clone();
    let prog = parse(&posted(tp, case, lib), false, &dialect);
    let preset = tool.presets.get(case.stock.resolve_preset(&lib.materials));
    let opts = CheckOptions {
        tool: Some(&tool),
        preset,
        strict_inlay: false,
        before: &[],
        faced: 0.0,
        rpm: Some(i64::from(tp.rpm)),
    };
    check(&prog, &lib.machine, &case.stock, &dialect, &opts).expect("checked")
}

fn assert_findings(case: &str, got: &[Finding], want: &[Finding]) {
    assert_eq!(
        got.len(),
        want.len(),
        "{case}: findings {got:?} != {want:?}"
    );
    for (g, w) in got.iter().zip(want) {
        assert_eq!(
            (g.level, &g.code, &g.text),
            (w.level, &w.code, &w.text),
            "{case}"
        );
        match (g.value, w.value) {
            (None, None) => {}
            (Some(a), Some(b)) => assert!(
                (a - b).abs() <= GEOM_TOL,
                "{case}: {} value {a} != {b}",
                g.code
            ),
            _ => panic!("{case}: {} value {:?} != {:?}", g.code, g.value, w.value),
        }
    }
}

fn stepdown(case: &Case, lib: &LibraryData) -> f64 {
    let preset = lib.tools[&case.spec.tool]
        .preset(case.stock.resolve_preset(&lib.materials))
        .expect("preset")
        .stepdown;
    case.spec.stepdown.filter(|&x| x != 0.0).unwrap_or(preset)
}

/// The largest distance from a vertex of an offset ring (radius + k x stepover x diameter, every k until nothing is
/// left) to the cut at the final depth, in XY.
fn stepover_gap(case: &Case, lib: &LibraryData, got: &Toolpath) -> (usize, f64) {
    let tool = &lib.tools[&case.spec.tool];
    let shape = cutting_shape(&case.spec).expect("cutting shape");
    let deepest = got.moves.iter().map(|m| m.z).fold(f64::INFINITY, f64::min);
    let floor: Vec<[Point2; 2]> = got
        .moves
        .windows(2)
        .filter(|w| !w[1].is_rapid() && w[0].z == deepest && w[1].z == deepest)
        .map(|w| [Point2::new(w[0].x, w[0].y), Point2::new(w[1].x, w[1].y)])
        .collect();
    let style = BufferStyle {
        join: Join::Round,
        arc: ArcSteps::QuadSegs(16),
    };
    let (mut rings, mut worst) = (0, 0.0_f64);
    for k in 0.. {
        let d = tool.radius() + f64::from(k) * case.spec.stepover * tool.diameter;
        let g = buffer(&shape, -d, &style).expect("buffer");
        if g.polygons.is_empty() {
            break;
        }
        for poly in &g.polygons {
            if area(&gcodile_model::Region {
                polygons: vec![poly.clone()],
            }) < 1e-9
            {
                continue;
            }
            for ring in std::iter::once(&poly.outer).chain(&poly.holes) {
                rings += 1;
                for p in &ring.points {
                    let pp = [p.x, p.y, 0.0];
                    let best = floor
                        .iter()
                        .map(|[a, b]| to_polyline(&[pp], &[[a.x, a.y, 0.0], [b.x, b.y, 0.0]]))
                        .fold(f64::INFINITY, f64::min);
                    worst = worst.max(best);
                }
            }
        }
    }
    (rings, worst)
}

/// One lap as the toolpath shows it: the feed moves from an entry (after a rapid) or a lifted link (a feed move up)
/// to the next. Where links stay on the floor (`link_clearance` 0, or a ring entered where the last one ended) the
/// laps they join are one; both engines are split by the same rule.
struct Lap {
    /// the lowest height, rounded to 1e-9 mm: the depth level
    level: i64,
    /// twice the signed area of the XY polyline, closed: its sign is the cut direction
    area: f64,
    first: Point2,
    /// the centre of its XY bounding box
    centre: Point2,
}

fn laps(tp: &Toolpath) -> Vec<Lap> {
    let mut runs: Vec<Vec<Move>> = Vec::new();
    let mut run: Vec<Move> = Vec::new();
    let mut prev: Option<Move> = None;
    for m in &tp.moves {
        let lift = prev.is_some_and(|p| !m.is_rapid() && m.z > p.z + 1e-9);
        if (m.is_rapid() || lift) && !run.is_empty() {
            runs.push(std::mem::take(&mut run));
        }
        if !m.is_rapid() {
            run.push(*m);
        }
        prev = Some(*m);
    }
    if !run.is_empty() {
        runs.push(run);
    }
    runs.iter()
        .map(|r| {
            let n = r.len();
            let area = (0..n)
                .map(|i| {
                    let (a, b) = (r[i], r[(i + 1) % n]);
                    a.x * b.y - b.x * a.y
                })
                .sum();
            let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
            for m in r {
                lo = [lo[0].min(m.x), lo[1].min(m.y)];
                hi = [hi[0].max(m.x), hi[1].max(m.y)];
            }
            Lap {
                level: (r.iter().map(|m| m.z).fold(f64::INFINITY, f64::min) * 1e9).round() as i64,
                area,
                first: Point2::new(r[0].x, r[0].y),
                centre: Point2::new(f64::midpoint(lo[0], hi[0]), f64::midpoint(lo[1], hi[1])),
            }
        })
        .collect()
}

/// The laps of both toolpaths in the same order: the same count per depth level (a missing or extra ring fails),
/// the same direction, and the same start and place within `bound`.
fn assert_same_laps(name: &str, got: &Toolpath, want: &Toolpath, bound: f64) {
    let (lg, lw) = (laps(got), laps(want));
    let per_level = |l: &[Lap]| {
        let mut m = BTreeMap::new();
        for lap in l {
            *m.entry(lap.level).or_insert(0usize) += 1;
        }
        m
    };
    assert_eq!(
        per_level(&lg),
        per_level(&lw),
        "{name}: laps per depth level"
    );
    for (i, (g, w)) in lg.iter().zip(&lw).enumerate() {
        assert_eq!(g.level, w.level, "{name}: lap {i} level");
        if w.area.abs() > 1e-3 {
            assert_eq!(g.area > 0.0, w.area > 0.0, "{name}: lap {i} direction");
        }
        assert!(
            (g.first.x - w.first.x).hypot(g.first.y - w.first.y) <= bound,
            "{name}: lap {i} starts at {:?}, not {:?}",
            g.first,
            w.first
        );
        assert!(
            (g.centre.x - w.centre.x).hypot(g.centre.y - w.centre.y) <= bound,
            "{name}: lap {i} lies at {:?}, not {:?}",
            g.centre,
            w.centre
        );
    }
}

struct Measured {
    exact: Option<f64>,
    toolpath: f64,
    stepover: (usize, f64),
    moves: (usize, usize),
    laps: usize,
}

fn measure(case: &Case, lib: &LibraryData) -> Option<Measured> {
    let (got, (want, shape, findings)) =
        match (pocket(&case.spec, &case.stock, lib), &case.expected) {
            (Err(e), Err(msg)) => {
                assert_eq!(&e.to_string(), msg, "{}", case.name);
                return None;
            }
            (Ok(got), Ok((tp, s, f))) => (
                got,
                (
                    tp.clone(),
                    Shape {
                        area: s.area,
                        parts: s.parts,
                        holes: s.holes,
                    },
                    f.clone(),
                ),
            ),
            (Ok(_), Err(msg)) => panic!("{}: expected the refusal {msg:?}", case.name),
            (Err(e), Ok(_)) => panic!("{}: refused: {e}", case.name),
        };
    let name = case.name.as_str();
    assert_eq!(
        (&got.tool_id, got.rpm, &got.label),
        (&want.tool_id, want.rpm, &want.label),
        "{name}"
    );
    assert!(got.findings.is_empty(), "{name}");
    assert_eq!(feeds(&got), feeds(&want), "{name}: feeds");

    // the cutting shape: the seam closes the same gaps and holes as GEOS's
    let cut = cutting_shape(&case.spec).expect("cutting shape");
    assert!(
        (area(&cut) - shape.area).abs() <= GEOM_TOL,
        "{name}: cutting shape area {} != {}",
        area(&cut),
        shape.area
    );
    assert_eq!(
        cut.polygons.len(),
        shape.parts,
        "{name}: cutting shape parts"
    );
    assert_eq!(
        cut.polygons.iter().map(|p| p.holes.len()).sum::<usize>(),
        shape.holes,
        "{name}: cutting shape holes"
    );

    // the rapids: their count and heights; where they go within the shape bound
    let bound = shape_bound(lib.tools[&case.spec.tool].radius());
    let (rg, rw) = (rapids(&got), rapids(&want));
    assert_eq!(rg.len(), rw.len(), "{name}: rapid count");
    for (a, b) in rg.iter().zip(&rw) {
        assert_eq!(a.z, b.z, "{name}: rapid height");
        assert!(
            (a.x - b.x).hypot(a.y - b.y) <= bound,
            "{name}: rapid {a:?} != {b:?}"
        );
    }

    // every pass level is cut, in both toolpaths, and the deepest is the depth
    let n = (case.spec.depth / stepdown(case, lib) - 1e-9).ceil() as usize;
    assert!(n >= 1, "{name}: no passes");
    let (hg, hw) = (feed_heights(&got), feed_heights(&want));
    assert_eq!(hg.first(), hw.first(), "{name}: final depth");
    assert_eq!(
        hg.first().copied(),
        Some((-case.spec.depth * 1e9).round() as i64),
        "{name}: final depth"
    );
    for i in 1..=n {
        let level = -case.spec.depth * i as f64 / n as f64;
        let key = (level * 1e9).round() as i64;
        assert!(
            hw.contains(&key),
            "{name}: pass {i}/{n} at {level} missing in Python's toolpath"
        );
        assert!(hg.contains(&key), "{name}: pass {i}/{n} at {level} missing");
    }

    // the laps in the same order, direction and place; the move count within 3 %
    assert_same_laps(name, &got, &want, bound);
    let (ng, nw) = (got.moves.len() as f64, want.moves.len() as f64);
    assert!(
        (ng - nw).abs() <= 0.03 * nw,
        "{name}: {ng} moves, Python {nw}"
    );

    // G-code text: the same bytes as the Python toolpath posted by the same writer
    if !OFFSET_DIFFERS.contains(&name) {
        assert!(
            posted(&got, case, lib) == posted(&want, case, lib),
            "{name}: posted G-code differs"
        );
    }

    // checker verdict: the Python checker's findings on the Python toolpath
    assert_findings(name, &findings_of(&want, case, lib), &findings);
    assert_findings(name, &findings_of(&got, case, lib), &findings);

    Some(Measured {
        exact: same_moves_within(&got, &want),
        toolpath: toolpath_hausdorff(&got, &want),
        stepover: stepover_gap(case, lib, &got),
        moves: (got.moves.len(), want.moves.len()),
        laps: laps(&want).len(),
    })
}

#[test]
fn pocket_matches_the_python_engine() {
    let lib = library();
    let cases = cases();
    assert_eq!(cases.len(), 32);
    let mut failed = Vec::new();
    for case in &cases {
        let Some(m) = measure(case, &lib) else {
            continue;
        };
        println!(
            "{:46} moves {:5} / {:5}  same moves within {:>8}  toolpath Hausdorff {:.2e} mm  rings {:3} off the floor cut {:.1e} mm  laps {:4}",
            case.name,
            m.moves.0,
            m.moves.1,
            m.exact
                .map_or_else(|| "-".to_owned(), |d| format!("{d:.1e}")),
            m.toolpath,
            m.stepover.0,
            m.stepover.1,
            m.laps
        );
        let bound = shape_bound(lib.tools[&case.spec.tool].radius());
        let d = m.exact.unwrap_or(f64::INFINITY);
        let exact = d <= GEOM_TOL;
        if exact == OFFSET_DIFFERS.contains(&case.name.as_str())
            || m.toolpath > bound
            || m.stepover.1 > bound
        {
            failed.push(case.name.clone());
        }
    }
    // a case of OFFSET_DIFFERS that comes to agree move for move fails too: move it back to the golden rule
    assert!(failed.is_empty(), "outside the gates: {failed:?}");
}

#[test]
fn rotations_and_windings_give_one_toolpath() {
    // Pocket's start and order are canonical: the vertex order of the drawn rectangle does not matter
    let lib = library();
    let rects: Vec<Toolpath> = cases()
        .iter()
        .filter(|c| c.name.starts_with("rect-r"))
        .map(|c| pocket(&c.spec, &c.stock, &lib).expect("rect"))
        .collect();
    assert_eq!(rects.len(), 8);
    for r in &rects[1..] {
        assert_eq!(r, &rects[0]);
    }
}

#[test]
fn the_seam_closes_only_hairlines() {
    let cases = cases();
    let get = |n: &str| cases.iter().find(|c| c.name == n).expect(n);
    // the relief sits 0.5 x SEAM off the pocket: one part
    let seam = &get("seam-gap").spec;
    let relief = seam.clearance.as_ref().expect("relief");
    assert!((relief.polygons[0].outer.points[0].x - 30.0 - 0.5 * SEAM).abs() < 1e-12);
    let gap = cutting_shape(seam).expect("seam gap");
    assert_eq!(gap.polygons.len(), 1);
    let hole = cutting_shape(&get("seam-hole").spec).expect("seam hole");
    assert_eq!((hole.polygons.len(), hole.polygons[0].holes.len()), (1, 0));
    let stays = cutting_shape(&get("gap-stays").spec).expect("gap stays");
    assert_eq!(stays.polygons.len(), 2);
    // no relief: the shape as drawn, no seam
    let plain = &get("island").spec;
    assert_eq!(cutting_shape(plain).expect("island"), plain.shape);
}

#[test]
fn refusals() {
    let lib = library();
    let case = cases()
        .into_iter()
        .find(|c| c.name == "single-pass")
        .expect("single pass");
    let mut laser = lib.clone();
    laser.machine.mill = None;
    let mut spec = case.spec.clone();
    spec.tool = "nope".to_owned();
    assert!(matches!(
        pocket(&spec, &case.stock, &laser),
        Err(OpsError::Input(_))
    ));
    assert!(matches!(
        pocket(&spec, &case.stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut stock = case.stock.clone();
    stock.material = "unobtainium".to_owned();
    assert!(matches!(
        pocket(&case.spec, &stock, &lib),
        Err(OpsError::UnknownName(_))
    ));
    let mut nan = case.spec.clone();
    nan.stepover = f64::NAN;
    assert_eq!(
        pocket(&nan, &case.stock, &lib).map_err(|e| e.to_string()),
        Err("single pass: stepover nan outside 0..0.5 of the tool diameter".to_owned())
    );
    let mut bad = case.spec.clone();
    bad.shape.polygons[0].outer.points[0].x = f64::NAN;
    assert!(matches!(
        pocket(&bad, &case.stock, &lib),
        Err(OpsError::Geom(_))
    ));
}

/// The removed-material gate (ADR 0016) on every pocket case: the Python and the Rust toolpath against the
/// flat-cutter ideal surface of `removed_material`; Rust no worse than Python on every metric.
#[test]
fn removed_material_no_worse_than_python() {
    use removed_material::{Ideal, Polygon, measure, row, violations, worst_bite};
    fn rings(region: &gcodile_model::Region) -> Vec<Polygon<'_>> {
        region
            .polygons
            .iter()
            .map(|p| {
                std::iter::once(&p.outer)
                    .chain(&p.holes)
                    .map(|r| r.points.as_slice())
                    .collect()
            })
            .collect()
    }
    let lib = library();
    let mut bad = Vec::new();
    for case in cases() {
        let Ok((want, _, _)) = &case.expected else {
            continue;
        };
        let got = pocket(&case.spec, &case.stock, &lib).expect("rust toolpath");
        let tool = &lib.tools[&case.spec.tool];
        let ideal = Ideal::Pocket {
            shape: rings(&case.spec.shape),
            clearance: case.spec.clearance.as_ref().map(rings).unwrap_or_default(),
        };
        let bites = (
            worst_bite(&findings_of(want, &case, &lib)),
            worst_bite(&findings_of(&got, &case, &lib)),
        );
        match measure(&ideal, tool, case.spec.depth, want, &got, bites) {
            Ok((p, r, cell)) => {
                println!("{}", row(&case.name, cell, &p, &r));
                bad.extend(
                    violations(&p, &r)
                        .into_iter()
                        .map(|v| format!("{}: {v}", case.name)),
                );
            }
            Err(e) => println!("{:44} not judged: {e}", case.name),
        }
    }
    assert!(bad.is_empty(), "removed material got worse: {bad:#?}");
}
