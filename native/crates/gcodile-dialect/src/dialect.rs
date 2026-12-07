//! A dialect file read and checked against every rule of ADR 0013, in the order `gcodile/dialect.py` checks them,
//! so both name the same first broken rule.

use gcodile_model::{Provenance, ProvenanceFlag, ProvenanceMap, format_g};
use thiserror::Error;
use toml::{Table, Value};

use crate::text::{py_strip, scan_words, strip_comments};

/// The only dialect file schema this crate reads.
pub const SCHEMA: i64 = 1;
/// Characters per line: a dialect may lower the line limit, never raise it.
pub const MAX_LINE_CAP: i64 = 70;
/// The longest G2 line with I and J at 3 decimals: the line floor when arcs are expressible.
pub const FLOOR_ARCS: i64 = 64;
/// The longest G1 line at 5 decimals with four-digit coordinates: the line floor without arcs.
pub const FLOOR_LINES: i64 = 48;
/// More digits than any controller resolves; keeps the line floors meaningful.
pub const MAX_DECIMALS: i64 = 8;
/// Letters the reader must never drop without a trace.
pub const IGNORE_FORBIDDEN: &str = "GMXYZIJKRFSP";

/// A dialect file that breaks a rule of ADR 0013 (the message says which). Carries no third-party type.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum DialectError {
    /// The text is not TOML at all (the parser's message).
    #[error("dialect: not valid TOML: {0}")]
    Toml(String),
    /// Valid TOML that breaks a rule.
    #[error("{0}")]
    Invalid(String),
}

/// How the writer marks a comment.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CommentStyle {
    /// `(text)`, wrapped to `max_line`.
    Paren,
    /// `; text`.
    Semicolon,
}

/// The unit of the dwell word's `{t}`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DwellUnit {
    Seconds,
    Milliseconds,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FormatSpec {
    /// Default decimals of every number, 1 to [`MAX_DECIMALS`].
    pub decimals: u32,
    /// Characters per line, comments included.
    pub max_line: usize,
    pub comment: CommentStyle,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ProgramSpec {
    /// After the header comments, before the first `G0 Z<safe>`.
    pub preamble: Vec<String>,
    /// Before the spindle stop and the end word.
    pub postamble: Vec<String>,
    /// The end word, e.g. "M2".
    pub end: String,
}

impl ProgramSpec {
    /// The end word as (letter, number), e.g. ('M', 2.0); None for a hand-built spec with no word in `end`.
    #[must_use]
    pub fn end_word(&self) -> Option<(char, f64)> {
        let upper = self.end.to_uppercase();
        let (words, _) = scan_words(&upper);
        words.first().map(|w| (w.letter, w.value))
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct DwellSpec {
    /// With "{t}" for the dwell in `unit`.
    pub word: String,
    pub unit: DwellUnit,
}

impl DwellSpec {
    /// A dwell of `t` seconds in this dialect's unit.
    #[must_use]
    pub fn in_unit(&self, t: f64) -> f64 {
        match self.unit {
            DwellUnit::Milliseconds => t * 1000.0,
            DwellUnit::Seconds => t,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct SpindleSpec {
    /// With "{rpm}".
    pub on: String,
    pub off: String,
    /// Seconds to wait after `on`.
    pub spin_up_s: f64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ArcsSpec {
    /// G2/G3 in G17 with I J centres; R is never written.
    pub expressible: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct StrictReadSpec {
    pub g: Vec<f64>,
    pub m: Vec<f64>,
    /// The word letters allowed; P only with G4.
    pub letters: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct LenientReadSpec {
    /// G-words passed without a problem.
    pub pass_g: Vec<f64>,
    /// Letters dropped without a trace.
    pub ignore_letters: String,
}

/// One controller dialect (ADR 0013).
#[derive(Debug, Clone, PartialEq)]
pub struct Dialect {
    pub id: String,
    pub title: String,
    pub format: FormatSpec,
    pub program: ProgramSpec,
    pub dwell: DwellSpec,
    pub spindle: SpindleSpec,
    pub arcs: ArcsSpec,
    pub strict: StrictReadSpec,
    pub lenient: LenientReadSpec,
    pub provenance: ProvenanceMap,
}

impl Dialect {
    /// A dialect from its TOML text, checked against every rule of ADR 0013; the error names the first broken one.
    ///
    /// # Errors
    /// [`DialectError::Toml`] for text that is not TOML, [`DialectError::Invalid`] for a broken rule.
    pub fn from_toml(text: &str) -> Result<Self, DialectError> {
        read(text, None)
    }

    /// As [`Dialect::from_toml`], and the file's `id` must be `expected_id` (its file name).
    ///
    /// # Errors
    /// As [`Dialect::from_toml`], and [`DialectError::Invalid`] when the id differs.
    pub fn from_toml_with_id(text: &str, expected_id: &str) -> Result<Self, DialectError> {
        read(text, Some(expected_id))
    }
}

// ---------------------------------------------------------------- reading

fn bad<T>(msg: impl Into<String>) -> Result<T, DialectError> {
    Err(DialectError::Invalid(msg.into()))
}

/// Close enough to Python's `repr()` for the messages.
fn repr(v: &Value) -> String {
    match v {
        Value::String(s) => format!("{s:?}"),
        Value::Integer(i) => i.to_string(),
        Value::Float(f) => format!("{f:?}"),
        Value::Boolean(b) => if *b { "True" } else { "False" }.to_owned(),
        Value::Datetime(d) => d.to_string(),
        Value::Array(_) => "a list".to_owned(),
        Value::Table(_) => "a table".to_owned(),
    }
}

fn keys(
    where_: &str,
    raw: &Table,
    required: &[&str],
    optional: &[&str],
) -> Result<(), DialectError> {
    let mut unknown: Vec<&String> = raw
        .keys()
        .filter(|k| !required.contains(&k.as_str()) && !optional.contains(&k.as_str()))
        .collect();
    unknown.sort();
    if let Some(k) = unknown.first() {
        let expected: Vec<&str> = required.iter().chain(optional).copied().collect();
        return bad(format!(
            "{where_}: unknown key {k:?} (expected {})",
            expected.join(", ")
        ));
    }
    if let Some(k) = required.iter().find(|k| !raw.contains_key(**k)) {
        return bad(format!("{where_}: missing key {k:?}"));
    }
    Ok(())
}

/// `raw[key]` of a table whose keys `keys()` checked.
fn get<'a>(raw: &'a Table, key: &str) -> Result<&'a Value, DialectError> {
    raw.get(key)
        .ok_or_else(|| DialectError::Invalid(format!("missing key {key:?}")))
}

fn table<'a>(where_: &str, v: &'a Value) -> Result<&'a Table, DialectError> {
    match v {
        Value::Table(t) => Ok(t),
        _ => bad(format!("{where_} must be a table")),
    }
}

fn int(where_: &str, v: &Value) -> Result<i64, DialectError> {
    match v {
        Value::Integer(i) => Ok(*i),
        _ => bad(format!("{where_} must be a whole number, not {}", repr(v))),
    }
}

#[allow(clippy::cast_precision_loss)] // whole numbers in a dialect file are small G/M codes and seconds
fn number(where_: &str, v: &Value) -> Result<f64, DialectError> {
    match v {
        Value::Integer(i) => Ok(*i as f64),
        Value::Float(f) if f.is_finite() => Ok(*f),
        _ => bad(format!("{where_} must be a number, not {}", repr(v))),
    }
}

fn text<'a>(where_: &str, v: &'a Value) -> Result<&'a str, DialectError> {
    match v {
        Value::String(s) => Ok(s),
        _ => bad(format!("{where_} must be text, not {}", repr(v))),
    }
}

/// A string the writer copies into G-code: one non-empty line of printable ASCII (tab allowed). A control
/// character (`\v`, `\f`, `\x1c`-`\x1e`, ...) would be a line break to the reader (`split_lines`).
fn gcode_text(where_: &str, v: &Value) -> Result<String, DialectError> {
    let s = text(where_, v)?;
    let control = s.chars().any(|c| c.is_ascii_control() && c != '\t');
    if !s.is_ascii() || control || py_strip(s).is_empty() {
        return bad(format!(
            "{where_} must be one non-empty line of ASCII, not {s:?}"
        ));
    }
    Ok(s.to_owned())
}

fn numbers(where_: &str, v: &Value) -> Result<Vec<f64>, DialectError> {
    let Value::Array(items) = v else {
        return bad(format!("{where_} must be a list of numbers"));
    };
    items
        .iter()
        .enumerate()
        .map(|(i, x)| number(&format!("{where_}[{i}]"), x))
        .collect()
}

fn letters(where_: &str, v: &Value) -> Result<String, DialectError> {
    let s = text(where_, v)?;
    if !s.chars().all(|c| c.is_ascii_uppercase()) {
        return bad(format!(
            "{where_} must be upper-case letters A-Z only, not {s:?}"
        ));
    }
    Ok(s.to_owned())
}

/// `[(letter, value)]` of the words of a line as the reader sees them: comments gone, upper-cased.
fn words(line: &str) -> Vec<(char, f64)> {
    let upper = strip_comments(line).to_uppercase();
    scan_words(&upper)
        .0
        .iter()
        .map(|w| (w.letter, w.value))
        .collect()
}

fn valid_id(id: &str) -> bool {
    let mut chars = id.chars();
    chars
        .next()
        .is_some_and(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

fn provenance(raw: &Value) -> Result<ProvenanceMap, DialectError> {
    let mut out = ProvenanceMap::new();
    for (key, entry) in table("[provenance]", raw)? {
        let entry = match entry {
            Value::String(s) => {
                out.insert(
                    key.clone(),
                    Provenance {
                        note: s.clone(),
                        flag: None,
                    },
                );
                continue;
            }
            Value::Table(t) => t,
            _ => return bad(format!("provenance.{key} must be a table or a string")),
        };
        let mut unknown: Vec<&String> = entry
            .keys()
            .filter(|k| *k != "note" && *k != "flag")
            .collect();
        unknown.sort();
        if let Some(k) = unknown.first() {
            return bad(format!(
                "provenance.{key} has unknown key {k:?} (expected note, flag)"
            ));
        }
        let note = match entry.get("note") {
            None => String::new(),
            Some(Value::String(s)) => s.clone(),
            Some(_) => return bad(format!("provenance.{key}.note must be text")),
        };
        let flag = match entry.get("flag") {
            None => None,
            Some(v) => Some(v.as_str().and_then(ProvenanceFlag::parse).ok_or_else(|| {
                DialectError::Invalid(format!(
                    "provenance.{key}.flag must be \"VERIFY\" or \"ESTIMATE\", not {}",
                    repr(v)
                ))
            })?),
        };
        out.insert(key.clone(), Provenance { note, flag });
    }
    Ok(out)
}

#[allow(clippy::too_many_lines)] // one rule after the other, in the order of gcodile/dialect.py
fn read(source: &str, expected_id: Option<&str>) -> Result<Dialect, DialectError> {
    let raw: Table =
        toml::from_str(source).map_err(|e: toml::de::Error| DialectError::Toml(e.to_string()))?;
    keys(
        "dialect",
        &raw,
        &[
            "schema", "id", "title", "format", "program", "dwell", "spindle", "arcs", "read",
        ],
        &["provenance"],
    )?;
    let schema = get(&raw, "schema")?;
    if int("schema", schema)? != SCHEMA {
        return bad(format!("schema must be {SCHEMA}, not {}", repr(schema)));
    }
    let id = text("id", get(&raw, "id")?)?;
    if !valid_id(id) {
        return bad(format!(
            "id must be lower-case letters, digits, - and _, not {id:?}"
        ));
    }
    if let Some(expected) = expected_id
        && id != expected
    {
        return bad(format!(
            "id {id:?} does not match the file name {expected:?}"
        ));
    }
    let title = text("title", get(&raw, "title")?)?;
    if py_strip(title).is_empty() {
        return bad("title must not be empty");
    }

    // [arcs] first: the line floor depends on it
    let arcs_raw = table("[arcs]", get(&raw, "arcs")?)?;
    keys("[arcs]", arcs_raw, &["expressible"], &[])?;
    let expressible = match get(arcs_raw, "expressible")? {
        Value::Boolean(b) => *b,
        v => {
            return bad(format!(
                "arcs.expressible must be true or false, not {}",
                repr(v)
            ));
        }
    };

    let fmt_raw = table("[format]", get(&raw, "format")?)?;
    keys(
        "[format]",
        fmt_raw,
        &["decimals", "max_line", "comment"],
        &[],
    )?;
    let decimals = int("format.decimals", get(fmt_raw, "decimals")?)?;
    if !(1..=MAX_DECIMALS).contains(&decimals) {
        return bad(format!(
            "format.decimals must be from 1 to {MAX_DECIMALS}, not {decimals}"
        ));
    }
    let max_line = int("format.max_line", get(fmt_raw, "max_line")?)?;
    let floor = if expressible { FLOOR_ARCS } else { FLOOR_LINES };
    if max_line > MAX_LINE_CAP {
        return bad(format!(
            "format.max_line must be at most {MAX_LINE_CAP}, not {max_line}"
        ));
    }
    if max_line < floor {
        return bad(format!(
            "format.max_line must be at least {floor} (the longest move line the writer forms{}), not {max_line}",
            if expressible { " with arcs" } else { "" }
        ));
    }
    let comment = match text("format.comment", get(fmt_raw, "comment")?)? {
        "paren" => CommentStyle::Paren,
        "semicolon" => CommentStyle::Semicolon,
        other => {
            return bad(format!(
                "format.comment must be \"paren\" or \"semicolon\", not {other:?}"
            ));
        }
    };

    let read_raw = table("[read]", get(&raw, "read")?)?;
    keys("[read]", read_raw, &["strict", "lenient"], &[])?;
    let strict_raw = table("[read.strict]", get(read_raw, "strict")?)?;
    keys("[read.strict]", strict_raw, &["g", "m", "letters"], &[])?;
    let strict = StrictReadSpec {
        g: numbers("read.strict.g", get(strict_raw, "g")?)?,
        m: numbers("read.strict.m", get(strict_raw, "m")?)?,
        letters: letters("read.strict.letters", get(strict_raw, "letters")?)?,
    };
    if let Some(g) = strict.g.iter().find(|g| **g == 2.0 || **g == 3.0) {
        return bad(format!(
            "read.strict.g must not hold G{}: the strict reading stays arc-free",
            format_g(*g)
        ));
    }
    if let Some(c) = strict.letters.chars().find(|c| matches!(*c, 'I' | 'J')) {
        return bad(format!(
            "read.strict.letters must not hold {c}: the strict reading stays arc-free"
        ));
    }
    let lenient_raw = table("[read.lenient]", get(read_raw, "lenient")?)?;
    keys(
        "[read.lenient]",
        lenient_raw,
        &["pass_g", "ignore_letters"],
        &[],
    )?;
    let lenient = LenientReadSpec {
        pass_g: numbers("read.lenient.pass_g", get(lenient_raw, "pass_g")?)?,
        ignore_letters: letters(
            "read.lenient.ignore_letters",
            get(lenient_raw, "ignore_letters")?,
        )?,
    };
    let mut forbidden: Vec<char> = lenient
        .ignore_letters
        .chars()
        .filter(|c| IGNORE_FORBIDDEN.contains(*c))
        .collect();
    forbidden.sort_unstable();
    if let Some(c) = forbidden.first() {
        let mut all: Vec<char> = IGNORE_FORBIDDEN.chars().collect();
        all.sort_unstable();
        let all: Vec<String> = all.iter().map(char::to_string).collect();
        return bad(format!(
            "read.lenient.ignore_letters must not hold {c}: the reader never drops {} without a trace",
            all.join(" ")
        ));
    }

    let prog_raw = table("[program]", get(&raw, "program")?)?;
    keys(
        "[program]",
        prog_raw,
        &["preamble", "postamble", "end"],
        &[],
    )?;
    let mut lists: Vec<&[Value]> = Vec::with_capacity(2);
    for key in ["preamble", "postamble"] {
        match get(prog_raw, key)? {
            Value::Array(a) => lists.push(a.as_slice()),
            _ => return bad(format!("program.{key} must be a list of lines")),
        }
    }
    let lines = |name: &str, items: &[Value]| -> Result<Vec<String>, DialectError> {
        items
            .iter()
            .enumerate()
            .map(|(i, s)| gcode_text(&format!("program.{name}[{i}]"), s))
            .collect()
    };
    let preamble = lines("preamble", lists[0])?;
    let postamble = lines("postamble", lists[1])?;
    let pre_words: Vec<(char, f64)> = preamble.iter().flat_map(|l| words(l)).collect();
    for code in [21.0, 90.0] {
        if !pre_words.contains(&('G', code)) {
            return bad(format!(
                "program.preamble must set G{} (G21 and G90 come before the first move)",
                format_g(code)
            ));
        }
    }
    if pre_words.iter().any(|(l, _)| matches!(*l, 'X' | 'Y' | 'Z')) {
        return bad("program.preamble must not move: the first move is a vertical G0 Z<safe>");
    }
    for (code, why) in [(20.0, "inches"), (91.0, "relative moves")] {
        if pre_words.contains(&('G', code)) {
            return bad(format!(
                "program.preamble must not set G{} ({why}): gcodile writes mm and absolute",
                format_g(code)
            ));
        }
    }
    let end = gcode_text("program.end", get(prog_raw, "end")?)?;
    let end_upper = end.to_uppercase();
    let (end_words, end_left) = scan_words(&end_upper);
    let one_m =
        matches!(end_words.as_slice(), [w] if w.letter == 'M' && strict.m.contains(&w.value));
    if !one_m || !py_strip(&end_left).is_empty() {
        return bad(format!(
            "program.end must be one M word of read.strict.m, not {end:?}"
        ));
    }

    let dwell_raw = table("[dwell]", get(&raw, "dwell")?)?;
    keys("[dwell]", dwell_raw, &["word", "unit"], &[])?;
    let dwell_word = gcode_text("dwell.word", get(dwell_raw, "word")?)?;
    let unit = match text("dwell.unit", get(dwell_raw, "unit")?)? {
        "s" => DwellUnit::Seconds,
        "ms" => DwellUnit::Milliseconds,
        other => return bad(format!("dwell.unit must be \"s\" or \"ms\", not {other:?}")),
    };
    if !dwell_word.contains("{t}") {
        return bad(format!(
            "dwell.word must hold {{t}} for the dwell, not {dwell_word:?}"
        ));
    }

    let sp_raw = table("[spindle]", get(&raw, "spindle")?)?;
    keys("[spindle]", sp_raw, &["on", "off", "spin_up_s"], &[])?;
    let spindle = SpindleSpec {
        on: gcode_text("spindle.on", get(sp_raw, "on")?)?,
        off: gcode_text("spindle.off", get(sp_raw, "off")?)?,
        spin_up_s: number("spindle.spin_up_s", get(sp_raw, "spin_up_s")?)?,
    };
    if !spindle.on.contains("{rpm}") {
        return bad(format!(
            "spindle.on must hold {{rpm}} for the speed, not {:?}",
            spindle.on
        ));
    }
    if spindle.spin_up_s < 0.0 {
        return bad(format!(
            "spindle.spin_up_s must be 0 or more, not {}",
            format_g(spindle.spin_up_s)
        ));
    }

    let provenance = match raw.get("provenance") {
        Some(v) => provenance(v)?,
        None => ProvenanceMap::new(),
    };
    Ok(Dialect {
        id: id.to_owned(),
        title: title.to_owned(),
        format: FormatSpec {
            decimals: u32::try_from(decimals).unwrap_or(1),
            max_line: usize::try_from(max_line).unwrap_or(0),
            comment,
        },
        program: ProgramSpec {
            preamble,
            postamble,
            end,
        },
        dwell: DwellSpec {
            word: dwell_word,
            unit,
        },
        spindle,
        arcs: ArcsSpec { expressible },
        strict,
        lenient,
        provenance,
    })
}
