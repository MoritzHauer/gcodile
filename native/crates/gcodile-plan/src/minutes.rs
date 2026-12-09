//! Run-time totals and the small texts around them, as Python computes them: `Built.minutes`, `Plan.tool_changes`,
//! `plan.minutes` and `check.checker_names`.
//!
//! The per-file run time itself (`check.estimate_minutes`) stays with the checker (`gcodile-verify`), which this crate
//! never reaches: it comes in as each file's `minutes`.

use std::collections::BTreeSet;

/// Python's built-in `sum` of floats as CPython 3.12 and later computes it: Neumaier's compensated sum, the compensation
/// added once at the end when it is non-zero and finite. `Built.minutes` is this sum of its files' minutes. On CPython
/// 3.11 (the package allows `>=3.11`) `sum` adds plainly left to right, so Python's total can differ in the last bit.
#[must_use]
pub fn python_sum(values: &[f64]) -> f64 {
    let mut sum = 0.0_f64;
    let mut c = 0.0_f64;
    for &x in values {
        let t = sum + x;
        if sum.abs() >= x.abs() {
            c += (sum - t) + x;
        } else {
            c += (x - t) + sum;
        }
        sum = t;
    }
    if c != 0.0 && c.is_finite() {
        sum += c;
    }
    sum
}

/// Cutter swaps in milling order (`Plan.tool_changes`): the first cutter is put in, not changed.
#[must_use]
pub fn tool_changes<S: AsRef<str>>(tool_ids: &[S]) -> usize {
    tool_ids
        .windows(2)
        .filter(|w| w[0].as_ref() != w[1].as_ref())
        .count()
}

/// A run time for the plan sheet (`gcodile/plan.py`'s `minutes`): one decimal under ten minutes, whole minutes from
/// ten on.
#[must_use]
pub fn format_minutes(m: f64) -> String {
    if m < 10.0 {
        format!("{m:.1} min")
    } else {
        format!("{m:.0} min")
    }
}

/// The checkers that judged a set of files, for a setup sheet (`check.checker_names`): the distinct non-empty names,
/// sorted and joined with `" and "`; `""` when none ran.
#[must_use]
pub fn checker_names<S: AsRef<str>>(names: &[S]) -> String {
    let set: BTreeSet<&str> = names
        .iter()
        .map(AsRef::as_ref)
        .filter(|n| !n.is_empty())
        .collect();
    set.into_iter().collect::<Vec<_>>().join(" and ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compensated_like_python() {
        assert_eq!(python_sum(&[0.1; 10]), 1.0);
        assert_eq!(python_sum(&[1e16, 1.0, -1e16]), 1.0);
        assert_eq!(python_sum(&[]), 0.0);
    }

    #[test]
    fn swaps_and_names() {
        assert_eq!(tool_changes(&["a", "a", "b", "a"]), 2);
        assert_eq!(tool_changes::<&str>(&[]), 0);
        assert_eq!(checker_names(&["b", "", "a", "b"]), "a and b");
        assert_eq!(format_minutes(9.96), "10.0 min");
        assert_eq!(format_minutes(10.5), "10 min");
    }
}
