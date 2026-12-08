//! The number format of every G-code word (ADR 0013, "Number formatting is part of the contract").

use std::fmt::Write as _;

use crate::PostError;

/// `v` with `places` decimals as `gcodile/post.py`'s `_num`: the exact binary value rounded with ties to even (as
/// Python's `f"{v:.{places}f}"`), trailing zeros and then the dot stripped, and `-0` written as `0`. Not finite:
/// `nan`, `inf`, `-inf`, as Python writes them.
///
/// # Errors
/// [`PostError::Input`] for `places < 1` (at 0 decimals stripping the zeros would turn `10` into `1`).
pub fn num(v: f64, places: u32) -> Result<String, PostError> {
    if places < 1 {
        return Err(PostError::Input(format!(
            "number format: {places} decimals, at least 1 are needed"
        )));
    }
    let mut out = String::new();
    push_num(&mut out, v, places as usize);
    Ok(out)
}

/// Append `v` in the format of [`num`] to `out`; `places` is at least 1 (the caller checked).
pub(crate) fn push_num(out: &mut String, v: f64, places: usize) {
    if !v.is_finite() {
        out.push_str(if v.is_nan() {
            "nan"
        } else if v > 0.0 {
            "inf"
        } else {
            "-inf"
        });
        return;
    }
    let start = out.len();
    // std's fixed-point formatting rounds the exact binary value, ties to even, and writes a negative zero as -0.0
    let _ = write!(out, "{v:.places$}");
    // at least one decimal: there is a dot, so stripping zeros stops at it at the latest
    let kept = out[start..]
        .trim_end_matches('0')
        .trim_end_matches('.')
        .len();
    out.truncate(start + kept);
    if &out[start..] == "-0" {
        out.truncate(start);
        out.push('0');
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn n(v: f64, p: u32) -> String {
        num(v, p).expect("places >= 1")
    }

    #[test]
    fn strips_and_rounds_ties_to_even() {
        assert_eq!(n(10.0, 3), "10");
        assert_eq!(n(1.5, 3), "1.5");
        assert_eq!(n(0.0625, 3), "0.062");
        assert_eq!(n(0.1875, 3), "0.188");
        assert_eq!(n(-0.0, 3), "0");
        assert_eq!(n(-0.0004, 3), "0");
        assert!(num(1.0, 0).is_err());
    }
}
