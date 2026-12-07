//! The bits of Python's string handling the reader depends on, so both readers see the same lines and words:
//! `str.splitlines`, `str.strip`, the comment pattern `\(.*?\)|;.*` and the word pattern
//! `([A-Z])\s*([-+]?[0-9]*\.?[0-9]+)` of `gcodile/dialect.py` (`WORD`). Both take ASCII digits only, so a word
//! with another decimal digit (e.g. `X١`) is not understood by either reader.

/// Python's `str.isspace()` (and `\s` in a `str` pattern): Rust's whitespace plus the separators U+001C..U+001F.
pub(crate) fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Python's `str.strip()`.
pub(crate) fn py_strip(s: &str) -> &str {
    s.trim_matches(py_space)
}

/// The line boundaries of Python's `str.splitlines()`; `\r\n` is one.
fn is_line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\u{b}'
            | '\u{c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// Python's `str.splitlines()`: no line breaks kept, no empty last line after a final break.
pub(crate) fn split_lines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        if !is_line_break(c) {
            continue;
        }
        lines.push(&text[start..i]);
        start = i + c.len_utf8();
        if c == '\r' && chars.peek().is_some_and(|&(_, n)| n == '\n') {
            chars.next();
            start += 1;
        }
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// `re.sub(r"\(.*?\)|;.*", "", line)`: a `(...)` comment and everything from a `;` gone. A `(` with no `)`
/// after it is not a comment and stays.
pub(crate) fn strip_comments(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    while let Some(i) = rest.find(['(', ';']) {
        out.push_str(&rest[..i]);
        if rest[i..].starts_with(';') {
            return out;
        }
        if let Some(j) = rest[i + 1..].find(')') {
            rest = &rest[i + 1 + j + 1..];
        } else {
            out.push('(');
            rest = &rest[i + 1..];
        }
    }
    out.push_str(rest);
    out
}

/// One G-code word: its letter, its number as written, and that number's value.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Word<'a> {
    pub letter: char,
    pub text: &'a str,
    pub value: f64,
}

/// `WORD.findall(line)` and `WORD.sub("", line)` (not stripped) in one pass.
pub(crate) fn scan_words(line: &str) -> (Vec<Word<'_>>, String) {
    let mut words = Vec::new();
    let mut leftover = String::new();
    let mut p = 0;
    while let Some(c) = line[p..].chars().next() {
        if let Some((start, end)) = word_at(line, p) {
            let text = &line[start..end];
            words.push(Word {
                letter: c,
                text,
                value: text.parse().unwrap_or(f64::NAN),
            });
            p = end;
        } else {
            leftover.push(c);
            p += c.len_utf8();
        }
    }
    (words, leftover)
}

/// Where the word pattern matches at byte `p`: (start, end) of its number, or None. Like the regex with its
/// backtracking: `\d*\.?\d+` takes a fraction only when a digit follows the point, else the digits before it.
fn word_at(line: &str, p: usize) -> Option<(usize, usize)> {
    let bytes = line.as_bytes();
    if !bytes.get(p)?.is_ascii_uppercase() {
        return None;
    }
    let rest = &line[p + 1..];
    let start = p + 1 + (rest.len() - rest.trim_start_matches(py_space).len());
    let mut q = start;
    if matches!(bytes.get(q), Some(b'+' | b'-')) {
        q += 1;
    }
    let digits = |from: usize| {
        bytes
            .get(from..)
            .map_or(0, |b| b.iter().take_while(|b| b.is_ascii_digit()).count())
    };
    let int_end = q + digits(q);
    if bytes.get(int_end) == Some(&b'.') {
        let frac = digits(int_end + 1);
        if frac > 0 {
            return Some((start, int_end + 1 + frac));
        }
    }
    (int_end > q).then_some((start, int_end))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splitlines_like_python() {
        assert_eq!(split_lines(""), Vec::<&str>::new());
        assert_eq!(split_lines("a\n"), vec!["a"]);
        assert_eq!(split_lines("a\n\nb"), vec!["a", "", "b"]);
        assert_eq!(
            split_lines("a\r\nb\rc\u{2028}d\u{c}"),
            vec!["a", "b", "c", "d"]
        );
        assert_eq!(split_lines("\n"), vec![""]);
    }

    #[test]
    fn comments_like_the_regex() {
        assert_eq!(strip_comments("G0 (a) X1 ; b (c)"), "G0  X1 ");
        assert_eq!(strip_comments("G0 (open X1"), "G0 (open X1");
        assert_eq!(strip_comments("G0 (open ; X1"), "G0 (open ");
        assert_eq!(strip_comments("(a)(b)G1"), "G1");
    }

    #[test]
    fn words_like_the_regex() {
        let (w, left) = scan_words("G1X-1.5 Y .5Z3. F+7 GX");
        let got: Vec<(char, &str)> = w.iter().map(|w| (w.letter, w.text)).collect();
        let want = vec![
            ('G', "1"),
            ('X', "-1.5"),
            ('Y', ".5"),
            ('Z', "3"),
            ('F', "+7"),
        ];
        assert_eq!(got, want);
        assert_eq!(left, " .  GX");
        assert_eq!(w[2].value, 0.5);
        assert_eq!(py_strip("\u{1f} a \u{a0}"), "a");
    }
}
