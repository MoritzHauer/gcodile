//! A cheaper `hypot` with the same float, on WebAssembly.
//!
//! On `wasm32` the std `hypot` is the correctly rounded one of `compiler_builtins`, which goes through a software
//! `fma` and a 128-bit multiply: several hundred WebAssembly operators for one call, which was about 10 G of the
//! 16 G fuel of the checker on the B2 V-carving. [`hypot`] gets the same correctly rounded float from a few dozen
//! operators and takes the std one only where it cannot show that its float is the correctly rounded one.
//!
//! [`Hypot::hypot_exact`] is that on `wasm32` and plain `f64::hypot` elsewhere: the system libm's `hypot` (glibc's
//! is not correctly rounded: it is one ulp off the correct float in about 1 of 10^5 calls) stays what the native
//! results, the Python parity and the goldens were made with.

/// `a * a` as the pair `(p, e)` with `p + e == a * a` exactly (Dekker's product, no `fma`). `a` must be below 2^400
/// and not so small that `e` would be subnormal.
#[inline]
fn square(a: f64) -> (f64, f64) {
    const SPLIT: f64 = 134_217_729.0; // 2^27 + 1
    let c = SPLIT * a;
    let hi = c - (c - a);
    let lo = a - hi;
    let p = a * a;
    (p, ((hi * hi - p) + 2.0 * hi * lo) + lo * lo)
}

/// `hypot(x, y)`, the correctly rounded value, as std gives it.
///
/// With `a >= b` the larger and smaller magnitude, `a * a + b * b` is summed exactly as `t + lo` (`t` the rounded
/// sum, `lo` its error and the squares' errors, to 2^-105 of `t`), `h = sqrt(t)` is the correctly rounded root, and
/// `h * h` is taken exactly too: the true root is
/// `h + c` with `c = (t - h * h + lo) / (2 h)` to a relative error far below 2^-50. It rounds to `h` or one of its
/// neighbours, which `c` decides unless it is within 1e-9 spacings of a midpoint; every other case (that margin, an
/// overflow or underflow of the squares, a non-finite input, a power of two) is std's.
#[inline]
#[must_use]
pub fn hypot(x: f64, y: f64) -> f64 {
    certified(x, y).unwrap_or_else(|| x.hypot(y))
}

/// [`hypot`]'s float where it can show that it is the correctly rounded one.
#[inline]
fn certified(x: f64, y: f64) -> Option<f64> {
    let (mut a, mut b) = (x.abs(), y.abs());
    if a < b {
        core::mem::swap(&mut a, &mut b);
    }
    // a >= b; NaN fails every comparison below and ends in std's answer
    if !(a < 1e100 && a > 1e-100) {
        return None;
    }
    if b < a * 9.0e-10 {
        // b * b / (2 a) < a * 2^-61: the root is below half a spacing above a
        return Some(a);
    }
    let (p1, e1) = square(a);
    let (p2, e2) = square(b);
    // p1 >= p2: the exact sum t + f
    let t = p1 + p2;
    let f = p2 - (t - p1);
    let lo = f + (e1 + e2);
    let h = t.sqrt();
    let (hh, hl) = square(h);
    let c = ((t - hh) - hl + lo) / (2.0 * h);
    // the true root is h + c, with |c| below 0.75 spacings of floats at h (h is the root of the rounded sum t, which
    // is off by up to half a spacing of t): it rounds to the float whose spacing it is nearest, unless it is within
    // 1e-9 spacings of a midpoint
    let bits = h.to_bits();
    if bits << 12 == 0 {
        return None; // a power of two: the spacing below is half
    }
    let spacing = f64::from_bits(((bits >> 52) - 52) << 52);
    let r = c / spacing;
    let m = 1e-9;
    if r.abs() < 0.5 - m {
        Some(h)
    } else if r > 0.5 + m && r < 1.5 - m {
        Some(f64::from_bits(bits + 1))
    } else if r < -0.5 - m && r > -1.5 + m {
        Some(f64::from_bits(bits - 1))
    } else {
        None
    }
}

/// `x.hypot(y)` as the float the std method gives, by [`hypot`].
pub trait Hypot {
    /// `self.hypot(other)`, the same float, cheaper where the std one is a software routine.
    fn hypot_exact(self, other: f64) -> f64;
}

impl Hypot for f64 {
    #[inline]
    fn hypot_exact(self, other: f64) -> f64 {
        #[cfg(target_arch = "wasm32")]
        {
            hypot(self, other)
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            self.hypot(other)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// xorshift, so the test needs no crate
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }
        /// A random mantissa and a random exponent over what a mill uses (about 1e-9 to 1e4), either sign.
        fn float(&mut self) -> f64 {
            let m = 1.0 + (self.next() >> 12) as f64 / (1u64 << 52) as f64;
            let e = (self.next() % 50) as i32 - 30;
            let v = m * 2f64.powi(e);
            if self.next() & 1 == 0 { v } else { -v }
        }
    }

    /// floor(sqrt(n))
    fn isqrt(n: u128) -> u128 {
        if n < 2 {
            return n;
        }
        let mut x = 1u128 << (n.ilog2() / 2 + 1);
        loop {
            let y = (x + n / x) / 2;
            if y >= x {
                return x;
            }
            x = y;
        }
    }

    /// The correctly rounded `hypot` of two floats from integer arithmetic (`None` where the squares do not fit).
    fn reference(x: f64, y: f64) -> Option<f64> {
        let split = |v: f64| {
            let b = v.abs().to_bits();
            let (e, m) = ((b >> 52) as i32, b & ((1 << 52) - 1));
            (e.max(1) - 1075, if e == 0 { m } else { m | (1 << 52) })
        };
        let ((ex, mx), (ey, my)) = (split(x), split(y));
        let (lo, hi) = if ex <= ey {
            ((ex, mx), (ey, my))
        } else {
            ((ey, my), (ex, mx))
        };
        let shift = u32::try_from(hi.0 - lo.0).ok().filter(|&d| d <= 3)?;
        // (m_hi * 2^shift)^2 + m_lo^2, in units of 2^(2 * lo.0)
        let s = (u128::from(hi.1) << shift).pow(2) + u128::from(lo.1).pow(2);
        // scaled by 4^k so that the root has about 60 bits, 7 or more below the 53 kept
        let k = (120u32.saturating_sub(128 - s.leading_zeros())) / 2;
        let s = s << (2 * k);
        let r = isqrt(s);
        let exact = r * r == s;
        // r has up to 61 bits; keep 53 of them, rounding to nearest even with the sticky bit
        let drop = (128 - r.leading_zeros()).saturating_sub(53);
        let (mut q, rest, half) = (
            r >> drop,
            r & ((1u128 << drop) - 1),
            1u128 << drop.saturating_sub(1),
        );
        if drop > 0 && (rest > half || (rest == half && (!exact || q & 1 == 1))) {
            q += 1;
        }
        // q * 2^(drop + lo.0): exact in f64 (q has at most 54 bits after the carry, a power of two then)
        Some(q as f64 * 2f64.powi(drop as i32 + lo.0 - k as i32))
    }

    #[test]
    fn is_the_correctly_rounded_hypot() {
        let mut rng = Rng(0x9E37_79B9_7F4A_7C15);
        let (mut checked, mut certified_n) = (0u64, 0u64);
        for _ in 0..4_000_000 {
            let x = rng.float();
            // pairs of about one size most of the time, and some far apart
            let y = if rng.next().is_multiple_of(4) {
                rng.float() * 1e-5
            } else {
                x * (0.01 + (rng.next() % 1000) as f64 * 0.003)
            };
            if let Some(want) = reference(x, y) {
                checked += 1;
                if let Some(got) = certified(x, y) {
                    certified_n += 1;
                    assert_eq!(got.to_bits(), want.to_bits(), "{x:e} {y:e}");
                }
            }
        }
        assert!(
            checked > 1_000_000 && certified_n * 10_000 > checked * 9_990,
            "{checked} {certified_n}"
        );
    }

    #[test]
    fn exact_squares_and_edges_keep_the_std_answer() {
        for (x, y, want) in [
            (3.0, 4.0, 5.0),
            (-6.0, 8.0, 10.0),
            (0.0, 2.5, 2.5),
            (0.0, 0.0, 0.0),
            (5.0, 12.0, 13.0),
        ] {
            assert_eq!(hypot(x, y), want);
        }
        for (x, y) in [
            (f64::NAN, 1.0),
            (f64::INFINITY, f64::NAN),
            (1e300, 1e300),
            (1e-300, 2e-300),
            (5e-324, 5e-324),
            (f64::MAX, f64::MAX),
        ] {
            let (a, b) = (hypot(x, y), x.hypot(y));
            assert!(
                a.to_bits() == b.to_bits() || (a.is_nan() && b.is_nan()),
                "{x:e} {y:e}"
            );
        }
    }
}
