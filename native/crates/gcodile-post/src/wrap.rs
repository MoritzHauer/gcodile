//! Comment lines wrapped to the dialect's line limit, as `gcodile/post.py`'s `_short`, which uses Python's
//! `textwrap.wrap(text, width, break_on_hyphens=False)`; ported here with the defaults that call relies on
//! (tabs expanded to 8 columns, every whitespace character a space, whitespace dropped at line ends, a word longer
//! than the width split).

use gcodile_dialect::{CommentStyle, Dialect};

/// Python's `str.isspace()` for one character, close enough for comment text: Unicode white space plus the
/// separators `\x1c`-`\x1f`, which Python counts and Rust does not.
fn py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

/// Python's `chunk.strip() == ""`.
fn blank(chunk: &str) -> bool {
    chunk.chars().all(py_space)
}

/// `str.expandtabs(8)`, then each of `\t \n \x0b \x0c \r` replaced by a space (`TextWrapper._munge_whitespace`).
fn munge(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut col = 0usize;
    for c in text.chars() {
        match c {
            '\t' => {
                let n = 8 - col % 8;
                out.extend(std::iter::repeat_n(' ', n));
                col += n;
            }
            '\n' | '\r' => {
                out.push(' ');
                col = 0;
            }
            '\x0b' | '\x0c' => {
                out.push(' ');
                col += 1;
            }
            _ => {
                out.push(c);
                col += 1;
            }
        }
    }
    out
}

/// The munged text split into runs of spaces and runs of anything else (`re.split(r"( +)")`, empties dropped).
fn chunks(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut cur_space = false;
    for c in text.chars() {
        let space = c == ' ';
        if !cur.is_empty() && space != cur_space {
            out.push(std::mem::take(&mut cur));
        }
        cur_space = space;
        cur.push(c);
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn len(s: &str) -> usize {
    s.chars().count()
}

/// Python's `textwrap.wrap(text, width, break_on_hyphens=False)` (`TextWrapper._wrap_chunks`), `width >= 1`.
pub(crate) fn wrap(text: &str, width: usize) -> Vec<String> {
    let mut rev = chunks(&munge(text));
    rev.reverse();
    let mut lines: Vec<String> = Vec::new();
    while !rev.is_empty() {
        let mut cur: Vec<String> = Vec::new();
        let mut cur_len = 0usize;
        // whitespace at the start of a line goes, except on the first line
        if !lines.is_empty() && rev.last().is_some_and(|c| blank(c)) {
            rev.pop();
        }
        while let Some(chunk) = rev.last() {
            let l = len(chunk);
            if cur_len + l > width {
                break;
            }
            cur_len += l;
            cur.extend(rev.pop());
        }
        // a word longer than the whole width: as much of it as fits on this line, the rest stays for the next
        if let Some(chunk) = rev.pop() {
            if len(&chunk) > width {
                let space_left = width.saturating_sub(cur_len).max(usize::from(width < 1));
                let split = chunk
                    .char_indices()
                    .nth(space_left)
                    .map_or(chunk.len(), |(i, _)| i);
                cur.push(chunk[..split].to_owned());
                rev.push(chunk[split..].to_owned());
            } else {
                rev.push(chunk);
            }
        }
        if cur.last().is_some_and(|c| blank(c)) {
            cur.pop();
        }
        if !cur.is_empty() {
            lines.push(cur.concat());
        }
    }
    lines
}

/// `line` as `gcodile/post.py`'s `_short` writes it: a line in parentheses is a comment, written in the dialect's
/// style (`(text)` or `; text`, parentheses inside it turned into brackets) and wrapped onto several comment lines
/// when longer than `max_line`; any other line as it is. Calls `emit` per output line.
pub(crate) fn short<E>(
    line: &str,
    d: &Dialect,
    mut emit: impl FnMut(&str) -> Result<(), E>,
) -> Result<(), E> {
    if !(line.starts_with('(') && line.ends_with(')')) || line.len() < 2 {
        return emit(line);
    }
    let text = line[1..line.len() - 1].replace('(', "[").replace(')', "]");
    let max = d.format.max_line;
    let style = |part: &str| match d.format.comment {
        CommentStyle::Semicolon => format!("; {part}"),
        CommentStyle::Paren => format!("({part})"),
    };
    if len(&text) + 2 <= max {
        return emit(&style(&text));
    }
    for part in wrap(&text, max.saturating_sub(2).max(1)) {
        emit(&style(&part))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wraps_like_textwrap() {
        assert_eq!(wrap("aaa bbb ccc", 7), vec!["aaa bbb", "ccc"]);
        assert_eq!(wrap("aaa  bbb", 3), vec!["aaa", "bbb"]);
        assert_eq!(wrap("abcdefgh", 3), vec!["abc", "def", "gh"]);
        assert_eq!(wrap("ab abcdefgh", 5), vec!["ab ab", "cdefg", "h"]);
        assert_eq!(wrap("a-b-c d", 3), vec!["a-b", "-c", "d"]);
        assert_eq!(wrap("  lead", 10), vec!["  lead"]);
        assert!(wrap("   ", 10).is_empty());
        assert_eq!(wrap("x\ty", 20), vec!["x       y"]);
    }
}
