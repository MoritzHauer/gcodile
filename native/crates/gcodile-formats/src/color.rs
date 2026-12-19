//! Colour strings as `gcodile/formats/svg.py`'s `_color` reads them: `#rrggbb` lower case, or the lower-cased text
//! when it is not a colour that reader knows.
//!
//! Python resolves names with matplotlib's `to_hex`. This port knows the forms that matter in SVG files: `#rgb`,
//! `#rgba`, `#rrggbb`, `#rrggbbaa` (the alpha is dropped, as `to_hex` does), the 148 CSS names, matplotlib's one-letter
//! base colours, `tab:` names and `C0`-`C9`, and a gray level `0..1` as text. matplotlib's `xkcd:` names are not
//! known: they come back lower-cased like any unknown text.

/// The CSS colour names (matplotlib `CSS4_COLORS`).
const CSS: &[(&str, u32)] = &[
    ("aliceblue", 0xf0f8ff),
    ("antiquewhite", 0xfaebd7),
    ("aqua", 0x00ffff),
    ("aquamarine", 0x7fffd4),
    ("azure", 0xf0ffff),
    ("beige", 0xf5f5dc),
    ("bisque", 0xffe4c4),
    ("black", 0x000000),
    ("blanchedalmond", 0xffebcd),
    ("blue", 0x0000ff),
    ("blueviolet", 0x8a2be2),
    ("brown", 0xa52a2a),
    ("burlywood", 0xdeb887),
    ("cadetblue", 0x5f9ea0),
    ("chartreuse", 0x7fff00),
    ("chocolate", 0xd2691e),
    ("coral", 0xff7f50),
    ("cornflowerblue", 0x6495ed),
    ("cornsilk", 0xfff8dc),
    ("crimson", 0xdc143c),
    ("cyan", 0x00ffff),
    ("darkblue", 0x00008b),
    ("darkcyan", 0x008b8b),
    ("darkgoldenrod", 0xb8860b),
    ("darkgray", 0xa9a9a9),
    ("darkgreen", 0x006400),
    ("darkgrey", 0xa9a9a9),
    ("darkkhaki", 0xbdb76b),
    ("darkmagenta", 0x8b008b),
    ("darkolivegreen", 0x556b2f),
    ("darkorange", 0xff8c00),
    ("darkorchid", 0x9932cc),
    ("darkred", 0x8b0000),
    ("darksalmon", 0xe9967a),
    ("darkseagreen", 0x8fbc8f),
    ("darkslateblue", 0x483d8b),
    ("darkslategray", 0x2f4f4f),
    ("darkslategrey", 0x2f4f4f),
    ("darkturquoise", 0x00ced1),
    ("darkviolet", 0x9400d3),
    ("deeppink", 0xff1493),
    ("deepskyblue", 0x00bfff),
    ("dimgray", 0x696969),
    ("dimgrey", 0x696969),
    ("dodgerblue", 0x1e90ff),
    ("firebrick", 0xb22222),
    ("floralwhite", 0xfffaf0),
    ("forestgreen", 0x228b22),
    ("fuchsia", 0xff00ff),
    ("gainsboro", 0xdcdcdc),
    ("ghostwhite", 0xf8f8ff),
    ("gold", 0xffd700),
    ("goldenrod", 0xdaa520),
    ("gray", 0x808080),
    ("green", 0x008000),
    ("greenyellow", 0xadff2f),
    ("grey", 0x808080),
    ("honeydew", 0xf0fff0),
    ("hotpink", 0xff69b4),
    ("indianred", 0xcd5c5c),
    ("indigo", 0x4b0082),
    ("ivory", 0xfffff0),
    ("khaki", 0xf0e68c),
    ("lavender", 0xe6e6fa),
    ("lavenderblush", 0xfff0f5),
    ("lawngreen", 0x7cfc00),
    ("lemonchiffon", 0xfffacd),
    ("lightblue", 0xadd8e6),
    ("lightcoral", 0xf08080),
    ("lightcyan", 0xe0ffff),
    ("lightgoldenrodyellow", 0xfafad2),
    ("lightgray", 0xd3d3d3),
    ("lightgreen", 0x90ee90),
    ("lightgrey", 0xd3d3d3),
    ("lightpink", 0xffb6c1),
    ("lightsalmon", 0xffa07a),
    ("lightseagreen", 0x20b2aa),
    ("lightskyblue", 0x87cefa),
    ("lightslategray", 0x778899),
    ("lightslategrey", 0x778899),
    ("lightsteelblue", 0xb0c4de),
    ("lightyellow", 0xffffe0),
    ("lime", 0x00ff00),
    ("limegreen", 0x32cd32),
    ("linen", 0xfaf0e6),
    ("magenta", 0xff00ff),
    ("maroon", 0x800000),
    ("mediumaquamarine", 0x66cdaa),
    ("mediumblue", 0x0000cd),
    ("mediumorchid", 0xba55d3),
    ("mediumpurple", 0x9370db),
    ("mediumseagreen", 0x3cb371),
    ("mediumslateblue", 0x7b68ee),
    ("mediumspringgreen", 0x00fa9a),
    ("mediumturquoise", 0x48d1cc),
    ("mediumvioletred", 0xc71585),
    ("midnightblue", 0x191970),
    ("mintcream", 0xf5fffa),
    ("mistyrose", 0xffe4e1),
    ("moccasin", 0xffe4b5),
    ("navajowhite", 0xffdead),
    ("navy", 0x000080),
    ("oldlace", 0xfdf5e6),
    ("olive", 0x808000),
    ("olivedrab", 0x6b8e23),
    ("orange", 0xffa500),
    ("orangered", 0xff4500),
    ("orchid", 0xda70d6),
    ("palegoldenrod", 0xeee8aa),
    ("palegreen", 0x98fb98),
    ("paleturquoise", 0xafeeee),
    ("palevioletred", 0xdb7093),
    ("papayawhip", 0xffefd5),
    ("peachpuff", 0xffdab9),
    ("peru", 0xcd853f),
    ("pink", 0xffc0cb),
    ("plum", 0xdda0dd),
    ("powderblue", 0xb0e0e6),
    ("purple", 0x800080),
    ("rebeccapurple", 0x663399),
    ("red", 0xff0000),
    ("rosybrown", 0xbc8f8f),
    ("royalblue", 0x4169e1),
    ("saddlebrown", 0x8b4513),
    ("salmon", 0xfa8072),
    ("sandybrown", 0xf4a460),
    ("seagreen", 0x2e8b57),
    ("seashell", 0xfff5ee),
    ("sienna", 0xa0522d),
    ("silver", 0xc0c0c0),
    ("skyblue", 0x87ceeb),
    ("slateblue", 0x6a5acd),
    ("slategray", 0x708090),
    ("slategrey", 0x708090),
    ("snow", 0xfffafa),
    ("springgreen", 0x00ff7f),
    ("steelblue", 0x4682b4),
    ("tan", 0xd2b48c),
    ("teal", 0x008080),
    ("thistle", 0xd8bfd8),
    ("tomato", 0xff6347),
    ("turquoise", 0x40e0d0),
    ("violet", 0xee82ee),
    ("wheat", 0xf5deb3),
    ("white", 0xffffff),
    ("whitesmoke", 0xf5f5f5),
    ("yellow", 0xffff00),
    ("yellowgreen", 0x9acd32),
];

/// matplotlib's Tableau colours, in the order of the default cycle (`C0`..`C9`).
const TAB: &[(&str, u32)] = &[
    ("tab:blue", 0x1f77b4),
    ("tab:orange", 0xff7f0e),
    ("tab:green", 0x2ca02c),
    ("tab:red", 0xd62728),
    ("tab:purple", 0x9467bd),
    ("tab:brown", 0x8c564b),
    ("tab:pink", 0xe377c2),
    ("tab:gray", 0x7f7f7f),
    ("tab:olive", 0xbcbd22),
    ("tab:cyan", 0x17becf),
];

/// matplotlib's base colours (`to_hex` of `(0, 0.5, 0)` and `(0.75, ...)` rounds to these bytes).
const BASE: &[(&str, u32)] = &[
    ("b", 0x0000ff),
    ("g", 0x008000),
    ("r", 0xff0000),
    ("c", 0x00bfbf),
    ("m", 0xbf00bf),
    ("y", 0xbfbf00),
    ("k", 0x000000),
    ("w", 0xffffff),
];

fn hex(v: u32) -> String {
    format!("#{v:06x}")
}

/// `None` for none/transparent/empty (no paint); else the `#rrggbb` form or the lower-cased text.
pub(crate) fn color(v: Option<&str>) -> Option<String> {
    let v = v?;
    let v = v.trim();
    if matches!(v, "none" | "transparent" | "") {
        return None;
    }
    if let Some(c) = rgb_function(v) {
        return Some(c);
    }
    Some(to_hex(v).unwrap_or_else(|| v.to_lowercase()))
}

/// `rgb(r, g, b)` with plain or percent numbers (`%` multiplies by 2.55, as Python does), rounded half to even.
fn rgb_function(v: &str) -> Option<String> {
    let inner = v.strip_prefix("rgb(")?.strip_suffix(')')?;
    let parts: Vec<&str> = inner.split(',').collect();
    if parts.len() != 3 {
        return None;
    }
    let mut out = String::from("#");
    for part in parts {
        let part = part.trim();
        let (num, pct) = part.strip_suffix('%').map_or((part, false), |n| (n, true));
        if num.is_empty() || !num.chars().all(|c| c.is_ascii_digit() || c == '.') {
            return None;
        }
        let value: f64 = num.parse().ok()?;
        let value = value * if pct { 2.55 } else { 1.0 };
        let byte = value.round_ties_even().min(255.0);
        out.push_str(&format!("{:02x}", byte as u8));
    }
    Some(out)
}

fn lookup(table: &[(&str, u32)], name: &str) -> Option<u32> {
    table.iter().find(|(n, _)| *n == name).map(|(_, v)| *v)
}

/// matplotlib's `to_hex(v)` as far as this port knows it; `None` where matplotlib raises `ValueError`.
fn to_hex(v: &str) -> Option<String> {
    // C0..C9: the default colour cycle (case sensitive)
    if let [b'C', d @ b'0'..=b'9'] = v.as_bytes() {
        return Some(hex(TAB[usize::from(d - b'0')].1));
    }
    // a one-letter name is looked up as written; longer names also lower-cased
    let named = if v.chars().count() == 1 {
        lookup(BASE, v)
    } else {
        let lower = v.to_lowercase();
        lookup(CSS, &lower).or_else(|| lookup(TAB, &lower))
    };
    if let Some(n) = named {
        return Some(hex(n));
    }
    if let Some(digits) = v.strip_prefix('#') {
        if digits.is_empty() || !digits.chars().all(|c| c.is_ascii_hexdigit()) {
            return None;
        }
        let d = digits.to_ascii_lowercase();
        return match d.len() {
            6 | 8 => Some(format!("#{}", &d[..6])),
            3 | 4 => {
                let mut s = String::from("#");
                for c in d.chars().take(3) {
                    s.push(c);
                    s.push(c);
                }
                Some(s)
            }
            _ => None,
        };
    }
    // a gray level between 0 and 1
    let level: f64 = v.parse().ok()?;
    if !(0.0..=1.0).contains(&level) {
        return None;
    }
    let byte = (level * 255.0).round_ties_even() as u8;
    Some(format!("#{byte:02x}{byte:02x}{byte:02x}"))
}

#[cfg(test)]
mod tests {
    use super::color;

    #[test]
    fn paint_none() {
        for v in [None, Some("none"), Some(" transparent "), Some("")] {
            assert_eq!(color(v), None);
        }
    }

    #[test]
    fn hex_forms() {
        assert_eq!(color(Some("#F00")).as_deref(), Some("#ff0000"));
        assert_eq!(color(Some("#FF0000")).as_deref(), Some("#ff0000"));
        assert_eq!(color(Some("#ff000080")).as_deref(), Some("#ff0000"));
        assert_eq!(color(Some("#f008")).as_deref(), Some("#ff0000"));
    }

    #[test]
    fn rgb_function_rounds_half_to_even() {
        assert_eq!(color(Some("rgb(255, 0, 0)")).as_deref(), Some("#ff0000"));
        // 100 % is 100 * 2.55 = 254.99999999999997, which rounds to 255
        assert_eq!(color(Some("rgb(100%,0%,0%)")).as_deref(), Some("#ff0000"));
        // 50 % is 50 * 2.55 = 127.49999999999999 in floating point, so it rounds down
        assert_eq!(color(Some("rgb(50%,0,300)")).as_deref(), Some("#7f00ff"));
        // exact ties round to even: 126.5 -> 126, 127.5 -> 128
        assert_eq!(
            color(Some("rgb(126.5,127.5,0)")).as_deref(),
            Some("#7e8000")
        );
    }

    #[test]
    fn names() {
        assert_eq!(color(Some("Red")).as_deref(), Some("#ff0000"));
        assert_eq!(color(Some("cornflowerblue")).as_deref(), Some("#6495ed"));
        assert_eq!(color(Some("r")).as_deref(), Some("#ff0000"));
        assert_eq!(color(Some("g")).as_deref(), Some("#008000"));
        assert_eq!(color(Some("tab:blue")).as_deref(), Some("#1f77b4"));
        assert_eq!(color(Some("C3")).as_deref(), Some("#d62728"));
        assert_eq!(color(Some("0.5")).as_deref(), Some("#808080"));
    }

    #[test]
    fn unknown_text_is_lower_cased() {
        assert_eq!(color(Some("URL(#Grad)")).as_deref(), Some("url(#grad)"));
        assert_eq!(color(Some("R")).as_deref(), Some("r"));
        assert_eq!(color(Some("#12")).as_deref(), Some("#12"));
        assert_eq!(color(Some("2")).as_deref(), Some("2"));
    }

    #[test]
    fn css_table_is_sorted() {
        assert!(super::CSS.windows(2).all(|w| w[0].0 < w[1].0));
        assert_eq!(super::CSS.len(), 148);
    }
}
