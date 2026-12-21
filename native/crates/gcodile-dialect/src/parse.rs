//! The G-code reader of `gcodile/gcode.py` (`parse`, `_strict`, `_arc`), line for line: G0/G1/G2/G3 (XY plane,
//! I/J centres), G20/G21, G90/G91, F, S. Everything it does not understand is reported, never silently ignored.
//! What the dialect allows comes from [`Dialect`]; what a word means for the checker stays here.

use std::collections::BTreeSet;
use std::f64::consts::PI;

use gcodile_model::format_g;
use gcodile_model::numeric::Hypot;

use crate::dialect::Dialect;
use crate::text::{Word, py_strip, scan_words, split_lines, strip_comments};

/// mm: the most a chord of a parsed G2/G3 arc lies inside the true arc (`gcode.CHORD_TOL`).
pub const CHORD_TOL: f64 = 0.005;

/// The most straight pieces one arc is read as. Python has no such limit (it runs out of memory or raises on an
/// arc of kilometres radius); here such an arc is a problem of the file and gives no segments.
pub const MAX_ARC_PIECES: usize = 1_000_000;

/// One straight piece of tool travel.
#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    pub start: [f64; 3],
    pub end: [f64; 3],
    pub rapid: bool,
    pub feed: Option<f64>,
    /// 1-based line number in the file.
    pub line: usize,
}

/// What [`parse`] read from a file.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Program {
    pub segments: Vec<Segment>,
    /// Things that make the file unsafe to judge.
    pub problems: Vec<String>,
    pub notes: Vec<String>,
    /// Modal codes seen, e.g. "G21".
    pub seen: BTreeSet<String>,
    pub spindle: Vec<f64>,
    /// Characters (Unicode code points) of every line as read, comments included.
    pub lengths: Vec<usize>,
}

impl Program {
    /// The first segment's start and every segment's end (`Program.points()`).
    #[must_use]
    pub fn points(&self) -> Vec<[f64; 3]> {
        let mut out = Vec::with_capacity(self.segments.len() + 1);
        if let Some(first) = self.segments.first() {
            out.push(first.start);
            out.extend(self.segments.iter().map(|s| s.end));
        }
        out
    }
}

/// Read G-code with the arc tolerance [`CHORD_TOL`].
///
/// `strict` is for files that must be checkable to the last word (the V-inlay pair): only the dialect's strict
/// G and M codes and word letters (P only with G4), G21 and G90 before the first move, and exactly one end word
/// with nothing after it. Everything else becomes a problem.
#[must_use]
pub fn parse(text: &str, strict: bool, dialect: &Dialect) -> Program {
    parse_with_arc_tol(text, strict, dialect, CHORD_TOL)
}

struct StrictState {
    ended: bool,
    g21: bool,
    g90: bool,
    end: Option<(char, f64)>,
}

/// As [`parse`], with G2/G3 read as chords within `arc_tol` mm of the true arc.
#[must_use]
pub fn parse_with_arc_tol(text: &str, strict: bool, d: &Dialect, arc_tol: f64) -> Program {
    let mut prog = Program::default();
    let mut pos = [0.0_f64; 3];
    let mut motion: Option<u8> = None;
    let mut feed: Option<f64> = None;
    let mut absolute = true;
    let mut metric: Option<bool> = None;
    let mut state = StrictState {
        ended: false,
        g21: false,
        g90: false,
        end: d.program.end_word(),
    };
    for (index, raw) in split_lines(text).into_iter().enumerate() {
        let no = index + 1;
        prog.lengths.push(raw.chars().count());
        let upper = strip_comments(raw).to_uppercase();
        let line = py_strip(&upper);
        if line.is_empty() {
            continue;
        }
        // scanned once, for the strict rules and the reading; "%" has no words
        let percent = line == "%";
        let (words, leftover) = if percent {
            (Vec::new(), String::new())
        } else {
            scan_words(line)
        };
        if strict {
            strict_line(no, raw, percent, &words, &mut prog, &mut state, d);
        }
        if percent {
            continue;
        }
        if !py_strip(&leftover).is_empty() {
            prog.problems
                .push(format!("line {no}: not understood: '{}'", py_strip(raw)));
        }
        let mut target = pos;
        let mut has_xyz = false;
        let (mut i_off, mut j_off) = (None, None);
        for w in &words {
            let v = w.value;
            match w.letter {
                'G' => {
                    let code = format!("G{}", format_g(v));
                    if v == 0.0 {
                        motion = Some(0);
                    } else if v == 1.0 {
                        motion = Some(1);
                    } else if v == 2.0 {
                        motion = Some(2);
                    } else if v == 3.0 {
                        motion = Some(3);
                    } else if v == 20.0 {
                        metric = Some(false);
                    } else if v == 21.0 {
                        metric = Some(true);
                    } else if v == 90.0 {
                        absolute = true;
                    } else if v == 91.0 {
                        absolute = false;
                    } else if !d.lenient.pass_g.contains(&v) {
                        prog.problems
                            .push(format!("line {no}: {code} is not supported by the checker"));
                    }
                    prog.seen.insert(code);
                }
                'X' | 'Y' | 'Z' => {
                    let i = match w.letter {
                        'X' => 0,
                        'Y' => 1,
                        _ => 2,
                    };
                    target[i] = if absolute { v } else { pos[i] + v };
                    has_xyz = true;
                }
                'I' => i_off = Some(v),
                'J' => j_off = Some(v),
                'F' => feed = Some(v),
                'S' => prog.spindle.push(v),
                'M' => {
                    prog.seen.insert(format!("M{}", format_g(v)));
                }
                c if d.lenient.ignore_letters.contains(c) => {}
                'R' => prog
                    .problems
                    .push(format!("line {no}: arcs with R are not supported")),
                c => prog
                    .notes
                    .push(format!("line {no}: word {c}{} ignored", w.text)),
            }
        }
        if !has_xyz {
            continue;
        }
        if metric.is_none() {
            prog.problems
                .push(format!("line {no}: move before G21 (mm) is set"));
            metric = Some(true);
        }
        let Some(m) = motion else {
            prog.problems.push(format!("line {no}: move without G0/G1"));
            continue;
        };
        if m <= 1 {
            prog.segments.push(Segment {
                start: pos,
                end: target,
                rapid: m == 0,
                feed,
                line: no,
            });
        } else {
            let pieces = arc(
                pos,
                target,
                i_off.unwrap_or(0.0),
                j_off.unwrap_or(0.0),
                m == 2,
                arc_tol,
            );
            match pieces {
                Some(pieces) => prog
                    .segments
                    .extend(pieces.into_iter().map(|(a, b)| Segment {
                        start: a,
                        end: b,
                        rapid: false,
                        feed,
                        line: no,
                    })),
                None => prog.problems.push(format!(
                    "line {no}: arc too large to read (more than {MAX_ARC_PIECES} pieces)"
                )),
            }
        }
        pos = target;
    }
    if strict && !state.ended {
        prog.problems.push(format!(
            "the file does not end with {}: it may be cut short",
            d.program.end
        ));
    }
    prog
}

/// The extra rules of strict reading for one non-empty line (`gcode._strict`): `percent` when the line is `%`,
/// `words` the line's words.
fn strict_line(
    no: usize,
    raw: &str,
    percent: bool,
    words: &[Word<'_>],
    prog: &mut Program,
    state: &mut StrictState,
    d: &Dialect,
) {
    let shown: String = py_strip(raw).chars().take(40).collect();
    let mut bad = |why: &str| {
        prog.problems.push(format!("line {no}: {why}: '{shown}'"));
    };
    if state.ended {
        bad(&format!(
            "command after the program end ({})",
            d.program.end
        ));
        return;
    }
    if percent {
        bad("not allowed here");
        return;
    }
    let has =
        |letter: char, value: f64| words.iter().any(|w| w.letter == letter && w.value == value);
    for w in words {
        let v = w.value;
        if w.letter == 'G' && !d.strict.g.contains(&v) {
            bad(&format!("G{} is not allowed", format_g(v)));
        } else if w.letter == 'M' && !d.strict.m.contains(&v) {
            bad(&format!("M{} is not allowed", format_g(v)));
        } else if w.letter == 'P' && !has('G', 4.0) {
            bad("P is only allowed with G4");
        } else if !d.strict.letters.contains(w.letter) {
            bad(&format!("word {}{} is not allowed", w.letter, w.text));
        }
    }
    if has('G', 21.0) {
        state.g21 = true;
    }
    if has('G', 90.0) {
        state.g90 = true;
    }
    if words.iter().any(|w| matches!(w.letter, 'X' | 'Y' | 'Z')) && !(state.g21 && state.g90) {
        bad("move before G21 and G90 are set");
    }
    if let Some((letter, value)) = state.end
        && has(letter, value)
    {
        state.ended = true;
    }
}

type Piece = ([f64; 3], [f64; 3]);

/// `gcode._arc`: an XY arc (Z linear along it) as straight pieces whose chords stay within `tol` of the true arc,
/// with the points where the arc is furthest left, right, front or back as samples too. Same operations in the
/// same order as the numpy code, so the same floats. None: more than [`MAX_ARC_PIECES`] pieces.
#[allow(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]
fn arc(
    start: [f64; 3],
    end: [f64; 3],
    i: f64,
    j: f64,
    clockwise: bool,
    tol: f64,
) -> Option<Vec<Piece>> {
    let (cx, cy) = (start[0] + i, start[1] + j);
    let r = (start[0] - cx).hypot_exact(start[1] - cy);
    let a0 = (start[1] - cy).atan2(start[0] - cx);
    let a1 = (end[1] - cy).atan2(end[0] - cx);
    let mut sweep = a1 - a0;
    if clockwise && sweep >= 0.0 {
        sweep -= 2.0 * PI;
    } else if !clockwise && sweep <= 0.0 {
        sweep += 2.0 * PI;
    }
    // a chord over the angle w lies r * (1 - cos(w / 2)) inside the arc at its middle
    let w = if r > 0.0 {
        let c = 1.0 - tol / r;
        2.0 * (if c > -1.0 { c } else { -1.0 }).acos()
    } else {
        2.0 * PI
    };
    let pieces = (sweep.abs() / w - 1e-9).ceil();
    if !pieces.is_finite() || pieces > MAX_ARC_PIECES as f64 {
        return None;
    }
    let n = (pieces as usize).max(2);
    // np.linspace(0, 1, n + 1): k * (1 / n), the last exactly 1
    let step = 1.0 / n as f64;
    let mut t: Vec<f64> = (0..=n)
        .map(|k| if k == n { 1.0 } else { k as f64 * step + 0.0 })
        .collect();
    let quarter = PI / 2.0;
    let (q0, q1) = (a0 / quarter, (a0 + sweep) / quarter);
    let (k0, k1) = if q1 < q0 { (q1, q0) } else { (q0, q1) };
    if k0.is_finite() && k1.is_finite() {
        let (lo, hi) = (k0.floor() as i64 + 1, k1.ceil() as i64);
        t.extend((lo..hi).map(|k| (k as f64 * quarter - a0) / sweep));
    }
    // np.unique: sorted, exact duplicates dropped
    t.sort_by(f64::total_cmp);
    t.dedup();
    let mut pts: Vec<[f64; 3]> = t
        .iter()
        .map(|&k| {
            let a = a0 + sweep * k;
            [
                cx + r * a.cos(),
                cy + r * a.sin(),
                start[2] + (end[2] - start[2]) * k,
            ]
        })
        .collect();
    if let Some(last) = pts.last_mut() {
        *last = end;
    }
    Some(pts.windows(2).map(|p| (p[0], p[1])).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quarter_arc_meets_its_ends_and_extremes() {
        let pieces = arc(
            [10.0, 0.0, 0.0],
            [0.0, 10.0, -1.0],
            -10.0,
            0.0,
            false,
            CHORD_TOL,
        )
        .unwrap_or_default();
        assert!(pieces.len() > 2);
        assert_eq!(pieces.last().map(|p| p.1), Some([0.0, 10.0, -1.0]));
        for (a, _) in &pieces {
            let r = a[0].hypot(a[1]);
            assert!((r - 10.0).abs() < 1e-9);
        }
    }

    #[test]
    fn huge_radius_is_refused_not_allocated() {
        assert!(arc([0.0; 3], [2e14, 0.0, 0.0], 1e14, 0.0, true, CHORD_TOL).is_none());
    }
}
