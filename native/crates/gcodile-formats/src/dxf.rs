//! The ASCII DXF reader (`read_dxf`): entities to flattened paths in mm with Y up, plain data, no I/O.
//!
//! DXF exists only here (owner decision of 2026-12-19): there is no Python twin to match, so the tests are derived
//! by hand. Read: LINE, LWPOLYLINE and POLYLINE/VERTEX/SEQEND (2D, bulge arcs, closed flag), CIRCLE, ARC and
//! ELLIPSE (also partial), in Model Space only. Every other entity type, 3D polylines and meshes, and the entities in
//! Paper Space (group 67 = 1: title blocks, borders) add one `warnings` line each with a count. Binary DXF is refused.
//!
//! Separate LINE and ARC entities are **not** joined into loops here; that is the caller's job.

use std::collections::BTreeMap;
use std::f64::consts::TAU;

use gcodile_model::Point2;
use serde::{Deserialize, Serialize};

use crate::svg::{SubPath, segments};

/// Flattening step in mm, the same as the SVG reader's.
const STEP: f64 = 0.1;
const BINARY_MAGIC: &[u8] = b"AutoCAD Binary DXF";
/// Findings beyond this many are summed up in one line, so a damaged file stays readable.
const MAX_PROBLEMS: usize = 20;

/// One flattened path with the layer and colour of the entity it came from.
///
/// The geometry is the SVG reader's [`SubPath`] (points in mm with Y up, `closed`), so a caller treats both formats
/// alike. `path.element` holds the entity type (`LWPOLYLINE`, `ARC`, ...). The SVG types stay as they are, since
/// they are serialised against Python's output.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DxfPath {
    pub path: SubPath,
    /// Group 8, `0` when the entity has none.
    pub layer: String,
    /// AutoCAD colour index 1..=255: the entity's own (group 62), else (BYLAYER: 256 or no group 62) its layer's.
    /// `None` for BYLAYER with no layer colour known and for BYBLOCK (0), which never takes the layer's.
    pub aci: Option<u16>,
}

/// What `read_dxf` makes of a file.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DxfFile {
    /// Entity paths in file order (one entity gives one path).
    pub paths: Vec<DxfPath>,
    /// Things that make the file unsafe to judge (bad group codes or values, binary DXF).
    pub problems: Vec<String>,
    /// Entity types not read, with counts, and entities skipped for their extrusion, as 3D polylines or meshes, or
    /// for being in Paper Space.
    pub warnings: Vec<String>,
    /// Assumptions, e.g. unitless read as mm.
    pub notes: Vec<String>,
    /// mm per drawing unit that was applied (`$INSUNITS`).
    pub mm_per_unit: f64,
}

impl DxfFile {
    fn empty() -> Self {
        Self {
            paths: Vec::new(),
            problems: Vec::new(),
            warnings: Vec::new(),
            notes: Vec::new(),
            mm_per_unit: 1.0,
        }
    }

    fn problem(&mut self, msg: String) {
        match self.problems.len().cmp(&MAX_PROBLEMS) {
            std::cmp::Ordering::Less => self.problems.push(msg),
            std::cmp::Ordering::Equal => self.problems.push("more problems follow".to_owned()),
            std::cmp::Ordering::Greater => {}
        }
    }
}

/// `read_dxf(bytes)`: binary DXF is refused, else the text is decoded as UTF-8 with invalid sequences replaced.
#[must_use]
pub fn read_dxf_bytes(bytes: &[u8]) -> DxfFile {
    if bytes.starts_with(BINARY_MAGIC) {
        return binary();
    }
    read_dxf(&String::from_utf8_lossy(bytes))
}

fn binary() -> DxfFile {
    let mut f = DxfFile::empty();
    f.problems
        .push("binary DXF is not supported: export an ASCII DXF".to_owned());
    f
}

#[derive(Clone, Copy)]
struct Pair<'a> {
    code: i32,
    val: &'a str,
    line: usize,
}

struct Rec<'a> {
    name: &'a str,
    pairs: Vec<Pair<'a>>,
}

impl<'a> Rec<'a> {
    fn first(&self, code: i32) -> Option<Pair<'a>> {
        self.pairs.iter().find(|p| p.code == code).copied()
    }

    fn text(&self, code: i32) -> Option<&'a str> {
        self.first(code).map(|p| p.val)
    }

    fn num(&self, code: i32) -> Result<Option<f64>, Skip> {
        self.first(code).map(|p| self.parse(p)).transpose()
    }

    fn req(&self, code: i32) -> Result<f64, Skip> {
        self.num(code)?
            .ok_or_else(|| Skip::Problem(format!("{}: group {code} is missing", self.name)))
    }

    fn or(&self, code: i32, default: f64) -> Result<f64, Skip> {
        Ok(self.num(code)?.unwrap_or(default))
    }

    fn parse(&self, p: Pair) -> Result<f64, Skip> {
        match p.val.parse::<f64>() {
            Ok(v) if v.is_finite() => Ok(v),
            _ => Err(Skip::Problem(format!(
                "line {}: {}: group {} value '{}' is not a number",
                p.line, self.name, p.code, p.val
            ))),
        }
    }

    fn layer(&self) -> String {
        self.text(8).unwrap_or("0").to_owned()
    }
}

enum Skip {
    Problem(String),
    /// A readable entity that is not read, with the reason for its `warnings` line.
    Unread(&'static str),
}

const EXTRUSION: &str = "extrusion other than 0,0,1 and 0,0,-1";

/// `$INSUNITS` to mm per unit; `None` for a code that is not supported.
fn unit_mm(code: i64) -> Option<(f64, &'static str)> {
    Some(match code {
        1 => (25.4, "inch"),
        2 => (304.8, "feet"),
        3 => (1_609_344.0, "miles"),
        4 => (1.0, "mm"),
        5 => (10.0, "cm"),
        6 => (1000.0, "m"),
        7 => (1_000_000.0, "km"),
        8 => (0.0000254, "microinch"),
        9 => (0.0254, "mil"),
        10 => (914.4, "yard"),
        13 => (0.001, "micron"),
        14 => (100.0, "dm"),
        _ => return None,
    })
}

/// Group-code pairs of ASCII DXF, split into records at each group 0.
fn records<'a>(text: &'a str, f: &mut DxfFile) -> Vec<Rec<'a>> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let lines: Vec<&str> = text.lines().collect();
    let mut recs: Vec<Rec> = vec![Rec {
        name: "",
        pairs: Vec::new(),
    }];
    let mut i = 0;
    while i < lines.len() {
        let line = i + 1;
        let code = match lines[i].trim().parse::<i32>() {
            Ok(c) => c,
            Err(_) => {
                f.problem(format!(
                    "line {line}: group code '{}' is not an integer",
                    lines[i].trim()
                ));
                i += 2;
                continue;
            }
        };
        let Some(val) = lines.get(i + 1) else {
            f.problem(format!("line {line}: file ends after group code {code}"));
            break;
        };
        let val = val.trim();
        if code == 0 && val == "EOF" {
            break; // whatever follows (a trailing blank line) is not part of the drawing
        }
        if code == 0 {
            recs.push(Rec {
                name: val,
                pairs: Vec::new(),
            });
        } else if let Some(r) = recs.last_mut() {
            r.pairs.push(Pair {
                code,
                val,
                line: line + 1,
            });
        }
        i += 2;
    }
    recs
}

/// Read an ASCII DXF document.
#[must_use]
pub fn read_dxf(text: &str) -> DxfFile {
    if text.as_bytes().starts_with(BINARY_MAGIC) {
        return binary();
    }
    let mut f = DxfFile::empty();
    let recs = records(text, &mut f);

    // Header and layer table first: units and layer colours apply to the entities before them in the file.
    let mut section = "";
    let mut units: Option<i64> = None;
    let mut layer_aci: BTreeMap<&str, u16> = BTreeMap::new();
    for r in &recs {
        match r.name {
            "SECTION" => section = r.text(2).unwrap_or(""),
            "ENDSEC" => section = "",
            "LAYER" if section == "TABLES" => {
                if let (Some(n), Some(c)) =
                    (r.text(2), r.text(62).and_then(|c| c.parse::<i32>().ok()))
                    && let Some(a) = aci_of(c)
                {
                    layer_aci.insert(n, a);
                }
            }
            _ => {}
        }
        if section == "HEADER" && r.name == "SECTION" {
            let mut it = r.pairs.iter();
            while let Some(p) = it.next() {
                if p.code == 9
                    && p.val == "$INSUNITS"
                    && let Some(v) = it.next()
                {
                    units = v.val.parse::<i64>().ok();
                    if units.is_none() {
                        f.problem(format!(
                            "line {}: $INSUNITS '{}' is not an integer",
                            v.line, v.val
                        ));
                    }
                }
            }
        }
    }
    let scale = match units {
        None | Some(0) => {
            f.notes
                .push("no drawing units ($INSUNITS missing or unitless): read as mm".to_owned());
            1.0
        }
        Some(c) => match unit_mm(c) {
            Some((k, _)) => k,
            None => {
                f.warnings
                    .push(format!("$INSUNITS {c} is not supported: read as mm"));
                1.0
            }
        },
    };
    f.mm_per_unit = scale;

    let mut unsupported: BTreeMap<String, usize> = BTreeMap::new();
    let mut skipped: BTreeMap<(String, &str), usize> = BTreeMap::new();
    let mut paper = 0usize;
    let mut section = "";
    let mut seen_entities = false;
    let mut i = 0;
    while i < recs.len() {
        let r = &recs[i];
        i += 1;
        match r.name {
            "SECTION" => {
                section = r.text(2).unwrap_or("");
                seen_entities |= section == "ENTITIES";
                continue;
            }
            "ENDSEC" => {
                section = "";
                continue;
            }
            _ => {}
        }
        if section != "ENTITIES" || r.name == "SEQEND" {
            continue;
        }
        if r.text(67).is_some_and(|v| v.parse::<i32>() == Ok(1)) {
            paper += 1;
            if r.name == "POLYLINE" {
                vertices(&recs, &mut i);
            }
            continue;
        }
        let (kind, result) = match r.name {
            "LINE" => ("LINE", line(r, scale)),
            "LWPOLYLINE" => ("LWPOLYLINE", lwpolyline(r, scale)),
            "CIRCLE" => ("CIRCLE", circle(r, scale)),
            "ARC" => ("ARC", arc(r, scale)),
            "ELLIPSE" => ("ELLIPSE", ellipse(r, scale)),
            "POLYLINE" => {
                let verts = vertices(&recs, &mut i);
                ("POLYLINE", polyline(r, verts, scale))
            }
            other => {
                *unsupported.entry(other.to_owned()).or_default() += 1;
                continue;
            }
        };
        match result {
            Ok(Some(mut sp)) => {
                sp.element = kind.to_owned();
                let layer = r.layer();
                // only BYLAYER (256, or no group 62) takes the layer's colour; BYBLOCK (0) stays None
                let aci = match r.text(62).and_then(|c| c.parse::<i32>().ok()) {
                    None | Some(256) => layer_aci.get(layer.as_str()).copied(),
                    Some(c) => aci_of(c),
                };
                f.paths.push(DxfPath {
                    path: sp,
                    layer,
                    aci,
                });
            }
            Ok(None) => {}
            Err(Skip::Problem(m)) => f.problem(m),
            Err(Skip::Unread(why)) => *skipped.entry((kind.to_owned(), why)).or_default() += 1,
        }
    }
    if !seen_entities && f.problems.is_empty() {
        f.problem("no ENTITIES section".to_owned());
    }
    for (k, n) in unsupported {
        f.warnings
            .push(format!("{n} {k} not read (entity type not supported)"));
    }
    for ((k, why), n) in skipped {
        f.warnings.push(format!("{n} {k} skipped ({why})"));
    }
    if paper > 0 {
        f.warnings
            .push(format!("{paper} entities in paper space not read"));
    }
    f
}

/// The VERTEX records after a POLYLINE at `recs[*i]` and its SEQEND, if any; `*i` moves past them.
fn vertices<'r, 'a>(recs: &'r [Rec<'a>], i: &mut usize) -> &'r [Rec<'a>] {
    let start = *i;
    while *i < recs.len() && recs[*i].name == "VERTEX" {
        *i += 1;
    }
    let verts = &recs[start..*i];
    if *i < recs.len() && recs[*i].name == "SEQEND" {
        *i += 1;
    }
    verts
}

/// 1..=255 stays; BYBLOCK (0), BYLAYER (256), layer-off (negative: its magnitude) and the rest are mapped.
fn aci_of(c: i32) -> Option<u16> {
    match c.unsigned_abs() {
        a @ 1..=255 => Some(a as u16),
        _ => None,
    }
}

type Res = Result<Option<SubPath>, Skip>;

/// The sign of the extrusion's Z: 1 for 0,0,1 (the default) and -1 for 0,0,-1; anything else is skipped.
fn normal(r: &Rec) -> Result<f64, Skip> {
    let (x, y, z) = (r.or(210, 0.0)?, r.or(220, 0.0)?, r.or(230, 1.0)?);
    let len = (x * x + y * y + z * z).sqrt();
    if len < 1e-12 {
        return Err(Skip::Unread(EXTRUSION));
    }
    let (x, y, z) = (x / len, y / len, z / len);
    if x.abs() < 1e-9 && y.abs() < 1e-9 {
        if (z - 1.0).abs() < 1e-9 {
            return Ok(1.0);
        }
        if (z + 1.0).abs() < 1e-9 {
            return Ok(-1.0);
        }
    }
    Err(Skip::Unread(EXTRUSION))
}

/// A finished path: the OCS x mirrored for a `0,0,-1` normal, and the closed ring's repeated end dropped.
fn path(mut pts: Vec<[f64; 2]>, closed: bool, nz: f64) -> Res {
    if closed && pts.len() > 1 {
        let (a, b) = (pts[0], pts[pts.len() - 1]);
        if (a[0] - b[0]).hypot(a[1] - b[1]) < 1e-9 {
            pts.pop();
        }
    }
    if pts.len() < 2 {
        return Ok(None);
    }
    if !pts.iter().flatten().all(|v| v.is_finite()) {
        return Err(Skip::Problem(
            "coordinates out of range (not finite after scaling to mm)".to_owned(),
        ));
    }
    Ok(Some(SubPath {
        points: pts
            .into_iter()
            .map(|[x, y]| Point2::new(x * nz, y))
            .collect(),
        closed,
        element: String::new(),
    }))
}

fn line(r: &Rec, k: f64) -> Res {
    let p = [
        [r.req(10)? * k, r.req(20)? * k],
        [r.req(11)? * k, r.req(21)? * k],
    ];
    path(p.to_vec(), false, 1.0) // a LINE is in WCS: its extrusion does not move it
}

fn circle(r: &Rec, k: f64) -> Res {
    let nz = normal(r)?;
    let (cx, cy, rad) = (r.req(10)? * k, r.req(20)? * k, r.req(40)? * k);
    if rad <= 0.0 {
        return Err(Skip::Problem(format!(
            "CIRCLE: radius {rad} is not positive"
        )));
    }
    let n = segments(TAU * rad, STEP);
    let pts = (0..n)
        .map(|i| {
            let a = TAU * i as f64 / n as f64;
            [cx + rad * a.cos(), cy + rad * a.sin()]
        })
        .collect();
    path(pts, true, nz)
}

/// The counter-clockwise sweep from `a0` to `a1` in (0, 2 pi]: equal angles (or a full turn) sweep a whole circle.
/// A full turn is told from the raw difference, before wrapping, within `FULL_TURN`, so `2 pi` written with 6 to 16
/// digits (above or below `TAU`) stays a full turn while a genuinely tiny partial arc stays tiny.
fn sweep_of(a0: f64, a1: f64) -> f64 {
    let d = a1 - a0;
    if d.abs() < 1e-12 || (d.abs() - TAU).abs() < FULL_TURN {
        return TAU;
    }
    let s = d.rem_euclid(TAU);
    if s < 1e-12 { TAU } else { s }
}

/// Radians: how far a written `2 pi` may be off a full turn (6 decimals are 3.1e-7 off).
const FULL_TURN: f64 = 1e-5;

fn arc(r: &Rec, k: f64) -> Res {
    let nz = normal(r)?;
    let (cx, cy, rad) = (r.req(10)? * k, r.req(20)? * k, r.req(40)? * k);
    let (a0, a1) = (r.req(50)?.to_radians(), r.req(51)?.to_radians());
    if rad <= 0.0 {
        return Err(Skip::Problem(format!("ARC: radius {rad} is not positive")));
    }
    let sweep = sweep_of(a0, a1);
    let n = segments(rad * sweep, STEP);
    let pts = (0..=n)
        .map(|i| {
            let a = a0 + sweep * i as f64 / n as f64;
            [cx + rad * a.cos(), cy + rad * a.sin()]
        })
        .collect();
    path(pts, false, nz)
}

fn ellipse(r: &Rec, k: f64) -> Res {
    let nz = normal(r)?;
    let (cx, cy) = (r.req(10)? * k, r.req(20)? * k);
    let (mx, my) = (r.req(11)? * k, r.req(21)? * k);
    let ratio = r.req(40)?;
    let (t0, t1) = (r.or(41, 0.0)?, r.or(42, TAU)?);
    if !(ratio > 0.0 && ratio <= 1.0) || mx.hypot(my) <= 0.0 {
        return Err(Skip::Problem(
            "ELLIPSE: major axis or ratio is not valid".to_owned(),
        ));
    }
    // WCS centre and axes; the parameter runs counter-clockwise about the normal, whose cross product with the major
    // axis is the minor axis direction: (-my, mx) for +Z, (my, -mx) for -Z.
    let (nx, ny) = (-my * nz * ratio, mx * nz * ratio);
    let sweep = sweep_of(t0, t1);
    let full = sweep == TAU;
    let at = |t: f64| {
        let (s, c) = t.sin_cos();
        [cx + c * mx + s * nx, cy + c * my + s * ny]
    };
    // arc length by 256 chords of the sweep, then the shared segment rule
    let m = 256;
    let mut len = 0.0;
    let mut prev = at(t0);
    for i in 1..=m {
        let q = at(t0 + sweep * i as f64 / m as f64);
        len += (q[0] - prev[0]).hypot(q[1] - prev[1]);
        prev = q;
    }
    let n = segments(len, STEP);
    let pts = (0..if full { n } else { n + 1 })
        .map(|i| at(t0 + sweep * i as f64 / n as f64))
        .collect();
    path(pts, full, 1.0)
}

/// A bulge arc from `p0` to `p1`: the points after `p0`, ending exactly on `p1`.
fn bulge_arc(p0: [f64; 2], p1: [f64; 2], bulge: f64) -> Vec<[f64; 2]> {
    let (dx, dy) = (p1[0] - p0[0], p1[1] - p0[1]);
    let chord = dx.hypot(dy);
    // a sagitta below a nanometre is a straight segment: tiny bulges are float residue, and their huge centre offset
    // would put the points off the chord (or make them NaN)
    if chord < 1e-12 || (bulge * chord / 2.0).abs() < 1e-6 {
        return vec![p1];
    }
    let theta = 4.0 * bulge.atan(); // included angle, positive counter-clockwise
    let h = chord / 2.0 / (theta / 2.0).tan(); // centre's offset left of the chord's midpoint
    let c = [
        (p0[0] + p1[0]) / 2.0 - dy / chord * h,
        (p0[1] + p1[1]) / 2.0 + dx / chord * h,
    ];
    let rad = (p0[0] - c[0]).hypot(p0[1] - c[1]);
    let a0 = (p0[1] - c[1]).atan2(p0[0] - c[0]);
    let n = segments(rad * theta.abs(), STEP);
    let mut out: Vec<[f64; 2]> = (1..=n)
        .map(|i| {
            let a = a0 + theta * i as f64 / n as f64;
            [c[0] + rad * a.cos(), c[1] + rad * a.sin()]
        })
        .collect();
    if let Some(l) = out.last_mut() {
        *l = p1;
    }
    out
}

/// Vertices `(x, y, bulge)` to a point list; a closed ring's closing segment may be an arc.
fn chain(v: &[[f64; 3]], closed: bool) -> Vec<[f64; 2]> {
    let mut pts = vec![[v[0][0], v[0][1]]];
    for w in v.windows(2) {
        pts.extend(bulge_arc([w[0][0], w[0][1]], [w[1][0], w[1][1]], w[0][2]));
    }
    let l = v[v.len() - 1];
    if closed && (v.len() > 2 || l[2] != 0.0) {
        let mut a = bulge_arc([l[0], l[1]], [v[0][0], v[0][1]], l[2]);
        a.pop(); // the start again
        pts.extend(a);
    }
    pts
}

fn lwpolyline(r: &Rec, k: f64) -> Res {
    let nz = normal(r)?;
    let closed = r.num(70)?.is_some_and(|f| (f as i64) & 1 == 1);
    let mut v: Vec<[f64; 3]> = Vec::new();
    for p in &r.pairs {
        match p.code {
            10 => v.push([r.parse(*p)? * k, 0.0, 0.0]),
            20 | 42 => {
                let x = r.parse(*p)?;
                let Some(last) = v.last_mut() else {
                    return Err(Skip::Problem(format!(
                        "line {}: LWPOLYLINE: group {} before any vertex",
                        p.line, p.code
                    )));
                };
                if p.code == 20 {
                    last[1] = x * k;
                } else {
                    last[2] = x;
                }
            }
            _ => {}
        }
    }
    if v.len() < 2 {
        return Err(Skip::Problem(format!(
            "LWPOLYLINE: {} vertices, at least 2 needed",
            v.len()
        )));
    }
    path(chain(&v, closed), closed, nz)
}

fn polyline(r: &Rec, verts: &[Rec], k: f64) -> Res {
    let flags = r.num(70)?.map_or(0, |f| f as i64);
    if flags & (8 | 16 | 64) != 0 {
        // 3D polyline (8), 3D polygon mesh (16), polyface mesh (64): read flat they would be wrong, so not at all
        return Err(Skip::Unread("3D polyline or mesh"));
    }
    let nz = normal(r)?;
    let mut v: Vec<[f64; 3]> = Vec::new();
    for vr in verts {
        if vr.num(70)?.is_some_and(|f| (f as i64) & 16 != 0) {
            continue; // spline-frame control point
        }
        v.push([vr.req(10)? * k, vr.req(20)? * k, vr.or(42, 0.0)?]);
    }
    if v.len() < 2 {
        return Err(Skip::Problem(format!(
            "POLYLINE: {} vertices, at least 2 needed",
            v.len()
        )));
    }
    let closed = flags & 1 == 1;
    path(chain(&v, closed), closed, nz)
}
