//! Toolpaths to G-code text, as `gcodile/post.py`'s `to_gcode` and `air_frame`.

use gcodile_dialect::Dialect;
use gcodile_model::numeric::Hypot;
use gcodile_model::{Move, PostContext, SpindleControl, Toolpath};

use crate::PostError;
use crate::arcs::{
    ARC_MAX_SWEEP, ARC_MIN_CHORD, ARC_RADIUS_MISMATCH, ARC_TOL, FitArc, Fitted, fit_arcs,
};
use crate::num::push_num;
use crate::wrap::short;

/// mm above the stock top: the air frame cuts nothing.
pub const FRAME_Z: f64 = 3.0;
/// s after the air frame, to press stop before the job starts.
pub const FRAME_WAIT: f64 = 3.0;

/// The most decimals the writer forms; far beyond any controller (the dialects allow at most 8).
const MAX_PRECISION: i64 = 100;

/// What the writer needs to know about the job, the machine, the stock and the tool of one file: the fields of a
/// `PostContext` it reads, flat, so a host can hand them in without building the whole model.
#[derive(Debug, Clone, PartialEq)]
pub struct PostJob<'a> {
    pub job_name: &'a str,
    /// For messages only.
    pub machine_id: &'a str,
    pub material: &'a str,
    pub size_x: f64,
    pub size_y: f64,
    pub thickness: f64,
    /// Where X0 Y0 is (`Stock::zero`).
    pub zero: &'a str,
    pub tool_id: &'a str,
    pub tool_diameter: f64,
    /// The spindle speed of the first toolpath, written as an integer.
    pub rpm: i64,
    pub safe_z: f64,
    /// The profile's `spindle_control = "gcode"`: spindle words are written.
    pub spindle_by_gcode: bool,
    /// The profile's `arcs`: the controller runs G2/G3.
    pub machine_arcs: bool,
    /// One pass around the cuts above the stock before the job.
    pub air_frame: bool,
}

/// One toolpath of the file: its label (a comment line) and its moves.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PostPath<'a> {
    pub label: &'a str,
    pub moves: &'a [Move],
}

/// The G-code of one tool's file from a `PostContext` (`precision`, `arcs` and `air_frame` from it), its
/// toolpaths and the machine's dialect.
///
/// # Errors
/// [`PostError::Value`] for toolpaths of no tool or of several tools, or of a tool other than the context's;
/// [`PostError::Input`] for a machine that is no mill, a dialect other than the profile's, and everything
/// [`write_gcode`] refuses.
pub fn post(
    ctx: &PostContext,
    toolpaths: &[Toolpath],
    dialect: &Dialect,
) -> Result<String, PostError> {
    let Some(first) = toolpaths.first() else {
        return Err(PostError::Value(
            "one G-code file per tool (tool changes are manual)".to_owned(),
        ));
    };
    if toolpaths.iter().any(|tp| tp.tool_id != first.tool_id) {
        return Err(PostError::Value(
            "one G-code file per tool (tool changes are manual)".to_owned(),
        ));
    }
    if ctx.tool.id != first.tool_id {
        return Err(PostError::Value(format!(
            "the toolpaths are for tool {}, the post context names tool {}",
            first.tool_id, ctx.tool.id
        )));
    }
    let mill = ctx
        .machine
        .as_mill()
        .map_err(|e| PostError::Input(e.to_string()))?;
    if mill.dialect != dialect.id {
        return Err(PostError::Input(format!(
            "the dialect {} is not the one the profile of {} names ({})",
            dialect.id, ctx.machine.id, mill.dialect
        )));
    }
    let zero = ctx.stock.zero();
    let job = PostJob {
        job_name: &ctx.job_name,
        machine_id: &ctx.machine.id,
        material: &ctx.stock.material,
        size_x: ctx.stock.size_x,
        size_y: ctx.stock.size_y,
        thickness: ctx.stock.thickness,
        zero: &zero,
        tool_id: &ctx.tool.id,
        tool_diameter: ctx.tool.diameter,
        rpm: i64::from(first.rpm),
        safe_z: mill.safe_z,
        spindle_by_gcode: matches!(mill.spindle_control, SpindleControl::Gcode),
        machine_arcs: mill.arcs,
        air_frame: ctx.air_frame,
    };
    let paths: Vec<PostPath<'_>> = toolpaths
        .iter()
        .map(|tp| PostPath {
            label: &tp.label,
            moves: &tp.moves,
        })
        .collect();
    write_gcode(
        &job,
        &paths,
        dialect,
        Some(i64::from(ctx.precision)),
        ctx.arcs,
    )
}

/// The G-code of one tool's file, as `gcodile/post.py`'s `to_gcode` writes it: header comments, the dialect's
/// preamble, a vertical `G0 Z<safe>`, the optional air frame, the spindle words when the profile says
/// `spindle_control = "gcode"`, every toolpath (its label as a comment, its moves, runs of them as G2/G3 with
/// `arcs`), the postamble, the spindle stop and the end word; one line each, ending in a newline.
///
/// `precision` = decimals of X, Y, Z, I and J (None: the dialect's `format.decimals`).
///
/// # Errors
/// [`PostError::Input`] for a precision or dialect `format.decimals` below 1 (or above 100), arcs on a machine whose profile does not say
/// `arcs = true` or with a dialect that cannot write them, and a move or command line longer than the dialect's
/// `max_line` (comments are wrapped to it).
pub fn write_gcode(
    job: &PostJob<'_>,
    paths: &[PostPath<'_>],
    dialect: &Dialect,
    precision: Option<i64>,
    arcs: bool,
) -> Result<String, PostError> {
    let d = dialect;
    // the dialect's own decimals (F, safe Z, the header) follow the same bounds as the caller's precision
    if !(1..=MAX_PRECISION).contains(&i64::from(d.format.decimals)) {
        return Err(PostError::Input(format!(
            "the dialect {} writes {} decimals, 1 to {MAX_PRECISION} are needed",
            d.id, d.format.decimals
        )));
    }
    let places = d.format.decimals as usize;
    let precision = precision.unwrap_or(i64::from(d.format.decimals));
    if precision < 1 {
        return Err(PostError::Input(format!(
            "G-code precision: {precision} decimals, at least 1 are needed"
        )));
    }
    if precision > MAX_PRECISION {
        return Err(PostError::Input(format!(
            "G-code precision: {precision} decimals, at most {MAX_PRECISION} are written"
        )));
    }
    if arcs && !job.machine_arcs {
        return Err(PostError::Input(format!(
            "arc output: the profile of {} does not say that its controller runs G2/G3 (arcs = true)",
            job.machine_id
        )));
    }
    if arcs && !d.arcs.expressible {
        return Err(PostError::Input(format!(
            "arc output: the dialect {} of {} cannot write G2/G3 (arcs.expressible = false)",
            d.id, job.machine_id
        )));
    }
    let prec = usize::try_from(precision).unwrap_or(1);
    let moves: usize = paths.iter().map(|p| p.moves.len()).sum();
    let mut w = Writer {
        d,
        out: String::with_capacity(512 + 40 * moves),
        lineno: 0,
        scratch: String::with_capacity(80),
        places,
        prec,
        // half a unit of the last decimal; `i32` holds any precision up to MAX_PRECISION
        half: 0.5 * 10f64.powi(-i32::try_from(precision).unwrap_or(i32::MAX)),
        x: None,
        y: None,
        z: Some(job.safe_z),
        f: None,
    };
    let n = |v: f64| fmt_num(v, places);
    let header = [
        format!("(Job: {})", job.job_name),
        format!(
            "(Material: {}, {} x {} x {} mm)",
            job.material,
            n(job.size_x),
            n(job.size_y),
            n(job.thickness)
        ),
        format!("(Tool: {}, D={} mm)", job.tool_id, n(job.tool_diameter)),
        if job.spindle_by_gcode {
            format!("(Spindle: {} rpm, set by G-code)", job.rpm)
        } else {
            format!("(Switch spindle on BY HAND: {} rpm)", job.rpm)
        },
        format!("(Zero: X0 Y0 = {}, Z0 = stock top)", job.zero),
    ];
    let safe = format!("G0 Z{}", n(job.safe_z));
    for line in &header {
        w.line(line)?;
    }
    for line in &d.program.preamble {
        w.line(line)?;
    }
    // the tool may still sit on Z0 after zeroing: lift straight up before any XY move
    w.line(&safe)?;
    if job.air_frame {
        let frame = air_frame(paths, job.safe_z, job.spindle_by_gcode, d);
        if !frame.is_empty() {
            for line in &frame {
                w.line(line)?;
            }
            // the next move names every axis and its feed again
            (w.x, w.y, w.f) = (None, None, None);
        }
    }
    if job.spindle_by_gcode {
        // spin up before the first cut (no dwell at all for a controller that waits by itself: spin_up_s = 0)
        w.line(&d.spindle.on.replace("{rpm}", &job.rpm.to_string()))?;
        if d.spindle.spin_up_s > 0.0 {
            w.line(&dwell(d, d.spindle.spin_up_s))?;
        }
    }
    let mut last: Option<Move> = None;
    for path in paths {
        w.line(&format!("({})", path.label))?;
        if !arcs {
            for mv in path.moves {
                last = Some(*mv);
                w.move_line(mv)?;
            }
            continue;
        }
        for item in fit_arcs(last.as_ref(), path.moves, ARC_TOL) {
            let todo = match item {
                Fitted::Line(k) => &path.moves[k..=k],
                Fitted::Arc(arc) => {
                    if w.arc_line(&arc, path.moves) {
                        let line = std::mem::take(&mut w.scratch);
                        w.emit(&line)?;
                        w.scratch = line;
                        last = arc.moves(path.moves).last().copied();
                        continue;
                    }
                    // the arc does not hold once written: its moves as lines
                    arc.moves(path.moves)
                }
            };
            for mv in todo {
                last = Some(*mv);
                w.move_line(mv)?;
            }
        }
    }
    for line in &d.program.postamble {
        w.line(line)?;
    }
    if job.spindle_by_gcode {
        w.line(&d.spindle.off)?;
    }
    w.line(&d.program.end)?;
    Ok(w.out)
}

/// The dialect's dwell word for `seconds`, in its unit (`G4 P3` on Grbl, `G4 P3000` with `unit = "ms"`).
fn dwell(d: &Dialect, seconds: f64) -> String {
    let t = fmt_num(d.dwell.in_unit(seconds), d.format.decimals as usize);
    d.dwell.word.replace("{t}", &t)
}

/// One pass around the XY bounding rectangle of the cutting moves (tool centre), [`FRAME_Z`] above the stock,
/// then back to safe Z and a [`FRAME_WAIT`] s pause. Empty when nothing is cut. With G-code spindle control the
/// spindle starts after the frame; switched by hand, it may already run during it.
fn air_frame(
    paths: &[PostPath<'_>],
    safe_z: f64,
    spindle_by_gcode: bool,
    d: &Dialect,
) -> Vec<String> {
    let places = d.format.decimals as usize;
    // min() and max() as Python's: the first value, replaced by each one strictly below (above) it
    let mut bounds: Option<[f64; 4]> = None;
    let mut add = |x: f64, y: f64| {
        let b = bounds.get_or_insert([x, y, x, y]);
        if x < b[0] {
            b[0] = x;
        }
        if y < b[1] {
            b[1] = y;
        }
        if x > b[2] {
            b[2] = x;
        }
        if y > b[3] {
            b[3] = y;
        }
    };
    let mut feed: Option<f64> = None;
    let mut first: Option<f64> = None;
    let mut pos: Option<(f64, f64)> = None;
    for m in paths.iter().flat_map(|p| p.moves) {
        if let Some(mf) = m.feed {
            add(m.x, m.y);
            if let Some((px, py)) = pos {
                add(px, py);
                if feed.is_none() && (m.x - px).abs() + (m.y - py).abs() > 5e-4 {
                    feed = Some(mf); // the first cut along the stock, not a plunge
                }
            }
            // Python's `first = first or m.feed`: a zero feed counts as none
            if first.is_none_or(|f| f == 0.0) {
                first = Some(mf);
            }
        }
        pos = Some((m.x, m.y));
    }
    if feed.is_none_or(|f| f == 0.0) {
        feed = first;
    }
    let (Some([x0, y0, x1, y1]), Some(feed)) = (bounds, feed) else {
        return Vec::new();
    };
    let n = |v: f64| fmt_num(v, places);
    let (x0, y0, x1, y1, z) = (n(x0), n(y0), n(x1), n(y1), n(FRAME_Z));
    let spindle = if spindle_by_gcode {
        "spindle off (it starts after the frame)"
    } else {
        "the spindle runs if it was switched on, the tip stays above the stock"
    };
    vec![
        format!(
            "(AIR FRAME: one pass around the outer bound of this file's cuts, {z} mm above the stock, {spindle}.)"
        ),
        format!(
            "(Watch that it stays on the stock and clear of the clamps. If not: press STOP now, the job starts {} s \
             after the frame.)",
            n(FRAME_WAIT)
        ),
        format!("G0 X{x0} Y{y0}"),
        format!("G0 Z{z}"),
        format!("G1 X{x1} F{}", n(feed)),
        format!("G1 Y{y1}"),
        format!("G1 X{x0}"),
        format!("G1 Y{y0}"),
        format!("G0 Z{}", n(safe_z)),
        dwell(d, FRAME_WAIT),
        "(AIR FRAME done: the job starts)".to_owned(),
    ]
}

/// The text being written and the machine state the writer tracks (unrounded, as `post.py`'s `state`).
struct Writer<'d> {
    d: &'d Dialect,
    out: String,
    lineno: usize,
    scratch: String,
    /// The dialect's decimals: F, safe Z, the air frame, the header.
    places: usize,
    /// The caller's precision: X, Y, Z, I, J.
    prec: usize,
    half: f64,
    x: Option<f64>,
    y: Option<f64>,
    z: Option<f64>,
    f: Option<f64>,
}

fn fmt_num(v: f64, places: usize) -> String {
    let mut s = String::new();
    push_num(&mut s, v, places);
    s
}

impl Writer<'_> {
    /// `v` written at the caller's precision and read back, as `float(_num(v, precision))`.
    fn rd(&self, v: f64) -> f64 {
        fmt_num(v, self.prec).parse().unwrap_or(f64::NAN)
    }

    /// Append one output line; refuse it when longer than the dialect's line limit.
    fn emit(&mut self, line: &str) -> Result<(), PostError> {
        self.lineno += 1;
        let max = self.d.format.max_line;
        if line.len() > max {
            let chars = line.chars().count();
            if chars > max {
                let head: String = line.chars().take(40).collect();
                return Err(PostError::Input(format!(
                    "G-code line {} is {chars} characters long, the {} dialect allows {max}: '{head}'",
                    self.lineno, self.d.id
                )));
            }
        }
        self.out.push_str(line);
        self.out.push('\n');
        Ok(())
    }

    /// Append a line as `post.py` does after `_short`: a comment in the dialect's style, wrapped.
    fn line(&mut self, line: &str) -> Result<(), PostError> {
        let d = self.d;
        short(line, d, |part| self.emit(part))
    }

    /// The G0/G1 line of `mv`, naming only the axes that moved (and the feed when it changed); none when nothing
    /// moved.
    fn move_line(&mut self, mv: &Move) -> Result<(), PostError> {
        let mut s = std::mem::take(&mut self.scratch);
        s.clear();
        s.push_str(if mv.feed.is_none() { "G0" } else { "G1" });
        let (half, prec) = (self.half, self.prec);
        let mut any = false;
        for (axis, v, prev) in [
            ('X', mv.x, &mut self.x),
            ('Y', mv.y, &mut self.y),
            ('Z', mv.z, &mut self.z),
        ] {
            if prev.is_none_or(|p| (p - v).abs() > half) {
                *prev = Some(v);
                s.push(' ');
                s.push(axis);
                push_num(&mut s, v, prec);
                any = true;
            }
        }
        let mut res = Ok(());
        if any {
            if let Some(fe) = mv.feed
                && self.f != Some(fe)
            {
                s.push_str(" F");
                push_num(&mut s, fe, self.places);
                self.f = Some(fe);
            }
            res = self.emit(&s);
        }
        self.scratch = s;
        res
    }

    /// The G2/G3 line of `arc` into `scratch`, from where the machine is (the state, updated), or false when it
    /// does not hold as written: the start unknown, start and end too close ([`ARC_MIN_CHORD`]), their radii apart
    /// by more than [`ARC_RADIUS_MISMATCH`] once rounded, or the turn not the fitted one.
    fn arc_line(&mut self, arc: &FitArc, moves: &[Move]) -> bool {
        let (Some(x0), Some(y0), Some(z)) = (self.x, self.y, self.z) else {
            return false;
        };
        let Some(e) = arc.moves(moves).last().copied() else {
            return false;
        };
        let (x0, y0) = (self.rd(x0), self.rd(y0));
        let (ex, ey) = (self.rd(e.x), self.rd(e.y));
        let (i, j) = (self.rd(arc.cx - x0), self.rd(arc.cy - y0));
        if (ex - x0).hypot_exact(ey - y0) < ARC_MIN_CHORD {
            return false;
        }
        if (i.hypot_exact(j) - (ex - x0 - i).hypot_exact(ey - y0 - j)).abs() > ARC_RADIUS_MISMATCH {
            return false;
        }
        // the turn as written: the same way round and no further than the fit
        let sweep =
            (-i * (ey - y0 - j) + j * (ex - x0 - i)).atan2(-i * (ex - x0 - i) - j * (ey - y0 - j));
        if (sweep >= 0.0) == arc.clockwise || sweep.abs() > ARC_MAX_SWEEP + 1e-6 {
            return false;
        }
        let prec = self.prec;
        let s = &mut self.scratch;
        s.clear();
        s.push_str(if arc.clockwise { "G2 X" } else { "G3 X" });
        push_num(s, e.x, prec);
        s.push_str(" Y");
        push_num(s, e.y, prec);
        (self.x, self.y) = (Some(e.x), Some(e.y));
        if (z - e.z).abs() > self.half {
            s.push_str(" Z");
            push_num(s, e.z, prec);
            self.z = Some(e.z);
        }
        s.push_str(" I");
        push_num(s, i, prec);
        s.push_str(" J");
        push_num(s, j, prec);
        if let Some(fe) = e.feed
            && self.f != Some(fe)
        {
            s.push_str(" F");
            push_num(s, fe, self.places);
            self.f = Some(fe);
        }
        true
    }
}
