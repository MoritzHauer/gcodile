//! The V-carving operations from their specs, the twins of `gcodile/vcarve.py`'s `VCarve.generate` and
//! `VEngrave.generate` (phase 5a, slices 2a and 2b; the floor clearing is in `floor`): the checks and refusals, the cap region, the
//! V-engraving's region (the closed shapes and the open lines widened to a groove), the simplified outline
//! ([`simplify_outline`]), the open-path and thin-stroke warnings, the widest place a V-engraving is refused for, and
//! the V-bit's toolpath from [`carve_lines`] and [`carve_moves`].
//!
//! The offsets and booleans come from `gcodile-geom`, and so do its ports of GEOS: `TopologyPreservingSimplifier`
//! (in [`simplify_outline`]), `MaximumInscribedCircle` (the width of a thin stroke and of the widest place) and
//! `InteriorPointArea` (where a thin stroke is named, shapely's `representative_point`).

use core::fmt;

use gcodile_geom::{
    ArcSteps, BufferStyle, Cap, GeomError, Join, area, buffer, buffer_paths, difference,
    interior_point, maximum_inscribed_circle, repair, union,
};
use gcodile_model::{
    DEPTH_RESERVE, Finding, LibraryData, MIN_BASE_FLOOR, ModelError, PathSet, Point2, Polygon2D,
    Region, Severity, Stock, Toolpath, VCarveSpec, VEngraveSpec, VProfile, format_g,
};

use crate::floor::{CarvePlan, plan_carving};

/// Segments per quarter circle of the offsets: cap contours, the V-engraving's grooves (`vcarve.py:QUAD`).
pub const QUAD: u32 = 64;
/// mm: pieces of floor thinner than twice this are rounding, not material (`vcarve.py:SPECK`).
pub const SPECK: f64 = 0.005;

/// mm: an uncut stroke shorter than this (a sharp corner's very tip) is not worth a warning (`vcarve.py:THIN_LONG`).
pub const THIN_LONG: f64 = 1.0;

/// The widest place of a region: its width (the largest inscribed circle's diameter) and the circle's centre.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Widest {
    pub width: f64,
    pub x: f64,
    pub y: f64,
}

/// Why a V-carving operation gives no toolpath.
#[derive(Debug, Clone, PartialEq)]
pub enum OpError {
    /// The design cannot be carved as given (Python's `InputError`): its finding code and the Python message.
    Input { code: String, message: String },
    /// A tool or a preset the library lacks (Python's `UnknownName`, code `INPUT`); the message is the Python one.
    UnknownName(String),
    /// The geometry backend refused the input (a non-finite coordinate).
    Geom(GeomError),
}

impl OpError {
    pub(crate) fn input(message: String) -> Self {
        Self::Input {
            code: "INPUT".to_owned(),
            message,
        }
    }
}

impl fmt::Display for OpError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Input { message, .. } => f.write_str(message),
            Self::UnknownName(msg) => f.write_str(msg),
            Self::Geom(e) => e.fmt(f),
        }
    }
}

impl std::error::Error for OpError {}

impl From<GeomError> for OpError {
    fn from(e: GeomError) -> Self {
        Self::Geom(e)
    }
}

impl From<ModelError> for OpError {
    fn from(e: ModelError) -> Self {
        match e {
            ModelError::UnknownName(msg) => Self::UnknownName(msg),
            ModelError::Input { code, message } => Self::Input { code, message },
            other => Self::input(other.to_string()),
        }
    }
}

pub(crate) fn round(quad_segs: u32) -> BufferStyle {
    BufferStyle {
        join: Join::Round,
        arc: ArcSteps::QuadSegs(quad_segs),
    }
}

/// Python's `x or default` for an optional number: `None` and 0 take the default.
pub(crate) fn or_preset(v: Option<f64>, preset: f64) -> f64 {
    v.filter(|&x| x != 0.0).unwrap_or(preset)
}

/// Where the bit's centre can be at `max_depth` without touching a wall (`vcarve.py:cap_region`).
///
/// # Errors
/// [`GeomError::NonFinite`] for a coordinate or depth that is not finite.
pub fn cap_region(
    region: &Region,
    profile: &VProfile,
    max_depth: f64,
    reference_z: f64,
) -> Result<Region, GeomError> {
    let d = profile.r0() + (max_depth + reference_z) * profile.tan();
    buffer(region, -d, &round(QUAD))
}

/// The region without pieces and slivers thinner than `2 r` (`vcarve.py:_opened`): in by `r` and out again, 16
/// segments a quarter circle. `gcodile-geom`'s offset is already one valid region, so Python's `unary_union` of its
/// parts has nothing left to do.
///
/// # Errors
/// [`GeomError::NonFinite`] for a coordinate or distance that is not finite.
pub fn opened(region: &Region, r: f64) -> Result<Region, GeomError> {
    buffer(&buffer(region, -r, &round(16))?, r, &round(16))
}

/// The strokes `VCarve._thin` measures: the parts of `region` narrower than the bit's flat tip where it enters the
/// stock (`r0 + reference_z * tan`), less specks ([`opened`] by [`SPECK`]). `None` when the tip enters with no
/// width (nothing is too narrow).
///
/// # Errors
/// [`GeomError::NonFinite`] for a coordinate that is not finite.
pub fn thin_missed(
    region: &Region,
    profile: &VProfile,
    reference_z: f64,
) -> Result<Option<Region>, GeomError> {
    let lo = profile.r0() + reference_z * profile.tan();
    if lo <= 0.0 {
        return Ok(None);
    }
    let area = repair(region)?;
    let reached = buffer(&buffer(&area, -lo, &round(16))?, lo, &round(16))?;
    Ok(Some(opened(&difference(&area, &reached)?, SPECK)?))
}

/// `shapely.maximum_inscribed_circle(polygon, tolerance)`'s radius line as its centre and length
/// (`LineString.length`), `None` where shapely gives an empty line.
fn inscribed(polygon: &Polygon2D, tolerance: Option<f64>) -> Option<(Point2, f64)> {
    let (c, r) = maximum_inscribed_circle(polygon, tolerance)?;
    let (dx, dy) = (r.x - c.x, r.y - c.y);
    Some((c, (dx * dx + dy * dy).sqrt()))
}

/// The strokes a V-carving leaves uncut, with a warning (`VCarve._thin`): narrower than the bit's flat tip where it
/// enters the stock, so its centre line never gets below the stock top. The strokes are [`thin_missed`]'s parts at
/// least [`THIN_LONG`] long (area over width, the width from `maximum_inscribed_circle` within [`SPECK`]), named at
/// their `representative_point`, the longest first (equals in the order `gcodile-geom` gives the parts). Corner tips
/// are not counted. `None` when there is no such stroke.
///
/// # Errors
/// [`GeomError::NonFinite`] for a coordinate that is not finite.
pub fn thin_strokes(
    region: &Region,
    profile: &VProfile,
    reference_z: f64,
    label: &str,
) -> Result<Option<Finding>, GeomError> {
    let lo = profile.r0() + reference_z * profile.tan();
    let Some(missed) = thin_missed(region, profile, reference_z)? else {
        return Ok(None);
    };
    let mut strokes: Vec<(f64, f64, Point2)> = Vec::new();
    for p in missed
        .polygons
        .iter()
        .filter(|p| !p.outer.points.is_empty())
    {
        let width = 2.0 * inscribed(p, Some(SPECK)).map_or(0.0, |(_, r)| r);
        let one = Region {
            polygons: vec![p.clone()],
        };
        let long = area(&one) / width.max(SPECK);
        if long >= THIN_LONG {
            let at = interior_point(core::slice::from_ref(p)).unwrap_or(p.outer.points[0]);
            strokes.push((long, width, at));
        }
    }
    if strokes.is_empty() {
        return Ok(None);
    }
    strokes.sort_by(|a, b| b.0.total_cmp(&a.0));
    let spots = strokes
        .iter()
        .take(3)
        .map(|(_, w, at)| format!("X{:.1} Y{:.1} (at most {w:.2} mm wide)", at.x, at.y))
        .collect::<Vec<_>>()
        .join(", ");
    let n = strokes.len();
    let more = if n > 3 {
        format!(" and {} more", n - 3)
    } else {
        String::new()
    };
    let (s, are, them) = if n > 1 {
        ("s", "are", "them")
    } else {
        ("", "is", "it")
    };
    #[allow(clippy::cast_precision_loss)]
    let value = n as f64;
    Ok(Some(Finding {
        level: Severity::Warning,
        text: format!(
            "{label}: {n} stroke{s} narrower than the {:.2} mm flat tip of {} {are} not cut: {spots}{more}. Draw \
             {them} wider or use a V-bit with a smaller tip.",
            2.0 * lo,
            profile.tool_id
        ),
        code: "build.vcarve.thin_skipped".to_owned(),
        value: Some(value),
    }))
}

/// The widest place of a region (`VEngrave.generate`'s refusal): the part with the longest
/// `maximum_inscribed_circle` radius at shapely's default tolerance (the first of equals), its circle's diameter and
/// centre. `None` for a region without parts.
#[must_use]
pub fn widest(region: &Region) -> Option<Widest> {
    let mut best: Option<(Point2, f64)> = None;
    for p in region
        .polygons
        .iter()
        .filter(|p| !p.outer.points.is_empty())
    {
        let Some((c, r)) = inscribed(p, None) else {
            continue;
        };
        if best.is_none_or(|(_, b)| r > b) {
            best = Some((c, r));
        }
    }
    best.map(|(c, r)| Widest {
        width: 2.0 * r,
        x: c.x,
        y: c.y,
    })
}

/// The open lines of a V-carving, left out with a warning (`vcarve.py:_open_paths`): a V-carving only carves
/// areas. `None` when there is no line with a point.
#[must_use]
pub fn open_paths(lines: &PathSet, label: &str) -> Option<Finding> {
    let starts: Vec<_> = lines.lines.iter().filter_map(|l| l.first()).collect();
    let n = starts.len();
    if n == 0 {
        return None;
    }
    let spots = starts
        .iter()
        .take(3)
        .map(|p| format!("X{:.1} Y{:.1}", p.x, p.y))
        .collect::<Vec<_>>()
        .join(", ");
    let more = if n > 3 {
        format!(" and {} more", n - 3)
    } else {
        String::new()
    };
    let (s, are, them) = if n > 1 {
        ("s", "are", "them")
    } else {
        ("", "is", "it")
    };
    #[allow(clippy::cast_precision_loss)]
    let value = n as f64;
    Some(Finding {
        level: Severity::Warning,
        text: format!(
            "{label}: {n} open path{s} cannot be V-carved and {are} left out (starting at {spots}{more}). Close \
             {them}, or V-engrave {them} with a groove width (VEngrave)."
        ),
        code: "build.vcarve.open_path".to_owned(),
        value: Some(value),
    })
}

/// The area a V-engraving carves at the stock top (`VEngrave.region`): the closed shapes, and the open lines
/// widened to `width` (round ends and joins, [`QUAD`] segments a quarter circle), as one region.
///
/// # Errors
/// [`OpError::Input`] for open lines without a groove width above 0; [`OpError::Geom`] for a coordinate that is
/// not finite.
pub fn vengrave_region(spec: &VEngraveSpec) -> Result<Region, OpError> {
    let lines: Vec<_> = spec
        .open_lines
        .lines
        .iter()
        .filter(|l| !l.is_empty())
        .cloned()
        .collect();
    if lines.is_empty() {
        return Ok(repair(&spec.region)?);
    }
    let Some(width) = spec.width.filter(|&w| w > 0.0) else {
        return Err(OpError::input(format!(
            "{}: open lines need a groove width",
            spec.label
        )));
    };
    let half = width / 2.0;
    let groove = buffer_paths(&PathSet { lines }, half, &round(QUAD), Cap::Round)?;
    let mut region = union(&spec.region, &groove)?;
    // one line's groove has no crossing node, so only two or more lines can need a new start
    if spec.region.polygons.is_empty() && spec_lines(spec).nth(1).is_some() {
        // Python's `unary_union([groove])` hands the buffer back as GEOS made it
        let own: Vec<Point2> = spec_lines(spec)
            .map(|l| buffer_paths(&PathSet { lines: vec![l] }, half, &round(QUAD), Cap::Round))
            .collect::<Result<Vec<_>, _>>()?
            .iter()
            .flat_map(|g| &g.polygons)
            .flat_map(|p| p.outer.points.iter().copied())
            .collect();
        start_at_lowest_node(&mut region, own);
    }
    Ok(region)
}

fn spec_lines(spec: &VEngraveSpec) -> impl Iterator<Item = Vec<Point2>> + '_ {
    spec.open_lines
        .lines
        .iter()
        .filter(|l| !l.is_empty())
        .cloned()
}

/// Where GEOS starts the shell of a buffer of several lines, for the V-engraving's outline simplification (it never
/// removes a ring's first two points, so the start decides which it takes): GEOS's buffer builds each connected
/// part from the lowest-leftmost node of its noded offset curves (`BufferSubgraph`), and that node, where two
/// curves cross, is the shell's first point, the shell running clockwise. `own` holds the vertices of each line's
/// own groove; a shell vertex outside them is such a crossing. A shell without a crossing keeps its start and
/// direction (a node-free curve starts at its own end, which the union does not keep).
fn start_at_lowest_node(region: &mut Region, mut own: Vec<Point2>) {
    const SAME: f64 = 1e-9;
    own.sort_by(|a, b| a.x.total_cmp(&b.x));
    let known = |q: &Point2| {
        let from = own.partition_point(|p| p.x < q.x - SAME);
        own[from..]
            .iter()
            .take_while(|p| p.x <= q.x + SAME)
            .any(|p| (p.y - q.y).abs() <= SAME)
    };
    for poly in &mut region.polygons {
        let lowest = poly
            .outer
            .points
            .iter()
            .enumerate()
            .filter(|(_, q)| !known(q))
            .min_by(|(_, a), (_, b)| a.x.total_cmp(&b.x).then(a.y.total_cmp(&b.y)))
            .map(|(i, _)| i);
        let Some(i) = lowest else { continue };
        let pts = &mut poly.outer.points;
        let n = pts.len();
        // reversed, the vertex `i` is at `n - 1 - i`
        pts.reverse();
        pts.rotate_left(n - 1 - i);
        for hole in &mut poly.holes {
            hole.points.reverse();
        }
    }
}

/// A V-carving's parameters, as `VCarve` holds them.
pub(crate) struct Carving<'a> {
    pub(crate) region: &'a Region,
    pub(crate) open_lines: Option<&'a PathSet>,
    pub(crate) tool: &'a str,
    pub(crate) max_depth: f64,
    pub(crate) reference_z: f64,
    pub(crate) stepdown: Option<f64>,
    pub(crate) feed: Option<f64>,
    pub(crate) plunge: Option<f64>,
    pub(crate) rpm: Option<u32>,
    pub(crate) label: &'a str,
    pub(crate) ridge: f64,
    pub(crate) clear_floor: bool,
    pub(crate) clearing: &'a [String],
}

pub(crate) fn tool_of<'a>(
    library: &'a LibraryData,
    id: &str,
) -> Result<&'a gcodile_model::Tool, OpError> {
    match library.tools.get(id) {
        Some(tool) => Ok(tool),
        None => Err(OpError::UnknownName(format!(
            "unknown tool '{id}' (see gcodile/data/tools/{}.toml)",
            library.machine.as_mill()?.tools
        ))),
    }
}

/// The V-bit's toolpath of a V-carving, the twin of `VCarve.generate`: the region's walls
/// down to `max_depth` along its medial axis, the cap contours at `max_depth` where the region is wider, and, with
/// `clear_floor`, its rows over the floor and passes into the corners ([`plan`] with end mills). The open
/// lines are left out with a warning, and so are the strokes narrower than the bit's flat tip ([`thin_strokes`]).
///
/// # Errors
/// [`OpError::Input`] with the Python message: clearing end mills (they need `plan`), a depth below the bit's
/// usable depth, `reference_z` outside the stock top to `max_depth`, a ridge of 0 or less, a tool that is no V-bit,
/// nothing to cut (code `build.vcarve.empty`); [`OpError::UnknownName`] for a tool or preset the library lacks;
/// [`OpError::Geom`] for a
/// coordinate that is not finite.
pub fn vcarve(
    spec: &VCarveSpec,
    stock: &Stock,
    library: &LibraryData,
) -> Result<Toolpath, OpError> {
    if !spec.clearing.is_empty() {
        return Err(OpError::input(format!(
            "{}: a V-carving with clearing end mills makes one toolpath per cutter; use plan()",
            spec.label
        )));
    }
    let plan = plan_carving(&carving_of(spec), stock, library, false)?;
    Ok(plan
        .toolpaths
        .into_iter()
        .next_back()
        .expect("the V-bit's toolpath"))
}

fn carving_of(spec: &VCarveSpec) -> Carving<'_> {
    Carving {
        region: &spec.region,
        open_lines: Some(&spec.open_lines),
        tool: &spec.tool,
        max_depth: spec.max_depth,
        reference_z: spec.reference_z,
        stepdown: spec.stepdown,
        feed: spec.feed,
        plunge: spec.plunge,
        rpm: spec.rpm,
        label: &spec.label,
        ridge: spec.ridge,
        clear_floor: spec.clear_floor,
        clearing: &spec.clearing,
    }
}

/// A V-carving with its floor clearing, the twin of `VCarve.plan`: one toolpath per cutter (the clearing end mills
/// largest first, the V-bit last), the setup sheet's notes and the floor left uncut (see [`CarvePlan`]).
///
/// # Errors
/// As [`vcarve`], and: a clearing end mill that is no flat cutter, not smaller than the one before, or listed
/// without `clear_floor`.
pub fn plan(spec: &VCarveSpec, stock: &Stock, library: &LibraryData) -> Result<CarvePlan, OpError> {
    plan_carving(&carving_of(spec), stock, library, true)
}

/// The deepest a V-engraving's tip may go (`VEngrave.depth_limit`): `max_depth`, or what the bit (less
/// `DEPTH_RESERVE`) and the stock (`MIN_BASE_FLOOR` left below) allow.
///
/// # Errors
/// [`OpError::Input`] for a `max_depth` below that limit.
pub fn vengrave_depth(
    spec: &VEngraveSpec,
    profile: &VProfile,
    thickness: f64,
) -> Result<f64, OpError> {
    let limit = (profile.usable_depth() - DEPTH_RESERVE).min(thickness - MIN_BASE_FLOOR);
    match spec.max_depth {
        None => Ok(limit),
        Some(d) if d > limit + 1e-9 => Err(OpError::input(format!(
            "{}: {} on {} mm stock may go {limit:.2} mm deep at most, not {} mm",
            spec.label,
            profile.tool_id,
            format_g(thickness),
            format_g(d)
        ))),
        Some(d) => Ok(d),
    }
}

/// The toolpath of a plain V-carving, the twin of `VEngrave.generate`: the V-bit alone carves the region
/// ([`vengrave_region`]) completely, each place as deep as it is wide, down to [`vengrave_depth`].
///
/// # Errors
/// [`OpError::Input`] with the Python message: a depth below the limit, open lines without a width, a groove no wider
/// than the flat tip, a region wider than the bit carves at its depth (named at its widest place), and the refusals
/// of [`vcarve`]; [`OpError::UnknownName`] for a tool or preset the library lacks; [`OpError::Geom`] for a coordinate that is not
/// finite.
pub fn vengrave(
    spec: &VEngraveSpec,
    stock: &Stock,
    library: &LibraryData,
) -> Result<Toolpath, OpError> {
    let profile = VProfile::from_tool(tool_of(library, &spec.tool)?)?;
    let depth = vengrave_depth(spec, &profile, stock.thickness)?;
    let region = vengrave_region(spec)?;
    if let Some(width) = spec.width
        && width <= profile.tip + 1e-9
    {
        return Err(OpError::input(format!(
            "{}: a {} mm groove is not wider than the {} mm flat tip of {}",
            spec.label,
            format_g(width),
            format_g(profile.tip),
            profile.tool_id
        )));
    }
    if area(&cap_region(&region, &profile, depth, 0.0)?) > 1e-6 {
        // a region with a cap has a part, and its inscribed circle (shapely raises where GEOS gives none)
        let Some(w) = widest(&region) else {
            return Err(OpError::input(format!(
                "{}: the region has no widest place",
                spec.label
            )));
        };
        return Err(OpError::input(format!(
            "{}: {:.2} mm wide near X{:.1} Y{:.1}; {} carves {:.2} mm wide at {depth:.2} mm. Use smaller or \
             thinner letters, a wider bit, or VCarve with a pocket for the floor",
            spec.label,
            w.width,
            w.x,
            w.y,
            profile.tool_id,
            2.0 * profile.radius_at_depth(depth)
        )));
    }
    let plan = plan_carving(
        &Carving {
            region: &region,
            open_lines: None,
            tool: &spec.tool,
            max_depth: depth,
            reference_z: 0.0,
            stepdown: spec.stepdown,
            feed: spec.feed,
            plunge: spec.plunge,
            rpm: spec.rpm,
            label: &spec.label,
            ridge: RIDGE,
            clear_floor: false,
            clearing: &[],
        },
        stock,
        library,
        false,
    )?;
    Ok(plan
        .toolpaths
        .into_iter()
        .next_back()
        .expect("the V-bit's toolpath"))
}

/// mm: highest ridge the V-bit's floor rows leave, by default (`vcarve.py:RIDGE`).
const RIDGE: f64 = 0.05;

#[cfg(test)]
mod tests {
    use gcodile_model::{
        Point2, Polygon2D, Ring2D, parse_machine_toml, parse_materials_toml, parse_tools_toml,
    };

    use super::*;

    fn library() -> LibraryData {
        let machine = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
        let (machine, _) = parse_machine_toml("shapeoko-3-xxl", machine).expect("machine");
        let (tools, _) = parse_tools_toml(include_str!("../../../../gcodile/data/tools/mill.toml"))
            .expect("tools");
        let (materials, _) = parse_materials_toml(include_str!(
            "../../../../gcodile/data/tools/materials.toml"
        ))
        .expect("materials");
        LibraryData {
            machine,
            tools,
            materials,
        }
    }

    fn square(x0: f64, y0: f64, side: f64) -> Region {
        let pts = [
            (x0, y0),
            (x0 + side, y0),
            (x0 + side, y0 + side),
            (x0, y0 + side),
        ];
        Region {
            polygons: vec![Polygon2D {
                outer: Ring2D {
                    points: pts.iter().map(|&(x, y)| Point2::new(x, y)).collect(),
                },
                holes: vec![],
            }],
        }
    }

    fn stock() -> Stock {
        serde_json::from_str(
            r#"{"size_x": 99, "size_y": 91, "thickness": 6, "material": "multiplex"}"#,
        )
        .expect("stock")
    }

    #[test]
    fn a_floor_to_clear_is_cleared_by_the_v_bit_rows() {
        let region = square(10.0, 10.0, 20.0);
        let spec: VCarveSpec = serde_json::from_value(serde_json::json!({
            "region": region, "open_lines": {"lines": []}, "tool": "v-60deg-1f", "max_depth": 2.0,
        }))
        .expect("spec");
        assert!(spec.clear_floor);
        let got = vcarve(&spec, &stock(), &library()).expect("carved");
        let plain = VCarveSpec {
            clear_floor: false,
            ..spec
        };
        let walls = vcarve(&plain, &stock(), &library()).expect("carved");
        assert!(got.moves.len() > walls.moves.len());
    }

    fn clearing(mills: &[&str], clear_floor: bool) -> VCarveSpec {
        serde_json::from_value(serde_json::json!({
            "region": square(10.0, 10.0, 20.0), "open_lines": {"lines": []}, "tool": "v-60deg-1f",
            "max_depth": 2.0, "clearing": mills, "clear_floor": clear_floor,
        }))
        .expect("spec")
    }

    #[test]
    fn clearing_end_mills_are_checked() {
        let refused = |spec: &VCarveSpec| match plan(spec, &stock(), &library()) {
            Err(OpError::Input { message, .. }) => message,
            other => panic!("{other:?}"),
        };
        let m = refused(&clearing(&["v-60deg-1f"], true));
        assert!(
            m.ends_with("v-60deg-1f is not a flat end mill and cannot clear the floor"),
            "{m}"
        );
        let m = refused(&clearing(&["flat-2mm-2f", "flat-4mm-2f"], true));
        assert!(
            m.contains("list the clearing end mills largest first"),
            "{m}"
        );
        let m = refused(&clearing(&["flat-4mm-2f"], false));
        assert!(m.ends_with("clearing end mills need clear_floor"), "{m}");
    }

    #[test]
    fn an_end_mill_clears_the_floor_before_the_v_bit() {
        let got = plan(&clearing(&["flat-4mm-2f"], true), &stock(), &library()).expect("plan");
        let tools: Vec<&str> = got.toolpaths.iter().map(|t| t.tool_id.as_str()).collect();
        assert_eq!(tools, ["flat-4mm-2f", "v-60deg-1f"]);
        assert_eq!(got.toolpaths[0].label, "V carving: floor clearing");
        assert_eq!(got.notes.len(), 1, "{:?}", got.notes);
        assert!(
            got.notes[0].contains("cleared to within 0.05 mm"),
            "{:?}",
            got.notes
        );
    }

    #[test]
    fn a_too_wide_vengraving_names_its_widest_place() {
        let region = square(10.0, 10.0, 20.0);
        let spec: VEngraveSpec = serde_json::from_value(serde_json::json!({
            "region": region, "open_lines": {"lines": []}, "tool": "v-60deg-1f",
        }))
        .expect("spec");
        // a square: GEOS's exact incircle of a convex quadrilateral
        let got = vengrave(&spec, &stock(), &library());
        assert!(
            matches!(&got, Err(OpError::Input { message, .. }) if message.contains(": 20.00 mm wide near X20.0 Y20.0; ")),
            "{got:?}"
        );
    }

    #[test]
    fn one_open_path_is_named_in_the_singular() {
        let lines = PathSet {
            lines: vec![vec![Point2::new(1.25, -0.05), Point2::new(3.0, 4.0)]],
        };
        let f = open_paths(&lines, "V carving").expect("a warning");
        assert_eq!(
            f.text,
            "V carving: 1 open path cannot be V-carved and is left out (starting at X1.2 Y-0.1). Close it, or \
             V-engrave it with a groove width (VEngrave)."
        );
        assert_eq!(f.value, Some(1.0));
        assert!(
            open_paths(
                &PathSet {
                    lines: vec![vec![]]
                },
                "V carving"
            )
            .is_none()
        );
    }
}
