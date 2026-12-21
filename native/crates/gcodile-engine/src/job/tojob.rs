//! The job document as a `JobSpec` of the Rust core, or the reasons it cannot be made (`package.to_job`, the same
//! checks in the same order, with the same sentences). The shapes are judged with `gcodile-geom`.
//!
//! Not run by the Rust engine: `drill` (refused as `job.op.unsupported`) and the laser kinds, as protocol-v3.md says.

use std::collections::HashMap;

use gcodile_geom::{GeomError, area};
use gcodile_model::{
    CutDirection, JobSpec, OperationSpec, PathSet, PocketSpec, Point2, Polygon2D, ProfileSide,
    ProfileSpec, Region, Stock, TabsSpec, Tool, ToolType, TraceSpec, VCarveSpec, VProfile,
    format_g,
};

use super::doc::{JobDoc, OpData, Problem};
use super::geo::{
    STYLE, around_lines, grow, is_empty, page_covers, polygon, polygon_area, polygon_distance,
    rect, region, ring_length, sym_diff, usable,
};
use super::segments::Point;
use crate::data::{Data, DataError, Loaded};

/// mm into the spoilboard on through cuts (CLAUDE.md: slightly too deep beats not through).
pub const OVERCUT: f64 = 0.8;
const TAB_WIDTH: f64 = 6.0;
const TAB_HEIGHT: f64 = 1.5;
pub const ZERO: &str = "X0 Y0 on the front-left corner of the board (the bottom-left corner of the Inkscape page), \
                        Z0 on the top of the board";

/// What `to_job` made.
pub struct Made {
    pub spec: JobSpec,
    pub loaded: Loaded,
    /// The drawn outlines of the cut-outs, for the parts SVG (`Job.parts`).
    pub parts: Vec<Polygon2D>,
    /// The labels of the V-carvings, to read a finding's label from its text (`package._labelled`).
    pub carved: Vec<String>,
}

fn kind_name(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "cut_out" => "Cut out",
        "cut_hole" => "Cut hole",
        "pocket" => "Pocket",
        "engrave" => "Engrave along the line",
        _ => return None,
    })
}

fn geom_problem(e: &GeomError, label: &str, i: usize) -> Problem {
    Problem::new(e.to_string(), label, "job.input", Some(i))
}

/// Python's `round()` (ties to even) of a non-negative number.
fn py_round(x: f64) -> i64 {
    x.round_ties_even() as i64
}

fn tabs_of(ring: &[Point]) -> TabsSpec {
    let count = py_round(ring_length(ring) / 60.0).clamp(2, 6);
    TabsSpec {
        count: u32::try_from(count).unwrap_or(2),
        width: TAB_WIDTH,
        height: TAB_HEIGHT,
    }
}

/// Whether the material the cutter cannot reach is more than sharp corners leave (`package._uncut`).
fn uncut(left: &Region, r: f64) -> Result<bool, GeomError> {
    for p in &left.polygons {
        if polygon_area(p) <= 1e-6 {
            continue;
        }
        if !is_empty(&grow(&region(p), -0.5 * r)?) || polygon_area(p) > 3.0 * r * r {
            return Ok(true);
        }
    }
    Ok(false)
}

fn narrow(shape: &Polygon2D, r: f64, hole: bool) -> Result<String, GeomError> {
    let reg = region(shape);
    let reach = grow(&grow(&reg, -r)?, r)?;
    let what = if hole { "hole" } else { "pocket" };
    if is_empty(&reach) {
        return Ok(format!(
            "The {what} is narrower than the cutter ({} mm). Make it wider or pick a smaller cutter.",
            format_g(2.0 * r)
        ));
    }
    if uncut(&gcodile_geom::difference(&reg, &reach)?, r)? {
        return Ok(format!(
            "Part of the {what} is narrower than the cutter ({} mm) and would stay uncut. Make it wider or pick a \
             smaller cutter.",
            format_g(2.0 * r)
        ));
    }
    Ok(String::new())
}

fn closed_gap(shape: &Polygon2D, r: f64) -> Result<String, GeomError> {
    let solid = region(&Polygon2D {
        outer: shape.outer.clone(),
        holes: Vec::new(),
    });
    let closed = grow(&grow(&solid, r)?, -r)?;
    if uncut(&gcodile_geom::difference(&closed, &solid)?, r)? {
        return Ok(format!(
            "A notch or gap in the outline is narrower than the cutter ({} mm): the cutter cannot get in. Make it \
             wider or pick a smaller cutter.",
            format_g(2.0 * r)
        ));
    }
    Ok(String::new())
}

struct Ctx<'a> {
    loaded: &'a Loaded,
    preset: String,
    tools: HashMap<String, Tool>,
    problems: Vec<Problem>,
}

impl Ctx<'_> {
    /// The flat cutter `cid` with its preset for the board, or `None` with the reason added to the problems.
    fn tool_of(&mut self, cid: &str, label: &str, i: usize) -> Option<Tool> {
        if !self.tools.contains_key(cid) {
            let Some(tool) = self.loaded.library.tools.get(cid) else {
                let lib = self
                    .loaded
                    .library
                    .machine
                    .as_mill()
                    .map(|m| m.tools.clone())
                    .unwrap_or_default();
                self.problems.push(Problem::new(
                    format!("unknown tool '{cid}' (see gcodile/data/tools/{lib}.toml)"),
                    label,
                    "job.cutter.unknown",
                    Some(i),
                ));
                return None;
            };
            if let Err(e) = tool.preset(&self.preset) {
                self.problems.push(Problem::new(
                    e.to_string(),
                    label,
                    "job.cutter.unknown",
                    Some(i),
                ));
                return None;
            }
            self.tools.insert(cid.to_owned(), tool.clone());
        }
        self.tools.get(cid).cloned()
    }
}

/// `to_job`: the spec and what the job's files are made of, or the problems.
///
/// # Errors
/// The problems, each with the index (into the read operations) of the operation it is about; or a data error for an
/// unknown machine or a broken profile.
pub fn to_job(doc: &JobDoc, data: &Data) -> Result<Result<Made, Vec<Problem>>, DataError> {
    let [w, h, t] = doc.stock;
    if w <= 0.0 || h <= 0.0 {
        return Ok(Err(vec![
            Problem::new(
                "The page has no size. Set the page size in mm (File > Document Properties).",
                "",
                "job.stock.size",
                None,
            )
            .neutral("The stock has no size: its width and height must be above 0 mm."),
        ]));
    }
    if t <= 0.0 {
        return Ok(Err(vec![Problem::new(
            "Enter the material thickness in mm (measure the board).",
            "",
            "job.stock.thickness",
            None,
        )]));
    }
    let loaded = data.load(&doc.machine)?;
    let stock = Stock {
        size_x: w,
        size_y: h,
        thickness: t,
        material: "wood".to_owned(),
        origin: [0.0, 0.0],
    };
    let preset = stock.resolve_preset(&loaded.library.materials).to_owned();
    let v3 = doc.version == 3;
    let mut cx = Ctx {
        loaded: &loaded,
        preset,
        tools: HashMap::new(),
        problems: Vec::new(),
    };
    let cutter = doc.cutter.clone();
    if !v3 || !cutter.is_empty() {
        // v3: the job's cutter may be left out when every operation names its own
        let mut probe = Vec::new();
        std::mem::swap(&mut probe, &mut cx.problems);
        let got = cx.tool_of(&cutter, "", 0);
        if got.is_none() {
            let mut p = std::mem::take(&mut cx.problems);
            // the first problem of a failed job cutter stands alone: no operation, no label
            let mut first = p.remove(0);
            first.op = None;
            first.code = "job.cutter.unknown".to_owned();
            return Ok(Err(vec![first]));
        }
        cx.problems = probe;
    }
    let page = rect(w, h);
    let through = t + OVERCUT;
    if doc.ops.is_empty() {
        return Ok(Err(vec![
            Problem::new(
                "Nothing is set to be machined. Select shapes and use Extensions > G-Codile > 1 Set machining for \
                 selection.",
                "",
                "job.empty",
                None,
            )
            .neutral("Nothing is set to be machined: the job has no operations."),
        ]));
    }

    let mut engrave: Vec<OperationSpec> = Vec::new();
    let mut pockets: Vec<OperationSpec> = Vec::new();
    let mut holes: Vec<(OperationSpec, Polygon2D, String, String)> = Vec::new();
    let mut outs: Vec<(OperationSpec, Polygon2D, String, usize, String)> = Vec::new();
    let mut carves: Vec<(OperationSpec, String)> = Vec::new();
    let mut carved: Vec<String> = Vec::new();
    for (i, op) in doc.ops.iter().enumerate() {
        let label = op.label.as_str();
        let kind = op.kind.as_str();
        let what = match kind {
            "vcarve" if doc.version >= 2 => "V-carve",
            k => match kind_name(k) {
                Some(n) => n,
                None => {
                    if v3
                        && (matches!(k, "laser_cut" | "laser_engrave" | "drill")
                            || kind_known_elsewhere(k))
                    {
                        cx.problems.push(Problem::new(
                            format!("This engine cannot run '{k}' in a job."),
                            label,
                            "job.op.unsupported",
                            Some(i),
                        ));
                    } else {
                        cx.problems.push(Problem::new(
                            format!("Unknown machining '{k}'."),
                            label,
                            "job.op.unknown",
                            Some(i),
                        ));
                    }
                    continue;
                }
            },
        };
        let own = if v3 {
            op.cutter
                .clone()
                .filter(|c| !c.is_empty())
                .unwrap_or_else(|| cutter.clone())
        } else {
            cutter.clone()
        };
        let Some(tool) = cx.tool_of(&own, label, i) else {
            continue;
        };
        let r = tool.radius();
        if kind == "vcarve" {
            if let Some((spec, lbl)) = vcarve(&mut cx, op, &own, &page, t, i) {
                carved.push(lbl.clone());
                carves.push((spec, own.clone()));
            }
            continue;
        }
        if kind == "engrave" {
            let lines: Vec<Vec<Point>> =
                op.lines.iter().filter(|l| l.len() >= 2).cloned().collect();
            let depth = op.depth.unwrap_or(0.0);
            if lines.is_empty() {
                cx.problems.push(Problem::new(
                    "This line has no length.",
                    label,
                    "job.line.empty",
                    Some(i),
                ));
            } else if depth <= 0.0 {
                cx.problems.push(Problem::new(
                    "Engrave needs a depth above 0 mm.",
                    label,
                    "job.depth.missing",
                    Some(i),
                ));
            } else if depth >= t {
                cx.problems.push(Problem::new(
                    format!(
                        "Engrave depth {} mm is as deep as the material ({} mm) or deeper. Use Cut out or Cut hole to \
                         cut through.",
                        format_g(depth),
                        format_g(t)
                    ),
                    label,
                    "job.depth.too_deep",
                    Some(i),
                ));
            } else {
                match around_lines(&lines, r) {
                    Ok(reach) if page_covers(&page, &reach) => {
                        engrave.push(OperationSpec::Trace(TraceSpec {
                            lines: PathSet {
                                lines: lines.iter().map(|l| l.iter().map(|p| Point2::new(p[0], p[1])).collect()).collect(),
                            },
                            tool: own.clone(),
                            depth,
                            stepdown: None,
                            feed: None,
                            plunge: None,
                            rpm: None,
                            label: label.to_owned(),
                        }));
                    }
                    Ok(_) => cx.problems.push(
                        Problem::new(
                            format!(
                                "The line runs off the page, or the cutter would. Keep it at least {} mm inside the page.",
                                format_g(r)
                            ),
                            label,
                            "job.region.off_stock",
                            Some(i),
                        )
                        .neutral(format!(
                            "The line runs off the stock, or the cutter would. Keep it at least {} mm inside the stock.",
                            format_g(r)
                        )),
                    ),
                    Err(e) => cx.problems.push(geom_problem(&e, label, i)),
                }
            }
            continue;
        }
        if op.open {
            cx.problems.push(
                Problem::new(
                    format!(
                        "{what} needs a closed shape, but this one is open. Close it (Path > Join or draw it closed), \
                         or use Engrave along the line."
                    ),
                    label,
                    "job.region.open",
                    Some(i),
                )
                .neutral(format!("{what} needs a closed shape, but this one is open. Close it, or engrave along the line instead.")),
            );
            continue;
        }
        let shape = polygon(&op.outer, &op.holes);
        if !usable(&shape) {
            cx.problems.push(
                Problem::new(
                    "The shape crosses itself or its parts overlap. Redraw it so the outline never crosses itself \
                     (Path > Union can help).",
                    label,
                    "job.region.invalid",
                    Some(i),
                )
                .neutral("The shape crosses itself or its parts overlap. Redraw it so the outline never crosses itself."),
            );
            continue;
        }
        let covered = |p: &Polygon2D| page_covers(&page, &region(p));
        if kind == "pocket" {
            let depth = op.depth.unwrap_or(0.0);
            if depth <= 0.0 {
                cx.problems.push(Problem::new(
                    "Pocket needs a depth above 0 mm.",
                    label,
                    "job.depth.missing",
                    Some(i),
                ));
            } else if depth >= t {
                cx.problems.push(Problem::new(
                    format!(
                        "Pocket depth {} mm is as deep as the material ({} mm) or deeper. Use Cut hole to go through, \
                         or make the pocket shallower.",
                        format_g(depth),
                        format_g(t)
                    ),
                    label,
                    "job.depth.too_deep",
                    Some(i),
                ));
            } else if !covered(&shape) {
                cx.problems.push(
                    Problem::new(
                        "The pocket lies partly outside the page. Move it onto the page.",
                        label,
                        "job.region.off_stock",
                        Some(i),
                    )
                    .neutral("The pocket lies partly outside the stock."),
                );
            } else {
                match narrow(&shape, r, false) {
                    Ok(p) if p.is_empty() => pockets.push(OperationSpec::Pocket(PocketSpec {
                        shape: region(&shape),
                        tool: own.clone(),
                        depth,
                        stepover: 0.4,
                        stepdown: None,
                        feed: None,
                        plunge: None,
                        rpm: None,
                        ramp_length: 10.0,
                        label: label.to_owned(),
                        link_clearance: 0.2,
                        open_edges: true,
                        clearance: None,
                    })),
                    Ok(p) => cx
                        .problems
                        .push(Problem::new(p, label, "job.region.narrow", Some(i))),
                    Err(e) => cx.problems.push(geom_problem(&e, label, i)),
                }
            }
            continue;
        }
        let side = if kind == "cut_out" {
            ProfileSide::Outside
        } else {
            ProfileSide::Inside
        };
        if kind == "cut_out" {
            match grow(&region(&shape), r) {
                Ok(reach) if page_covers(&page, &reach) => {}
                Ok(_) => {
                    cx.problems.push(
                        Problem::new(
                            format!(
                                "The cutter would leave the page. Leave at least {} mm between the shape and the page \
                                 edge (more for clamps), or make the page bigger.",
                                format_g(r)
                            ),
                            label,
                            "job.region.off_stock",
                            Some(i),
                        )
                        .neutral(format!(
                            "The cutter would leave the stock. Leave at least {} mm between the shape and the stock \
                             edge (more for clamps), or make the stock bigger.",
                            format_g(r)
                        )),
                    );
                    continue;
                }
                Err(e) => {
                    cx.problems.push(geom_problem(&e, label, i));
                    continue;
                }
            }
        }
        if kind == "cut_hole" && !covered(&shape) {
            cx.problems.push(
                Problem::new(
                    "The hole lies partly outside the page. Move it onto the page.",
                    label,
                    "job.region.off_stock",
                    Some(i),
                )
                .neutral("The hole lies partly outside the stock."),
            );
            continue;
        }
        let lane = grow(
            &region(&shape),
            if side == ProfileSide::Outside { r } else { -r },
        );
        match lane {
            Ok(l) if l.polygons.len() == 1 => {}
            Ok(_) => {
                cx.problems.push(Problem::new(
                    format!(
                        "The hole is narrower than the cutter ({} mm). Make it bigger or pick a smaller cutter.",
                        format_g(tool.diameter)
                    ),
                    label,
                    "job.region.narrow",
                    Some(i),
                ));
                continue;
            }
            Err(e) => {
                cx.problems.push(geom_problem(&e, label, i));
                continue;
            }
        }
        let gap = if side == ProfileSide::Outside {
            closed_gap(&shape, r)
        } else {
            narrow(&shape, r, true)
        };
        match gap {
            Ok(p) if !p.is_empty() => {
                cx.problems.push(Problem::new(
                    p,
                    label,
                    if side == ProfileSide::Outside {
                        "job.region.gap"
                    } else {
                        "job.region.narrow"
                    },
                    Some(i),
                ));
                continue;
            }
            Err(e) => {
                cx.problems.push(geom_problem(&e, label, i));
                continue;
            }
            Ok(_) => {}
        }
        let exterior = Polygon2D {
            outer: shape.outer.clone(),
            holes: Vec::new(),
        };
        let profile = |poly: &Polygon2D, ring: &[Point], side: ProfileSide, label: &str| {
            OperationSpec::Profile(ProfileSpec {
                shape: poly.clone(),
                tool: own.clone(),
                depth: through,
                side,
                direction: CutDirection::Climb,
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                tabs: if doc.tabs { Some(tabs_of(ring)) } else { None },
                ramp_length: 10.0,
                label: label.to_owned(),
            })
        };
        let spec = profile(&exterior, &op.outer, side, label);
        if kind == "cut_out" {
            outs.push((spec, exterior.clone(), own.clone(), i, label.to_owned()));
        } else {
            holes.push((spec, exterior.clone(), own.clone(), label.to_owned()));
        }
        // holes drawn inside a cut-out's own outline are cut as holes too: the cutter cannot reach them otherwise
        for (k, ring) in op.holes.iter().enumerate() {
            let inner = polygon(ring, &[]);
            match grow(&region(&inner), -r) {
                Ok(g) if is_empty(&g) => cx.problems.push(Problem::new(
                    format!(
                        "A hole in this shape is narrower than the cutter ({} mm).",
                        format_g(tool.diameter)
                    ),
                    label,
                    "job.region.narrow",
                    Some(i),
                )),
                Ok(_) if kind == "cut_out" => {
                    let l = format!("{label} hole {}", k + 1);
                    holes.push((
                        profile(&inner, ring, ProfileSide::Inside, &l),
                        inner.clone(),
                        own.clone(),
                        l,
                    ));
                }
                Ok(_) => {}
                Err(e) => cx.problems.push(geom_problem(&e, label, i)),
            }
        }
    }
    // the cut-outs: closer together than the cutter is wide
    let diameters: HashMap<&str, f64> = cx
        .tools
        .iter()
        .map(|(k, v)| (k.as_str(), v.diameter))
        .collect();
    for (a, ap) in outs.iter().enumerate() {
        for bp in &outs[a + 1..] {
            let gap = polygon_distance(&ap.1, &bp.1);
            let d = diameters[ap.2.as_str()].max(diameters[bp.2.as_str()]);
            if gap < d {
                cx.problems.push(Problem::new(
                    format!(
                        "Only {gap:.1} mm between '{}' and '{}': the cutter ({} mm) needs more. Move them further apart.",
                        ap.4,
                        bp.4,
                        format_g(d)
                    ),
                    &ap.4,
                    "job.region.too_close",
                    Some(ap.3),
                ));
            }
        }
    }
    if !cx.problems.is_empty() {
        return Ok(Err(cx.problems));
    }
    // cut free last: the part stays held while it is worked. A V-carving's floor clearing goes into the cutter's
    // file before the cut-outs; each V-bit gets a file of its own after it, the V-bits in library order.
    let order = &loaded.tool_order;
    let rank = |c: &str| order.iter().position(|o| o == c).unwrap_or(usize::MAX);
    carves.sort_by_key(|(spec, _)| match spec {
        OperationSpec::Vcarve(v) => rank(&v.tool),
        _ => 0,
    });
    let mut operations: Vec<OperationSpec> = Vec::new();
    operations.extend(engrave);
    operations.extend(pockets);
    operations.extend(carves.iter().map(|(s, _)| s.clone()));
    operations.extend(holes.iter().map(|h| h.0.clone()));
    operations.extend(outs.iter().map(|o| o.0.clone()));
    let flats = flat_order(&operations);
    let mut tool_order: Vec<String> = Vec::new();
    if !carves.is_empty() || flats.len() > 1 {
        tool_order.extend(flats);
        for (spec, _) in &carves {
            if let OperationSpec::Vcarve(v) = spec
                && !tool_order.contains(&v.tool)
            {
                tool_order.push(v.tool.clone());
            }
        }
    }
    let mut notes = vec![format!(
        "Through cuts go {} mm into the spoilboard.",
        format_g(OVERCUT)
    )];
    if doc.tabs && (!outs.is_empty() || !holes.is_empty()) {
        notes.push("Holding tabs keep the parts in the board. Cut them with a knife or saw and sand them flush.".to_owned());
    }
    let spec = JobSpec {
        name: doc.name.clone(),
        machine_id: doc.machine.clone(),
        stock,
        operations,
        notes,
        air_frame: doc.air_frame,
        arcs: false,
        tool_order,
    };
    let parts = outs.iter().map(|o| o.1.clone()).collect();
    Ok(Ok(Made {
        spec,
        loaded,
        parts,
        carved,
    }))
}

/// A kind some other engine or a plugin registers (`opkinds.kinds()` in Python): only `drill` is one this
/// engine knows by name.
fn kind_known_elsewhere(kind: &str) -> bool {
    kind == "drill"
}

/// The flat cutters' files in the order to run them: the cutter whose last operation comes latest runs last
/// (`package._flat_order`).
fn flat_order(ops: &[OperationSpec]) -> Vec<String> {
    let mut last: Vec<(String, usize)> = Vec::new();
    for (n, op) in ops.iter().enumerate() {
        let cutters: Vec<&str> = match op {
            OperationSpec::Vcarve(v) => v.clearing.iter().map(String::as_str).collect(),
            OperationSpec::Profile(s) => vec![s.tool.as_str()],
            OperationSpec::Pocket(s) => vec![s.tool.as_str()],
            OperationSpec::Trace(s) => vec![s.tool.as_str()],
            OperationSpec::Vengrave(s) => vec![s.tool.as_str()],
        };
        for c in cutters {
            match last.iter_mut().find(|(k, _)| k == c) {
                Some(e) => e.1 = n,
                None => last.push((c.to_owned(), n)),
            }
        }
    }
    last.sort_by_key(|(_, n)| *n);
    last.into_iter().map(|(c, _)| c).collect()
}

/// The V-carving of a version 2 operation, or `None` with the reason added to the problems (`package._vcarve`).
fn vcarve(
    cx: &mut Ctx<'_>,
    op: &OpData,
    cutter: &str,
    page: &Polygon2D,
    t: f64,
    i: usize,
) -> Option<(OperationSpec, String)> {
    let label = op.label.as_str();
    if op.open {
        cx.problems.push(
            Problem::new(
                "V-carve needs a closed shape, but this one is open. Close it (Path > Join or draw it closed), or use \
                 Engrave along the line.",
                label,
                "job.region.open",
                Some(i),
            )
            .neutral("V-carve needs a closed shape, but this one is open. Close it, or engrave along the line instead."),
        );
        return None;
    }
    let bit = op.bit.as_str();
    let tool = cx
        .loaded
        .library
        .tools
        .get(bit)
        .filter(|t| t.tool_type == ToolType::Vbit);
    let Some(tool) = tool else {
        cx.problems.push(
            Problem::new(
                format!("V-carve needs a V-bit of the cutter library; '{bit}' is none. Set the machining again and pick a V-bit."),
                label,
                "job.vcarve.bit",
                Some(i),
            )
            .neutral(format!("V-carve needs a V-bit of the cutter library; '{bit}' is none.")),
        );
        return None;
    };
    let depth = op.depth.unwrap_or(0.0);
    let usable_depth = match VProfile::from_tool(tool) {
        Ok(p) => p.usable_depth(),
        Err(e) => {
            cx.problems
                .push(Problem::new(e.to_string(), label, "job.input", Some(i)));
            return None;
        }
    };
    let mut reg = Region {
        polygons: Vec::new(),
    };
    let mut crossing = false;
    for ring in &op.rings {
        if ring.len() < 3 {
            continue;
        }
        let p = polygon(ring, &[]);
        if !gcodile_geom::is_valid(&p) {
            crossing = true;
            break;
        }
        match sym_diff(&reg, &region(&p)) {
            Ok(r) => reg = r,
            Err(e) => {
                cx.problems.push(geom_problem(&e, label, i));
                return None;
            }
        }
    }
    if depth <= 0.0 {
        cx.problems.push(Problem::new(
            "V-carve needs a depth above 0 mm.",
            label,
            "job.depth.missing",
            Some(i),
        ));
    } else if depth >= t {
        cx.problems.push(Problem::new(
            format!(
                "V-carve depth {} mm is as deep as the material ({} mm) or deeper. Make it shallower.",
                format_g(depth),
                format_g(t)
            ),
            label,
            "job.depth.too_deep",
            Some(i),
        ));
    } else if depth > usable_depth + 1e-9 {
        cx.problems.push(Problem::new(
            format!(
                "V-carve depth {} mm is deeper than {bit} cuts ({usable_depth:.2} mm at most). Make it shallower or \
                 pick a V-bit that cuts deeper.",
                format_g(depth)
            ),
            label,
            "job.depth.vbit",
            Some(i),
        ));
    } else if crossing || area(&reg) <= 0.0 {
        cx.problems.push(
            Problem::new(
                "The shape crosses itself or has no area. Redraw it so no outline crosses itself (Path > Union can help).",
                label,
                "job.region.invalid",
                Some(i),
            )
            .neutral("The shape crosses itself or has no area. Redraw it so no outline crosses itself."),
        );
    } else if !page_covers(page, &reg) {
        cx.problems.push(
            Problem::new(
                "The V-carving lies partly outside the page. Move it onto the page.",
                label,
                "job.region.off_stock",
                Some(i),
            )
            .neutral("The V-carving lies partly outside the stock."),
        );
    } else {
        let spec = VCarveSpec {
            region: reg,
            open_lines: PathSet { lines: Vec::new() },
            tool: bit.to_owned(),
            max_depth: depth,
            reference_z: 0.0,
            stepdown: None,
            feed: None,
            plunge: None,
            rpm: None,
            label: label.to_owned(),
            clearing: if op.clear {
                vec![cutter.to_owned()]
            } else {
                Vec::new()
            },
            ridge: 0.05,
            clear_floor: op.clear,
        };
        return Some((OperationSpec::Vcarve(spec), label.to_owned()));
    }
    None
}

#[allow(dead_code)]
const _STYLE: gcodile_geom::BufferStyle = STYLE;
