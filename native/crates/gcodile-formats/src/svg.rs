//! The SVG reader, a port of `gcodile/formats/svg.py` (`read_svg`, `document`, `_walk`, `_subpaths`, `_path_d`).
//!
//! It understands path (all commands), rect, circle, ellipse, line, polyline, polygon, groups with fill/stroke
//! inheritance, `style` attributes and transforms. What it does not understand is reported in `problems`,
//! `warnings` and `notes`, never silently ignored. Curves are flattened by Python's rule: a cubic (a quadratic is
//! raised to one) gets `max(4, ceil(control polygon length / step))` segments, at most 2000, with `step` = 0.1 mm
//! in user units; an arc gets `max(4, trunc(|sweep| * max(rx, ry) / step))`, at most 2000; a circle or an ellipse
//! gets `max(16, trunc(2 pi max(rx, ry) / step))` points; a rounded corner of a rect gets 12 points.
//!
//! Where Python raises (a number that does not parse, a zero-sized viewBox, a number after `Z`, which loops
//! forever there) this reader adds a `problems` line and goes on, so a host never crashes on a bad file. The text of
//! an XML syntax error is the parser's own (`invalid SVG/XML: ...`) and differs from Python's.

use std::collections::BTreeMap;
use std::f64::consts::PI;

use gcodile_model::Point2;
use roxmltree::{Document, Node, ParsingOptions};
use serde::{Deserialize, Serialize};

use crate::FormatsError;
use crate::color::color;

/// The LightBurn cut colour: the default stroke colour that means "cut".
pub const CUT: &str = "#ff0000";
/// The LightBurn engrave colour.
pub const ENGRAVE: &str = "#000000";

/// Namespace of the `origin` and `size` attributes `gcodile/drawing.py` writes into an exported drawing.
const DRAWING_NS: &str = "https://github.com/MoritzHauer/cnc-gcodile";
const MM_PER_PX: f64 = 25.4 / 96.0;

const SKIP: &[&str] = &[
    "defs",
    "clipPath",
    "mask",
    "symbol",
    "marker",
    "pattern",
    "metadata",
    "title",
    "desc",
    "style",
    "linearGradient",
    "radialGradient",
    "filter",
];

const CLIP_WARNING: &str =
    "clipPath/mask used: vectors are NOT clipped by laser software, hidden parts get burned";

/// One flattened path of one element, in mm with Y up.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SubPath {
    pub points: Vec<Point2>,
    pub closed: bool,
    /// The element, for messages (`<path id=a>`).
    #[serde(rename = "where")]
    pub element: String,
}

/// An engraved fill: the subpaths of one element (even-odd) and the fill colour.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Fill {
    pub subpaths: Vec<SubPath>,
    pub color: String,
}

/// An engraved stroke: one subpath, its width in mm and its colour.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StrokeLine {
    pub path: SubPath,
    pub width: f64,
    pub color: String,
}

/// A white fill, which hides things only in image mode: `fills_before` is how many fills precede it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Knockout {
    pub fills_before: usize,
    pub subpaths: Vec<SubPath>,
}

/// A `<text>` element: font size in mm and the anchor in mm (Y up).
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct TextMark {
    pub size: f64,
    pub x: f64,
    pub y: f64,
}

/// What `read_svg` makes of a file (`SvgFile` in Python).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SvgFile {
    /// Document width in mm.
    pub width: f64,
    pub height: f64,
    /// Strokes in the cut colour.
    pub cuts: Vec<SubPath>,
    /// Engraved fills.
    pub fills: Vec<Fill>,
    /// Engraved strokes.
    pub lines: Vec<StrokeLine>,
    /// Things that make the file unsafe to judge.
    pub problems: Vec<String>,
    /// Things the laser software may treat differently.
    pub warnings: Vec<String>,
    pub notes: Vec<String>,
    /// How many white fills there are.
    pub white: usize,
    pub knockouts: Vec<Knockout>,
    pub texts: Vec<TextMark>,
    /// The cut colour the file was read with, lower case.
    pub cut_color: String,
}

/// The picture frame `gcodile/drawing.py` writes into an exported drawing (`gcodile:origin`, `gcodile:size`).
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Frame {
    /// The picture point at the page's bottom-left corner, from `gcodile:origin` or `data-gcodile-origin`.
    pub origin: Option<[f64; 2]>,
    /// The page size the drawing was exported with, from `gcodile:size`.
    pub size: Option<[f64; 2]>,
}

type P = [f64; 2];
type Mat = [[f64; 3]; 3];
type Style = BTreeMap<String, String>;

const IDENTITY: Mat = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];

fn mul(a: &Mat, b: &Mat) -> Mat {
    let mut out = [[0.0; 3]; 3];
    for (i, row) in out.iter_mut().enumerate() {
        for (j, cell) in row.iter_mut().enumerate() {
            *cell = a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j];
        }
    }
    out
}

fn apply(m: &Mat, p: P) -> P {
    [
        m[0][0] * p[0] + m[0][1] * p[1] + m[0][2],
        m[1][0] * p[0] + m[1][1] * p[1] + m[1][2],
    ]
}

fn local<'a>(node: Node<'a, '_>) -> &'a str {
    node.tag_name().name()
}

fn parse_doc(text: &str) -> Result<Document<'_>, roxmltree::Error> {
    // a DOCTYPE is common in files from Illustrator and older tools
    Document::parse_with_options(
        text,
        ParsingOptions {
            allow_dtd: true,
            ..ParsingOptions::default()
        },
    )
}

/// `read_svg(bytes)`: the text decoded as UTF-8 with invalid sequences replaced, as Python's `errors="replace"`.
#[must_use]
pub fn read_svg_bytes(bytes: &[u8], cut_color: &str) -> SvgFile {
    read_svg(&String::from_utf8_lossy(bytes), cut_color)
}

/// Read an SVG document. `cut_color` is the stroke colour that means "cut" ([`CUT`] for the laser files).
#[must_use]
pub fn read_svg(text: &str, cut_color: &str) -> SvgFile {
    let cut = cut_color.to_lowercase();
    let doc = match parse_doc(text) {
        Ok(d) => d,
        Err(e) => {
            let mut f = SvgFile::empty(0.0, 0.0, &cut);
            f.problems.push(format!("invalid SVG/XML: {e}"));
            return f;
        }
    };
    let root = doc.root_element();
    let d = document(root);
    let mut f = SvgFile::empty(d.width, d.height, &cut);
    if let Some(p) = d.problem {
        f.problems.push(p);
    }
    if root.attribute("width").is_none_or(str::is_empty)
        || matches!(d.unit.as_str(), "" | "px" | "pt" | "%")
    {
        let unit = if d.unit.is_empty() {
            "no units"
        } else {
            d.unit.as_str()
        };
        f.warnings.push(format!(
            "document size in {unit}: the scale depends on the importer's DPI (72 vs 96). Use mm."
        ));
    }
    let base: Style = [
        ("fill", "#000000"),
        ("stroke", "none"),
        ("stroke-width", "1"),
        ("display", "inline"),
        ("visibility", "visible"),
        ("font-size", "16"),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_owned(), v.to_owned()))
    .collect();
    walk(root, &d.matrix, &base, &mut f, &cut);
    if !f.warnings.iter().any(|w| w == CLIP_WARNING)
        && doc
            .descendants()
            .any(|n| n.is_element() && matches!(local(n), "clipPath" | "mask"))
    {
        f.warnings.push(CLIP_WARNING.to_owned()); // also one inside <defs>, which the walk skips
    }
    f
}

impl SvgFile {
    fn empty(width: f64, height: f64, cut_color: &str) -> Self {
        Self {
            width,
            height,
            cuts: Vec::new(),
            fills: Vec::new(),
            lines: Vec::new(),
            problems: Vec::new(),
            warnings: Vec::new(),
            notes: Vec::new(),
            white: 0,
            knockouts: Vec::new(),
            texts: Vec::new(),
            cut_color: cut_color.to_owned(),
        }
    }
}

/// The picture frame of an exported drawing (`gcodile/drawing.py`'s `origin`, without the notes).
///
/// # Errors
/// The text is not XML, the root element is not `<svg>`, or `gcodile:origin` / `gcodile:size` holds two items that
/// are not numbers.
pub fn read_frame(text: &str) -> Result<Frame, FormatsError> {
    let doc = parse_doc(text).map_err(|e| FormatsError::NotSvg(e.to_string()))?;
    let root = doc.root_element();
    if local(root) != "svg" {
        return Err(FormatsError::NotSvg(
            "the root element is not <svg>".to_owned(),
        ));
    }
    let attr = |ns: bool, name: &str| -> Option<String> {
        let v = if ns {
            root.attribute((DRAWING_NS, name))
        } else {
            root.attribute(name)
        };
        v.filter(|s| !s.is_empty()).map(str::to_owned)
    };
    let pair = |v: Option<String>, what: &str| -> Result<Option<[f64; 2]>, FormatsError> {
        let Some(v) = v else { return Ok(None) };
        let items: Vec<&str> = v.split_whitespace().collect();
        if items.len() != 2 {
            return Ok(None);
        }
        let num = |s: &str| {
            s.parse::<f64>()
                .map_err(|_| FormatsError::NotSvg(format!("{what} is not two numbers: '{v}'")))
        };
        Ok(Some([num(items[0])?, num(items[1])?]))
    };
    let origin = attr(true, "origin").or_else(|| attr(false, "data-gcodile-origin"));
    Ok(Frame {
        origin: pair(origin, "gcodile:origin")?,
        size: pair(attr(true, "size"), "gcodile:size")?,
    })
}

// ---------------------------------------------------------------- lengths, units, document

fn unit_factor(unit: &str) -> Option<f64> {
    Some(match unit {
        "mm" => 1.0,
        "cm" => 10.0,
        "in" => 25.4,
        "pt" => 25.4 / 72.0,
        "pc" => 25.4 / 6.0,
        "px" | "" => MM_PER_PX,
        _ => return None,
    })
}

/// `_length`: a number and its unit text, `\s*([-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*([a-z%]*)\s*` as a whole.
fn length(v: Option<&str>) -> (Option<f64>, String) {
    let Some(v) = v.filter(|s| !s.is_empty()) else {
        return (None, String::new());
    };
    let b = v.trim().as_bytes();
    let mut i = 0;
    if matches!(b.first(), Some(b'-' | b'+')) {
        i += 1;
    }
    let digits_from = i;
    while i < b.len() && (b[i].is_ascii_digit() || b[i] == b'.') {
        i += 1;
    }
    if i == digits_from {
        return (None, String::new());
    }
    if i < b.len() && matches!(b[i], b'e' | b'E') {
        let mut j = i + 1;
        if j < b.len() && matches!(b[j], b'-' | b'+') {
            j += 1;
        }
        let from = j;
        while j < b.len() && b[j].is_ascii_digit() {
            j += 1;
        }
        if j > from {
            i = j;
        }
    }
    let number = &v.trim()[..i];
    let rest = v.trim()[i..].trim_start();
    if !rest.bytes().all(|c| c.is_ascii_lowercase() || c == b'%') {
        return (None, String::new());
    }
    match number.parse::<f64>() {
        Ok(n) => (Some(n), rest.to_owned()),
        Err(_) => (None, String::new()),
    }
}

/// `_number`: a length in user units (a unit other than px converts to px).
fn number(v: Option<&str>) -> f64 {
    let (n, unit) = length(v);
    let scale = match (unit_factor(&unit), unit.is_empty()) {
        (Some(f), false) => f / MM_PER_PX,
        _ => 1.0,
    };
    n.unwrap_or(0.0) * scale
}

struct DocumentInfo {
    width: f64,
    height: f64,
    matrix: Mat,
    unit: String,
    problem: Option<String>,
}

/// Width and height in mm, the matrix from user units to mm with Y up, and the unit of the width.
fn document(root: Node) -> DocumentInfo {
    let (w, wu) = length(root.attribute("width"));
    let (h, hu) = length(root.attribute("height"));
    let vb: Option<Vec<f64>> = root
        .attribute("viewBox")
        .unwrap_or("")
        .split(|c: char| c.is_whitespace() || c == ',')
        .filter(|s| !s.is_empty())
        .map(|s| s.parse::<f64>().ok())
        .collect::<Option<Vec<f64>>>()
        .filter(|v| !v.is_empty());
    let factor = |unit: &str| unit_factor(unit).unwrap_or(MM_PER_PX);
    let mut problem = None;
    let (width, height, base) = match vb.as_deref() {
        Some([x0, y0, vw, vh]) if *vw != 0.0 && *vh != 0.0 => {
            let width = match w {
                Some(w) if w != 0.0 => w * factor(&wu),
                _ => vw * 25.4 / 96.0,
            };
            let height = match h {
                Some(h) if h != 0.0 => h * factor(&hu),
                _ => vh * 25.4 / 96.0,
            };
            let base = [
                [width / vw, 0.0, -x0 * width / vw],
                [0.0, height / vh, -y0 * height / vh],
                [0.0, 0.0, 1.0],
            ];
            (width, height, base)
        }
        other => {
            if matches!(other, Some([_, _, vw, vh]) if *vw == 0.0 || *vh == 0.0) {
                problem = Some("viewBox with a zero width or height is not understood".to_owned());
            }
            let width = w.unwrap_or(0.0) * factor(&wu);
            let height = h.unwrap_or(0.0) * factor(&hu);
            let base = [
                [MM_PER_PX, 0.0, 0.0],
                [0.0, MM_PER_PX, 0.0],
                [0.0, 0.0, 1.0],
            ];
            (width, height, base)
        }
    };
    let flip = [[1.0, 0.0, 0.0], [0.0, -1.0, height], [0.0, 0.0, 1.0]]; // document Y down -> Y up
    DocumentInfo {
        width,
        height,
        matrix: mul(&flip, &base),
        unit: wu,
        problem,
    }
}

// ---------------------------------------------------------------- the walk

fn walk(el: Node, m: &Mat, style: &Style, f: &mut SvgFile, cut: &str) {
    for child in el.children().filter(Node::is_element) {
        let tag = local(child);
        if SKIP.contains(&tag) {
            if matches!(tag, "clipPath" | "mask") {
                f.warnings.push(CLIP_WARNING.to_owned());
            }
            if tag == "style" {
                f.warnings.push(
                    "CSS <style> rules are not read here: colours set by classes are not checked"
                        .to_owned(),
                );
            }
            continue;
        }
        let mut st = style.clone();
        st.extend(own_style(child));
        let mm = match child.attribute("transform").filter(|t| !t.is_empty()) {
            Some(t) => mul(m, &transform(t, f)),
            None => *m,
        };
        if st.get("display").map(String::as_str) == Some("none")
            || matches!(
                st.get("visibility").map(String::as_str),
                Some("hidden" | "collapse")
            )
        {
            f.warnings.push(format!(
                "hidden <{tag}>: most laser software still cuts or engraves it"
            ));
        }
        match tag {
            "g" | "a" | "switch" | "svg" => walk(child, &mm, &st, f, cut),
            "text" => {
                f.warnings
                    .push("<text> element: convert text to paths (fonts differ between machines)".to_owned());
                let [x, y] = apply(&mm, [number(child.attribute("x")), number(child.attribute("y"))]);
                let scale_y = mm[0][1].hypot(mm[1][1]); // the font size runs along the text's y axis
                let size = number(st.get("font-size").map(String::as_str)) * scale_y;
                if size > 0.0 {
                    // a keyword size (medium, larger) is not judged
                    f.texts.push(TextMark { size, x, y });
                }
            }
            "image" => f
                .notes
                .push("embedded raster image: engraved as an image; check it on its own".to_owned()),
            "use" => f.warnings.push(
                "<use> clone: some importers drop clones, and this reader does not follow them; unlink it"
                    .to_owned(),
            ),
            "path" | "rect" | "circle" | "ellipse" | "line" | "polyline" | "polygon" => {
                shape(child, tag, &mm, &st, f, cut);
            }
            "title" | "desc" => {}
            _ => f.notes.push(format!("<{tag}> ignored")),
        }
    }
}

fn shape(el: Node, tag: &str, mm: &Mat, st: &Style, f: &mut SvgFile, cut: &str) {
    let det = mm[0][0] * mm[1][1] - mm[0][1] * mm[1][0];
    let mm_per_unit = match det.abs().sqrt() {
        0.0 => 1.0,
        s => s,
    };
    let mut subs = subpaths(el, tag, mm, f, mm_per_unit);
    if subs.is_empty() {
        return;
    }
    let get = |k: &str| st.get(k).map(String::as_str);
    let stroke = color(get("stroke"));
    let fill = color(get("fill"));
    let where_ = match el.attribute("id").filter(|s| !s.is_empty()) {
        Some(id) => format!("<{tag} id={id}>"),
        None => format!("<{tag}>"),
    };
    for s in &mut subs {
        s.element.clone_from(&where_);
    }
    let sw = number(Some(get("stroke-width").unwrap_or("1"))) * mm_per_unit;
    if stroke.as_deref() == Some(cut) {
        if let Some(fill) = fill.as_deref().filter(|c| *c != "#ffffff") {
            f.warnings.push(format!(
                "cut shape {where_} also has a fill ({fill}): it may be engraved as well"
            ));
        }
        if sw > 0.25 {
            f.notes.push(format!(
                "cut stroke {sw:.2} mm wide in {where_}: some drivers only cut hairlines (<= 0.1 mm)"
            ));
        }
        f.cuts.extend(subs);
        return;
    }
    match fill.as_deref() {
        Some("#ffffff") => {
            f.white += 1;
            f.knockouts.push(Knockout {
                fills_before: f.fills.len(),
                subpaths: subs.clone(),
            });
        }
        Some(c) if !matches!(tag, "line" | "polyline") => f.fills.push(Fill {
            subpaths: subs.clone(),
            color: c.to_owned(),
        }),
        _ => {}
    }
    if let Some(stroke) = stroke {
        for s in subs {
            f.lines.push(StrokeLine {
                path: s,
                width: sw,
                color: stroke.clone(),
            });
        }
    }
}

/// The presentation attributes of one element, then its `style` declarations over them.
fn own_style(el: Node) -> Style {
    let mut out = Style::new();
    for k in [
        "fill",
        "stroke",
        "stroke-width",
        "display",
        "visibility",
        "fill-rule",
        "font-size",
    ] {
        if let Some(v) = el.attribute(k) {
            out.insert(k.to_owned(), v.to_owned());
        }
    }
    for decl in el.attribute("style").unwrap_or("").split(';') {
        if let Some((k, v)) = decl.split_once(':') {
            out.insert(k.trim().to_owned(), v.trim().to_owned());
        }
    }
    out
}

fn numbers(args: &str) -> Option<Vec<f64>> {
    args.trim()
        .split(|c: char| c.is_whitespace() || c == ',')
        .filter(|s| !s.is_empty())
        .map(|s| s.parse::<f64>().ok())
        .collect()
}

/// `_transform`: the `name(args)` items of a transform list, multiplied left to right. One that is not understood
/// is a problem and is left out.
fn transform(text: &str, f: &mut SvgFile) -> Mat {
    let mut m = IDENTITY;
    for (name, args) in transform_items(text) {
        let t = numbers(args).and_then(|a| transform_matrix(name, &a));
        match t {
            Some(t) => m = mul(&m, &t),
            None => f
                .problems
                .push(format!("transform {name}({args}) not understood")),
        }
    }
    m
}

fn transform_matrix(name: &str, a: &[f64]) -> Option<Mat> {
    Some(match (name, a.len()) {
        ("matrix", 6) => [[a[0], a[2], a[4]], [a[1], a[3], a[5]], [0.0, 0.0, 1.0]],
        ("translate", 1..) => [
            [1.0, 0.0, a[0]],
            [0.0, 1.0, a.get(1).copied().unwrap_or(0.0)],
            [0.0, 0.0, 1.0],
        ],
        ("scale", 1..) => [
            [a[0], 0.0, 0.0],
            [0.0, a.get(1).copied().unwrap_or(a[0]), 0.0],
            [0.0, 0.0, 1.0],
        ],
        ("rotate", 1..) => {
            let (s, c) = a[0].to_radians().sin_cos();
            let t = [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]];
            if a.len() == 3 {
                let to = [[1.0, 0.0, a[1]], [0.0, 1.0, a[2]], [0.0, 0.0, 1.0]];
                let back = [[1.0, 0.0, -a[1]], [0.0, 1.0, -a[2]], [0.0, 0.0, 1.0]];
                mul(&mul(&to, &t), &back)
            } else {
                t
            }
        }
        ("skewX", 1..) => [
            [1.0, a[0].to_radians().tan(), 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        ("skewY", 1..) => [
            [1.0, 0.0, 0.0],
            [a[0].to_radians().tan(), 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        _ => return None,
    })
}

/// `re.findall(r"(\w+)\s*\(([^)]*)\)", text)`.
fn transform_items(text: &str) -> Vec<(&str, &str)> {
    let word = |c: char| c.is_alphanumeric() || c == '_';
    let mut out = Vec::new();
    let mut i = 0;
    while i < text.len() {
        let Some(c) = text[i..].chars().next() else {
            break;
        };
        if !word(c) {
            i += c.len_utf8();
            continue;
        }
        let end = text[i..]
            .find(|c: char| !word(c))
            .map_or(text.len(), |n| i + n);
        let rest = text[end..].trim_start();
        match rest
            .strip_prefix('(')
            .and_then(|r| r.find(')').map(|n| &r[..n]))
        {
            Some(args) => {
                out.push((&text[i..end], args));
                // continue after the closing parenthesis
                let open = text.len() - rest.len();
                i = open + 1 + args.len() + 1;
            }
            None => i = end,
        }
    }
    out
}

// ---------------------------------------------------------------- shapes

fn subpaths(el: Node, tag: &str, m: &Mat, f: &mut SvgFile, mm_per_unit: f64) -> Vec<SubPath> {
    let g = |k: &str, d: f64| el.attribute(k).map_or(d, |v| number(Some(v)));
    let step = 0.1 / mm_per_unit; // in user units
    let mut raw: Vec<(Vec<P>, bool)> = Vec::new();
    match tag {
        "path" => raw = path_d(el.attribute("d").unwrap_or(""), step, f),
        "rect" => {
            let (x, y, w, h) = (g("x", 0.0), g("y", 0.0), g("width", 0.0), g("height", 0.0));
            let (rx0, ry0) = (g("rx", -1.0), g("ry", -1.0));
            let rx = if rx0 < 0.0 { ry0 } else { rx0 };
            let ry = if ry0 < 0.0 { rx0 } else { ry0 };
            let rx = rx.max(0.0).min(w / 2.0);
            let ry = ry.max(0.0).min(h / 2.0);
            if rx > 0.0 && ry > 0.0 {
                let mut pts = Vec::new();
                for (cx, cy, a0) in [
                    (x + w - rx, y + ry, -90.0_f64),
                    (x + w - rx, y + h - ry, 0.0),
                    (x + rx, y + h - ry, 90.0),
                    (x + rx, y + ry, 180.0),
                ] {
                    for t in linspace(a0.to_radians(), (a0 + 90.0).to_radians(), 12, true) {
                        pts.push([cx + rx * t.cos(), cy + ry * t.sin()]);
                    }
                }
                raw.push((pts, true));
            } else if w > 0.0 && h > 0.0 {
                raw.push((vec![[x, y], [x + w, y], [x + w, y + h], [x, y + h]], true));
            }
        }
        "circle" | "ellipse" => {
            let (cx, cy) = (g("cx", 0.0), g("cy", 0.0));
            let (rx, ry) = if tag == "circle" {
                (g("r", 0.0), g("r", 0.0))
            } else {
                (g("rx", 0.0), g("ry", 0.0))
            };
            let n = 16.max((2.0 * PI * rx.max(ry) / step) as usize);
            if rx > 0.0 && ry > 0.0 {
                let pts = linspace(0.0, 2.0 * PI, n, false)
                    .into_iter()
                    .map(|a| [cx + rx * a.cos(), cy + ry * a.sin()])
                    .collect();
                raw.push((pts, true));
            }
        }
        "line" => raw.push((
            vec![[g("x1", 0.0), g("y1", 0.0)], [g("x2", 0.0), g("y2", 0.0)]],
            false,
        )),
        _ => match numbers(el.attribute("points").unwrap_or("")) {
            Some(v) => {
                let pts: Vec<P> = v.as_chunks::<2>().0.to_vec();
                if pts.len() >= 2 {
                    raw.push((pts, tag == "polygon"));
                }
            }
            None => f.problems.push(format!(
                "points of <{tag}> not understood: '{}'",
                el.attribute("points").unwrap_or("")
            )),
        },
    }
    let mut out = Vec::new();
    for (pts, mut closed) in raw {
        let mut p: Vec<P> = pts.iter().map(|&q| apply(m, q)).collect();
        let (first, last) = (p[0], p[p.len() - 1]);
        let gap = (last[0] - first[0]).hypot(last[1] - first[1]);
        if !closed && p.len() > 2 && gap < 0.05 {
            closed = true; // ends on its start: closed, as a laser sees it
        }
        if closed && p.len() > 1 && gap < 1e-9 {
            p.pop();
        }
        if p.len() >= 2 {
            out.push(SubPath {
                points: p.into_iter().map(|[x, y]| Point2::new(x, y)).collect(),
                closed,
                element: String::new(),
            });
        }
    }
    out
}

/// `np.linspace(start, stop, num, endpoint)`: `i * step + start`, and `stop` itself as the last one if `endpoint`.
pub(crate) fn linspace(start: f64, stop: f64, num: usize, endpoint: bool) -> Vec<f64> {
    let div = if endpoint { num.saturating_sub(1) } else { num };
    let step = if div > 0 {
        (stop - start) / div as f64
    } else {
        0.0
    };
    let mut v: Vec<f64> = (0..num).map(|i| i as f64 * step + start).collect();
    if endpoint && num > 1 {
        v[num - 1] = stop;
    }
    v
}

// ---------------------------------------------------------------- path data

enum Tok {
    Cmd(char),
    Num(f64),
}

/// `TOKEN.findall`: a command letter or a number; any other character is skipped.
fn tokenize(d: &str) -> Vec<Tok> {
    let b = d.as_bytes();
    let digits = |mut i: usize| {
        while i < b.len() && b[i].is_ascii_digit() {
            i += 1;
        }
        i
    };
    let mut out = Vec::new();
    let mut i = 0;
    while i < b.len() {
        let c = b[i];
        if b"MmZzLlHhVvCcSsQqTtAa".contains(&c) {
            out.push(Tok::Cmd(c as char));
            i += 1;
            continue;
        }
        let start = i;
        let mut j = i;
        if matches!(b[j], b'-' | b'+') {
            j += 1;
        }
        let int_end = digits(j);
        let end = if int_end < b.len() && b[int_end] == b'.' && digits(int_end + 1) > int_end + 1 {
            digits(int_end + 1) // \d*\.\d+
        } else if int_end > j {
            if int_end < b.len() && b[int_end] == b'.' {
                int_end + 1
            } else {
                int_end
            } // \d+\.?
        } else {
            i += 1; // no number here
            continue;
        };
        let mut end = end;
        if end < b.len() && matches!(b[end], b'e' | b'E') {
            let mut k = end + 1;
            if k < b.len() && matches!(b[k], b'-' | b'+') {
                k += 1;
            }
            let k2 = digits(k);
            if k2 > k {
                end = k2;
            }
        }
        // the slice holds only ASCII, which always parses
        out.push(Tok::Num(d[start..end].parse::<f64>().unwrap_or(0.0)));
        i = end;
    }
    out
}

struct PathState {
    subs: Vec<(Vec<P>, bool)>,
    cur: Vec<P>,
}

impl PathState {
    fn flush(&mut self, closed: bool) {
        if self.cur.len() >= 2 {
            self.subs.push((std::mem::take(&mut self.cur), closed));
        } else {
            self.cur.clear();
        }
    }
}

fn add(a: P, b: P) -> P {
    [a[0] + b[0], a[1] + b[1]]
}

fn path_d(d: &str, step: f64, f: &mut SvgFile) -> Vec<(Vec<P>, bool)> {
    let toks = tokenize(d);
    let mut st = PathState {
        subs: Vec::new(),
        cur: Vec::new(),
    };
    if let Err(e) = path_walk(&toks, step, &mut st) {
        let head: String = d.chars().take(60).collect();
        f.problems
            .push(format!("path data not understood ({e}): '{head}'"));
    }
    st.flush(false);
    st.subs
}

fn path_walk(toks: &[Tok], step: f64, st: &mut PathState) -> Result<(), String> {
    let mut pos: P = [0.0, 0.0];
    let mut start = pos;
    // the previous C/S or Q/T control point and which kind it was
    let mut last_ctrl: Option<(P, char)> = None;
    let mut cmd: Option<char> = None;
    let mut i = 0;
    while i < toks.len() {
        let mut fresh = false;
        if let Tok::Cmd(c) = toks[i] {
            cmd = Some(c);
            fresh = true;
            i += 1;
        }
        let cmd_char = cmd.ok_or("number before a command")?;
        let rel = cmd_char.is_ascii_lowercase();
        let c = cmd_char.to_ascii_uppercase();
        let base = if rel { pos } else { [0.0, 0.0] };
        let mut nums = |k: usize| -> Result<Vec<f64>, String> {
            let mut vals = Vec::with_capacity(k);
            while vals.len() < k {
                match toks.get(i) {
                    Some(Tok::Num(n)) => {
                        vals.push(*n);
                        i += 1;
                    }
                    _ => return Err("missing numbers".to_owned()),
                }
            }
            Ok(vals)
        };
        if c == 'Z' {
            if !fresh {
                return Err("number after Z".to_owned()); // Python loops forever here
            }
            st.flush(true);
            pos = start;
            last_ctrl = None;
            continue;
        }
        if c == 'M' {
            st.flush(false);
            let v = nums(2)?;
            let p = add([v[0], v[1]], base);
            pos = p;
            start = p;
            st.cur = vec![p];
            cmd = Some(if rel { 'l' } else { 'L' }); // further pairs are line-tos
            last_ctrl = None;
            continue;
        }
        if st.cur.is_empty() {
            st.cur = vec![pos];
        }
        match c {
            'L' | 'H' | 'V' => {
                let p = match c {
                    'L' => {
                        let v = nums(2)?;
                        add([v[0], v[1]], base)
                    }
                    'H' => [nums(1)?[0] + base[0], pos[1]],
                    _ => [pos[0], nums(1)?[0] + base[1]],
                };
                st.cur.push(p);
                pos = p;
                last_ctrl = None;
            }
            'C' | 'S' => {
                let (c1, c2, p) = if c == 'C' {
                    let v = nums(6)?;
                    (
                        add([v[0], v[1]], base),
                        add([v[2], v[3]], base),
                        add([v[4], v[5]], base),
                    )
                } else {
                    let v = nums(4)?;
                    let c1 = match last_ctrl {
                        Some((q, 'c')) => [2.0 * pos[0] - q[0], 2.0 * pos[1] - q[1]],
                        _ => pos,
                    };
                    (c1, add([v[0], v[1]], base), add([v[2], v[3]], base))
                };
                st.cur.extend(bezier([pos, c1, c2, p], step));
                pos = p;
                last_ctrl = Some((c2, 'c'));
            }
            'Q' | 'T' => {
                let (q, p) = if c == 'Q' {
                    let v = nums(4)?;
                    (add([v[0], v[1]], base), add([v[2], v[3]], base))
                } else {
                    let v = nums(2)?;
                    let p = add([v[0], v[1]], base);
                    let q = match last_ctrl {
                        Some((q, 'q')) => [2.0 * pos[0] - q[0], 2.0 * pos[1] - q[1]],
                        _ => pos,
                    };
                    (q, p)
                };
                let third = 2.0 / 3.0;
                let c1 = [
                    pos[0] + third * (q[0] - pos[0]),
                    pos[1] + third * (q[1] - pos[1]),
                ];
                let c2 = [p[0] + third * (q[0] - p[0]), p[1] + third * (q[1] - p[1])];
                st.cur.extend(bezier([pos, c1, c2, p], step));
                pos = p;
                last_ctrl = Some((q, 'q'));
            }
            'A' => {
                let v = nums(7)?;
                let p = add([v[5], v[6]], base);
                st.cur.extend(arc(
                    pos,
                    p,
                    v[0].abs(),
                    v[1].abs(),
                    v[2],
                    v[3] != 0.0,
                    v[4] != 0.0,
                    step,
                ));
                pos = p;
                last_ctrl = None;
            }
            _ => return Err(format!("command {cmd_char}")),
        }
    }
    Ok(())
}

/// The flattening rule of a curve of length `len`: `max(4, ceil(len / step))` segments, at most 2000 (the DXF reader
/// shares it).
pub(crate) fn segments(len: f64, step: f64) -> usize {
    4.max((len / step).ceil() as usize).min(2000)
}

/// A cubic Bezier as the points after its start (`_bezier`).
fn bezier(p: [P; 4], step: f64) -> Vec<P> {
    let mut len = 0.0;
    for w in p.windows(2) {
        len += (w[1][0] - w[0][0]).hypot(w[1][1] - w[0][1]);
    }
    let n = segments(len, step);
    linspace(0.0, 1.0, n + 1, true)
        .into_iter()
        .skip(1)
        .map(|t| {
            let u = 1.0 - t;
            let k = [u * u * u, 3.0 * u * u * t, 3.0 * u * t * t, t * t * t];
            [
                k[0] * p[0][0] + k[1] * p[1][0] + k[2] * p[2][0] + k[3] * p[3][0],
                k[0] * p[0][1] + k[1] * p[1][1] + k[2] * p[2][1] + k[3] * p[3][1],
            ]
        })
        .collect()
}

/// `np.allclose(a, b)` for two points: `|a - b| <= 1e-8 + 1e-5 |b|` on both axes.
fn allclose(a: P, b: P) -> bool {
    (0..2).all(|k| (a[k] - b[k]).abs() <= 1e-8 + 1e-5 * b[k].abs())
}

/// An SVG elliptical arc (endpoint parameterisation, SVG spec F.6.5) as the points after `p0` (`_arc`).
#[allow(
    clippy::too_many_arguments,
    clippy::many_single_char_names,
    clippy::similar_names
)]
fn arc(p0: P, p1: P, rx: f64, ry: f64, phi: f64, large: bool, sweep: bool, step: f64) -> Vec<P> {
    if rx == 0.0 || ry == 0.0 || allclose(p0, p1) {
        return vec![p1];
    }
    let (mut rx, mut ry) = (rx, ry);
    let (s, c) = phi.to_radians().sin_cos();
    let (dx, dy) = ((p0[0] - p1[0]) / 2.0, (p0[1] - p1[1]) / 2.0);
    let (x1, y1) = (c * dx + s * dy, -s * dx + c * dy);
    let lam = x1 * x1 / (rx * rx) + y1 * y1 / (ry * ry);
    if lam > 1.0 {
        rx *= lam.sqrt();
        ry *= lam.sqrt();
    }
    // Python's `rx ** 2 * ry ** 2 - ...`: the squares first. After the radii scale up `num` cancels to ~0, so
    // `((rx * rx) * ry) * ry` (another rounding) would move `k` by 1e-8.
    let (rx2, ry2, x12, y12) = (rx * rx, ry * ry, x1 * x1, y1 * y1);
    let num = rx2 * ry2 - rx2 * y12 - ry2 * x12;
    let den = rx2 * y12 + ry2 * x12;
    let mut k = if den == 0.0 {
        0.0
    } else {
        (num / den).max(0.0).sqrt()
    };
    if large == sweep {
        k = -k;
    }
    let (cx1, cy1) = (k * rx * y1 / ry, -k * ry * x1 / rx);
    let cx = c * cx1 - s * cy1 + (p0[0] + p1[0]) / 2.0;
    let cy = s * cx1 + c * cy1 + (p0[1] + p1[1]) / 2.0;
    let ang = |ux: f64, uy: f64, vx: f64, vy: f64| (ux * vy - uy * vx).atan2(ux * vx + uy * vy);
    let (ax, ay) = ((x1 - cx1) / rx, (y1 - cy1) / ry);
    let t0 = ang(1.0, 0.0, ax, ay);
    let mut dt = ang(ax, ay, (-x1 - cx1) / rx, (-y1 - cy1) / ry);
    if !sweep && dt > 0.0 {
        dt -= 2.0 * PI;
    } else if sweep && dt < 0.0 {
        dt += 2.0 * PI;
    }
    let n = 4.max(((dt.abs() * rx.max(ry) / step) as usize).min(2000));
    let mut out: Vec<P> = linspace(0.0, 1.0, n + 1, true)
        .into_iter()
        .skip(1)
        .map(|u| {
            let t = t0 + dt * u;
            let (x, y) = (rx * t.cos(), ry * t.sin());
            [c * x - s * y + cx, s * x + c * y + cy]
        })
        .collect();
    if let Some(last) = out.last_mut() {
        *last = p1;
    }
    out
}
