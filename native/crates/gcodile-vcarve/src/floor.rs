//! The floor clearing of a V-carving, the native twin of `VCarve.plan` in `gcodile/vcarve.py` (phase 5a, V-carve
//! sub-slice 3): flat end mills clear the floor at `max_depth`, largest first, each only where it fits and the ones
//! before could not reach (`_mill`, a [`pocket`]); then the V-bit cuts its walls and cap contour, its rows over the
//! floor no end mill reached (`_floor_rows`) and its passes into the inside corners the flat tip misses
//! (`_corners`). The floor left uncut is measured on the moves (`reached`, `floor_swept`).
//!
//! Python gets its areas from GEOS; this builds them on `gcodile-geom`, so the rows and rings can differ from
//! GEOS's by what the two offsets differ by (`tests/plan_parity.rs`).

use std::cell::{OnceCell, RefCell};
use std::collections::BTreeMap;

use gcodile_geom::{
    Cap, area, buffer, buffer_paths, difference, interior_point, intersection, union,
};
use gcodile_model::numeric::Hypot;
use gcodile_model::{
    CutDirection, Finding, LibraryData, Move, PathSet, PocketSpec, Point2, Polygon2D, Region,
    Stock, Toolpath, VProfile, format_g,
};

use crate::carve::{SIMPLIFY, carve_lines};
use crate::op::{
    Carving, OpError, QUAD, SPECK, cap_region, open_paths, opened, or_preset, round, thin_strokes,
    tool_of,
};
use crate::outline::simplify_outline;
use crate::passes::{
    NEAR, Poly, Pt, Rings, boundary_lines, cut_chains, cut_rows, hatch, ladder, line_merge,
    polylines, serpentine,
};
use crate::simplify;
use crate::walk::{Cutting, cut_in_levels};

/// mm the clearing end mills keep from the V-bit's wall at the floor (`vcarve.py:WALL_GAP`).
const WALL_GAP: f64 = 0.01;
/// mm: floor material higher than this above the floor counts as uncut (`vcarve.py:UNCUT`).
pub const UNCUT: f64 = 0.05;
/// mm of depth between two passes that rise toward an inside corner (`vcarve.py:LADDER`).
const LADDER: f64 = 0.01;
/// Segments per quarter circle of `reached` (`vcarve.py:REACH_QUAD`).
const REACH_QUAD: u32 = 16;

/// A V-carving with its floor clearing (`CarvePlan`): one toolpath per cutter in cutting order (end mills largest
/// first, the V-bit last), notes for the setup sheet, the floor left more than [`UNCUT`] mm high, and the floor
/// the V-bit's flat tip cannot reach at all (left out of `uncut`).
#[derive(Debug, Clone, PartialEq)]
pub struct CarvePlan {
    pub toolpaths: Vec<Toolpath>,
    pub notes: Vec<String>,
    pub uncut: Region,
    pub unreachable: Region,
}

fn arc(quad: f64) -> f64 {
    1.0 - (core::f64::consts::PI / (4.0 * quad)).cos()
}

fn is_empty(r: &Region) -> bool {
    r.polygons.is_empty()
}

fn ring_paths(lines: Vec<Poly>) -> PathSet {
    PathSet {
        lines: lines
            .into_iter()
            .map(|l| l.into_iter().map(|p| Point2::new(p[0], p[1])).collect())
            .collect(),
    }
}

/// The area within `d` of the region's rings (`region.boundary.buffer(d)`).
fn boundary_buffer(region: &Region, d: f64, quad: u32) -> Result<Region, OpError> {
    Ok(buffer_paths(
        &ring_paths(boundary_lines(region)),
        d,
        &round(quad),
        Cap::Round,
    )?)
}

/// `vcarve.py:floor_swept`: where a flat cutter of `radius` has reached the floor at `depth` (positive).
fn floor_swept(moves: &[Move], depth: f64, radius: f64) -> Result<Region, OpError> {
    let mut lines: Vec<Poly> = Vec::new();
    let mut dots: Vec<Poly> = Vec::new();
    for w in moves.windows(2) {
        let (a, b) = (w[0], w[1]);
        if b.feed.is_some() && a.z.max(b.z) <= -depth + 1e-4 {
            if (b.x - a.x).hypot_exact(b.y - a.y) > 1e-9 {
                lines.push(vec![[a.x, a.y], [b.x, b.y]]);
            } else {
                dots.push(vec![[b.x, b.y]]);
            }
        }
    }
    let mut out = Region { polygons: vec![] };
    for set in [lines, dots] {
        if !set.is_empty() {
            let g = buffer_paths(&ring_paths(set), radius, &round(16), Cap::Round)?;
            out = union(&out, &g)?;
        }
    }
    Ok(out)
}

/// `vcarve.py:reached`: where the feed moves of a cutter cut down to height `z` or lower. The cutter is `r0` wide
/// at its tip and widens by `tan` per mm above it (0 for a flat end mill).
fn reached(moves: &[Move], z: f64, r0: f64, tan: f64) -> Result<Region, OpError> {
    let mut groups: BTreeMap<i64, Vec<(Pt, Pt)>> = BTreeMap::new();
    for w in moves.windows(2) {
        let (a, b) = (w[0], w[1]);
        if b.feed.is_none() || a.z.min(b.z) > z + 1e-9 {
            continue;
        }
        let (mut p, mut q) = ([a.x, a.y, a.z], [b.x, b.y, b.z]);
        if p[2].max(q[2]) > z + 1e-9 {
            let u = (z - p[2]) / (q[2] - p[2]);
            let cut = [
                p[0] + u * (q[0] - p[0]),
                p[1] + u * (q[1] - p[1]),
                p[2] + u * (q[2] - p[2]),
            ];
            if p[2] > z {
                p = cut;
            } else {
                q = cut;
            }
        }
        let n = ((q[2] - p[2]).abs() / LADDER).ceil().max(1.0) as usize;
        for k in 0..n {
            let lerp = |i: usize| -> [f64; 3] {
                let (i, n) = (i as f64, n as f64);
                [
                    p[0] + (q[0] - p[0]) * i / n,
                    p[1] + (q[1] - p[1]) * i / n,
                    p[2] + (q[2] - p[2]) * i / n,
                ]
            };
            let (a3, b3) = (lerp(k), lerp(k + 1));
            let r = ((r0 + (z - a3[2].max(b3[2])) * tan) * 1e5).floor();
            let (s, e) = ([a3[0], a3[1]], [b3[0], b3[1]]);
            let seg = if s <= e { (s, e) } else { (e, s) };
            groups.entry(r as i64).or_default().push(seg);
        }
    }
    let mut out = Region { polygons: vec![] };
    for (r, mut segs) in groups {
        let r = r as f64 / 1e5;
        segs.sort_by(|x, y| {
            x.0[0]
                .total_cmp(&y.0[0])
                .then(x.0[1].total_cmp(&y.0[1]))
                .then(x.1[0].total_cmp(&y.1[0]))
                .then(x.1[1].total_cmp(&y.1[1]))
        });
        segs.dedup();
        let mut lines: Vec<Poly> = Vec::new();
        let mut dots: Vec<Poly> = Vec::new();
        for (s, e) in segs {
            if (s[0] - e[0]).hypot_exact(s[1] - e[1]) > 1e-9 {
                lines.push(vec![s, e]);
            } else {
                dots.push(vec![s]);
            }
        }
        for set in [line_merge(&lines), dots] {
            if !set.is_empty() {
                let g = buffer_paths(&ring_paths(set), r, &round(REACH_QUAD), Cap::Round)?;
                out = union(&out, &g)?;
            }
        }
    }
    Ok(out)
}

fn rings_of(region: &Region) -> Rings {
    Rings::new(region)
}

/// `Pocket(...)` for one end mill: the floor it fits into that is still uncut, at the V-carving's depth.
fn mill_path(
    c: &Carving<'_>,
    profile: &VProfile,
    mill: &gcodile_model::Tool,
    swept: &Region,
    stock: &Stock,
    library: &LibraryData,
) -> Result<Option<Toolpath>, OpError> {
    let r = mill.radius();
    let inset = (c.max_depth + c.reference_z) * profile.tan();
    let room = buffer(
        c.region,
        -(inset + WALL_GAP + 2.0 * r * arc(16.0) + inset * arc(f64::from(QUAD))),
        &round(QUAD),
    )?;
    let left = opened(&difference(&room, swept)?, SPECK)?;
    let centres = intersection(
        &buffer(&room, -r, &round(16))?,
        &buffer(&left, r, &round(16))?,
    )?;
    if area(&centres) < 1e-6 {
        return Ok(None);
    }
    let cleared = intersection(&buffer(&centres, r, &round(16))?, &room)?;
    let polygons: Vec<Polygon2D> = cleared
        .polygons
        .into_iter()
        .filter(|p| {
            let one = Region {
                polygons: vec![p.clone()],
            };
            buffer(&one, -r, &round(16)).is_ok_and(|b| !is_empty(&b))
        })
        .collect();
    if polygons.is_empty() {
        return Ok(None);
    }
    let spec = PocketSpec {
        shape: Region { polygons },
        tool: mill.id.clone(),
        depth: c.max_depth,
        stepover: 0.4,
        stepdown: None,
        feed: None,
        plunge: None,
        rpm: None,
        ramp_length: 10.0,
        label: format!("{}: floor clearing", c.label),
        direction: CutDirection::Conventional,
        link_clearance: 0.2,
        open_edges: false,
        clearance: None,
    };
    gcodile_ops::pocket(&spec, stock, library)
        .map(Some)
        .map_err(|e| match e {
            gcodile_ops::OpsError::Input(m) => OpError::Input {
                code: "INPUT".to_owned(),
                message: m,
            },
            gcodile_ops::OpsError::UnknownName(m) => OpError::UnknownName(m),
            gcodile_ops::OpsError::Geom(g) => OpError::Geom(g),
        })
}

/// `_floor_rows`: the V-bit's rows over the floor no end mill reached, its tip centre inside the cap.
fn floor_rows(
    c: &Carving<'_>,
    cut: &mut Cutting,
    profile: &VProfile,
    cap: &Region,
    swept: &Region,
    stepdown: f64,
) -> Result<(), OpError> {
    let (t, r0) = (profile.tan(), profile.r0());
    let reach = r0 + c.ridge * t;
    let none = Region { polygons: vec![] };
    let left = opened(
        &difference(
            &difference(cap, swept)?,
            &boundary_buffer(cap, reach, QUAD)?,
        )?,
        SPECK,
    )?;
    if is_empty(&left) {
        return Ok(());
    }
    let rest = intersection(&buffer(&left, reach, &round(QUAD))?, cap)?;
    let here = |cut: &Cutting, d: Pt| cut.pos.map_or(d, |p| [p[0], p[1]]);
    let within = r0 + t * stepdown;
    let high = opened(
        &difference(
            &difference(&rest, &boundary_buffer(cap, within, QUAD)?)?,
            swept,
        )?,
        SPECK,
    )?;
    let zone = if is_empty(&high) {
        none.clone()
    } else {
        intersection(&buffer(&high, within, &round(QUAD))?, &rest)?
    };
    let reach_of =
        |g: &Region| -> Result<Rings, OpError> { Ok(rings_of(&buffer(g, 1e-6, &round(16))?)) };
    let coarse = serpentine(
        &hatch(&zone, 2.0 * within),
        &reach_of(&zone)?,
        here(cut, [0.0, 0.0]),
    );
    let swept_rings = rings_of(swept);
    cut_rows(cut, &coarse, c.max_depth, Some(stepdown), &swept_rings);
    if stepdown <= c.ridge {
        return Ok(());
    }
    // The fine rows go straight to depth only where a coarse row, the cap contour or an end mill has left no more
    // than a stepdown. Near the spots they missed (along the edges, between row ends) they go in levels.
    let mut lines: Vec<Poly> = boundary_lines(cap);
    lines.extend(coarse.iter().filter(|p| p.len() > 1).cloned());
    let done = union(
        &buffer_paths(&ring_paths(lines), within, &round(QUAD), Cap::Round)?,
        swept,
    )?;
    let missed = opened(&difference(&rest, &done)?, SPECK)?;
    let near = if is_empty(&missed) {
        none
    } else {
        intersection(&buffer(&missed, within, &round(QUAD))?, &rest)?
    };
    let near_rings = rings_of(&near);
    let mut stepped: Vec<Poly> = Vec::new();
    let mut straight: Vec<Poly> = Vec::new();
    for row in hatch(&rest, 2.0 * reach) {
        if is_empty(&near) {
            straight.push(row);
        } else {
            stepped.extend(polylines(
                &near_rings.clip(std::slice::from_ref(&row), true),
            ));
            straight.extend(polylines(
                &near_rings.clip(std::slice::from_ref(&row), false),
            ));
        }
    }
    let at = here(cut, [0.0, 0.0]);
    let stepped = serpentine(&stepped, &reach_of(&near)?, at);
    cut_rows(cut, &stepped, c.max_depth, Some(stepdown), &swept_rings);
    let at = here(cut, at);
    let straight = serpentine(&straight, &reach_of(&rest)?, at);
    cut_rows(cut, &straight, c.max_depth, None, &rings_of(cap));
    Ok(())
}

/// `_corners`: inside corners of the floor the flat tip misses at full depth: contours of the cap at rising depths,
/// each touching the walls exactly, the deepest `LADDER` above the floor.
fn corners(
    c: &Carving<'_>,
    cut: &mut Cutting,
    profile: &VProfile,
    cap: &Region,
    floor: &Region,
) -> Result<(), OpError> {
    let (t, r0, depth, reference) = (profile.tan(), profile.r0(), c.max_depth, c.reference_z);
    let zone = opened(&difference(floor, &buffer(cap, r0, &round(QUAD))?)?, SPECK)?;
    if is_empty(&zone) {
        return Ok(());
    }
    let near = Rings::new(&buffer(&zone, r0, &round(QUAD))?);
    let steps = (r0 / t / LADDER - 1e-9).ceil() as i64;
    let depths: Vec<f64> = (1..=steps)
        .rev()
        .map(|k| depth - k as f64 * LADDER)
        .filter(|&d| d > -reference + 1e-9)
        .collect();
    let mut rooms: Vec<Region> = Vec::new();
    for &d in &depths {
        rooms.push(buffer(c.region, -((d + reference) * t + r0), &round(QUAD))?);
    }
    let levels: Vec<Vec<Poly>> = rooms
        .iter()
        .map(|room| polylines(&near.clip(&boundary_lines(room), true)))
        .collect();
    // a level's rings are built when `ladder` first asks whether a move at that level is clear (the deepest never is)
    let allowed: Vec<OnceCell<Rings>> = rooms.iter().map(|_| OnceCell::new()).collect();
    let failed: RefCell<Option<OpError>> = RefCell::new(None);
    let chains = ladder(
        &depths,
        &levels,
        &|k, a, b| {
            if let Some(rings) = allowed[k].get() {
                return rings.covers_link(a, b);
            }
            match buffer(&rooms[k], 1e-6, &round(16)) {
                Ok(g) => allowed[k].get_or_init(|| rings_of(&g)).covers_link(a, b),
                Err(e) => {
                    failed.borrow_mut().get_or_insert(OpError::from(e));
                    false
                }
            }
        },
        NEAR,
    );
    if let Some(e) = failed.into_inner() {
        return Err(e);
    }
    let start = cut.pos.map_or([0.0, 0.0], |p| [p[0], p[1]]);
    cut_chains(cut, chains, start);
    Ok(())
}

fn uncut_note(c: &Carving<'_>, uncut: &Region, unreachable: &Region, profile: &VProfile) -> String {
    let mut pieces: Vec<&Polygon2D> = uncut.polygons.iter().collect();
    let areas: Vec<f64> = pieces
        .iter()
        .map(|p| {
            area(&Region {
                polygons: vec![(*p).clone()],
            })
        })
        .collect();
    let mut order: Vec<usize> = (0..pieces.len()).collect();
    order.sort_by(|&a, &b| areas[b].total_cmp(&areas[a]));
    pieces = order.iter().map(|&i| pieces[i]).collect();
    let mut text = if pieces.is_empty() {
        format!(
            "{}: the floor at {} mm is cleared to within {} mm.",
            c.label,
            format_g(c.max_depth),
            format_g(UNCUT)
        )
    } else {
        let spots = order
            .iter()
            .take(3)
            .map(|&i| {
                let at = interior_point(std::slice::from_ref(&uncut.polygons[i]))
                    .unwrap_or(Point2::new(0.0, 0.0));
                format!("X{:.1} Y{:.1} ({:.2} mm²)", at.x, at.y, areas[i])
            })
            .collect::<Vec<_>>()
            .join(", ");
        let n = pieces.len();
        let more = if n > 3 {
            format!(" and {} more", n - 3)
        } else {
            String::new()
        };
        format!(
            "{}: {:.2} mm² of floor stays more than {} mm above the {} mm floor, in {n} spot{}: {spots}{more}.",
            c.label,
            area(uncut),
            format_g(UNCUT),
            format_g(c.max_depth),
            if n > 1 { "s" } else { "" }
        )
    };
    if !is_empty(unreachable) {
        text.push_str(&format!(
            " Not counted: {:.2} mm² in inside corners the V-bit's {} mm flat tip cannot reach.",
            area(unreachable),
            format_g(2.0 * profile.r0())
        ));
    }
    text
}

/// `VCarve.plan`: the checks, the end mills' toolpaths, the V-bit's and the floor measured on the moves
/// (`notes` off leaves out the measuring and the notes, which `VCarve.generate` discards).
pub(crate) fn plan_carving(
    c: &Carving<'_>,
    stock: &Stock,
    library: &LibraryData,
    notes: bool,
) -> Result<CarvePlan, OpError> {
    let tool = tool_of(library, c.tool)?;
    let profile = VProfile::from_tool(tool)?;
    let preset = tool.preset(stock.resolve_preset(&library.materials))?;
    if c.max_depth > profile.usable_depth() + 1e-9 {
        return Err(OpError::input(format!(
            "{} cuts {:.2} mm deep at most, not {} mm",
            tool.id,
            profile.usable_depth(),
            format_g(c.max_depth)
        )));
    }
    if c.reference_z > 0.0 || -c.reference_z > c.max_depth {
        return Err(OpError::input(
            "reference_z must lie between the stock top and max_depth".to_owned(),
        ));
    }
    if c.ridge <= 0.0 {
        return Err(OpError::input(format!(
            "{}: ridge must be above 0 mm",
            c.label
        )));
    }
    let mut mills = Vec::new();
    for id in c.clearing {
        mills.push(tool_of(library, id)?);
    }
    for m in &mills {
        if m.tool_type != gcodile_model::ToolType::Flat {
            return Err(OpError::input(format!(
                "{}: {} is not a flat end mill and cannot clear the floor",
                c.label, m.id
            )));
        }
    }
    if mills.windows(2).any(|w| w[0].diameter <= w[1].diameter) {
        return Err(OpError::input(format!(
            "{}: list the clearing end mills largest first, each smaller than the one before ({})",
            c.label,
            c.clearing.join(", ")
        )));
    }
    if !mills.is_empty() && !c.clear_floor {
        return Err(OpError::input(format!(
            "{}: clearing end mills need clear_floor",
            c.label
        )));
    }
    let (t, r0, depth, reference) = (profile.tan(), profile.r0(), c.max_depth, c.reference_z);
    let stepdown = or_preset(c.stepdown, preset.stepdown);
    let cap = cap_region(c.region, &profile, depth, reference)?;
    let floor = buffer(c.region, -(depth + reference) * t, &round(QUAD))?;
    let clear = c.clear_floor && !is_empty(&floor);
    let mut note_lines: Vec<String> = Vec::new();
    let mut toolpaths: Vec<Toolpath> = Vec::new();
    let mut swept = Region { polygons: vec![] };
    if clear {
        for m in &mills {
            match mill_path(c, &profile, m, &swept, stock, library)? {
                None => note_lines.push(format!(
                    "{}: {} has no floor left it fits into, so it does not clear this one.",
                    c.label, m.id
                )),
                Some(tp) => {
                    swept = union(&swept, &floor_swept(&tp.moves, depth, m.radius())?)?;
                    toolpaths.push(tp);
                }
            }
        }
    }

    let mut cut = Cutting::new(
        library.machine.as_mill()?.safe_z,
        or_preset(c.feed, preset.feed),
        or_preset(c.plunge, preset.plunge),
    );
    let (simple, simplified) = simplify_outline(c.region, None)?;
    let lines = carve_lines(&simple, simplified, &cap, &profile, depth, reference)
        .map_err(|e| OpError::input(e.to_string()))?;
    cut_in_levels(&mut cut, &lines, stepdown, 0.0);
    if clear {
        floor_rows(c, &mut cut, &profile, &cap, &swept, stepdown)?;
        if r0 > 0.0 {
            corners(c, &mut cut, &profile, &cap, &floor)?;
        }
    }
    let found: Vec<Finding> = c
        .open_lines
        .and_then(|lines| open_paths(lines, c.label))
        .into_iter()
        .chain(thin_strokes(c.region, &profile, reference, c.label)?)
        .collect();
    let moves = simplify(&cut.moves, t, SIMPLIFY).map_err(|e| OpError::input(e.to_string()))?;
    toolpaths.push(Toolpath {
        tool_id: tool.id.clone(),
        rpm: c.rpm.filter(|&r| r != 0).unwrap_or(preset.rpm),
        moves,
        label: c.label.to_owned(),
        findings: found.clone(),
    });
    if !toolpaths
        .iter()
        .any(|tp| tp.moves.iter().any(|m| m.feed.is_some() && m.z < -1e-9))
    {
        let prefix = format!("{}: ", c.label);
        let why = found
            .iter()
            .map(|f| f.text.strip_prefix(&prefix).unwrap_or(&f.text))
            .collect::<Vec<_>>()
            .join(" ");
        let why = if why.is_empty() {
            "The region has no part the bit can enter (no area, or narrower than its flat tip)."
        } else {
            why.as_str()
        };
        return Err(OpError::Input {
            code: "build.vcarve.empty".to_owned(),
            message: format!(
                "{}: nothing to cut with {}, so no file is made. {why}",
                c.label, tool.id
            ),
        });
    }
    let empty = Region { polygons: vec![] };
    if !clear || !notes {
        return Ok(CarvePlan {
            toolpaths,
            notes: note_lines,
            uncut: empty.clone(),
            unreachable: empty,
        });
    }

    // what the floor still holds after all cutters, measured on their moves
    let z = -depth + UNCUT;
    let mut done = Region { polygons: vec![] };
    let last = toolpaths.len() - 1;
    for tp in &toolpaths[..last] {
        done = union(
            &done,
            &reached(&tp.moves, z, tool_of(library, &tp.tool_id)?.radius(), 0.0)?,
        )?;
    }
    done = union(&done, &reached(&toolpaths[last].moves, z, r0, t)?)?;
    let unreachable = if r0 > 0.0 {
        let lowest = buffer(
            &buffer(
                c.region,
                -((depth - UNCUT + reference) * t + r0),
                &round(QUAD),
            )?,
            r0,
            &round(QUAD),
        )?;
        opened(&difference(&floor, &lowest)?, SPECK)?
    } else {
        empty
    };
    let uncut = opened(
        &difference(&difference(&floor, &done)?, &unreachable)?,
        SPECK,
    )?;
    note_lines.push(uncut_note(c, &uncut, &unreachable, &profile));
    Ok(CarvePlan {
        toolpaths,
        notes: note_lines,
        uncut,
        unreachable,
    })
}
