// SPDX-License-Identifier: MIT
// Sort and binary heap that reproduce a reference library's output order, including the order of equal
// keys, written in a clean room from a behavioural specification (no reference source was consulted).

//! An unstable sort and a binary max-heap whose treatment of equal elements is fixed.
//!
//! Any correct sort or heap would order distinct keys the same way, but equal keys can come out in many
//! orders. GEOS's STR tree sorts its nodes by envelope centre, and its nearest-facet search and the inscribed
//! circle's cell search pull from priority queues; ties under those comparators are common. Which of the tied
//! nodes, pairs or cells comes first decides the tree's shape and which candidate GEOS sees first, and so the
//! exact vertices of the result. To match GEOS vertex for vertex, these routines leave ties in the same order
//! as the C++ standard library GEOS is built against.

/// Ranges of at most this many elements are left to the final insertion pass.
const SMALL_RUN: usize = 16;

/// Sorts `v` in place by `less`, a strict weak order. Not stable; equal elements end up in a fixed order.
pub(crate) fn sort<T: Copy>(v: &mut [T], less: &impl Fn(&T, &T) -> bool) {
    let n = v.len();
    if n < 2 {
        return;
    }
    let budget = 2 * n.ilog2() as usize;
    partition_phase(v, budget, less);
    insertion_phase(v, less);
}

/// Appends `value` to the max-heap held in `v`.
pub(crate) fn heap_push<T: Copy>(v: &mut Vec<T>, value: T, less: &impl Fn(&T, &T) -> bool) {
    v.push(value);
    let last = v.len() - 1;
    raise(v, last, 0, value, less);
}

/// Removes and returns the greatest element of the max-heap held in `v`, or `None` if it is empty.
pub(crate) fn heap_pop<T: Copy>(v: &mut Vec<T>, less: &impl Fn(&T, &T) -> bool) -> Option<T> {
    let top = *v.first()?;
    let len = v.len();
    if len > 1 {
        let moved = v[len - 1];
        v[len - 1] = top;
        sink_then_raise(v, 0, len - 1, moved, less);
    }
    v.pop();
    Some(top)
}

/// Quicksort with a median-of-three pivot down to runs of `SMALL_RUN`, falling back to heap sort once the
/// depth budget runs out. The right part is handled by recursion, the left part by the loop.
fn partition_phase<T: Copy>(v: &mut [T], mut budget: usize, less: &impl Fn(&T, &T) -> bool) {
    let mut end = v.len();
    while end > SMALL_RUN {
        if budget == 0 {
            heap_sort(&mut v[..end], less);
            return;
        }
        budget -= 1;
        let cut = split(&mut v[..end], less);
        partition_phase(&mut v[cut..end], budget, less);
        end = cut;
    }
}

/// Moves the median of positions 1, middle and last to position 0, partitions the rest around it and returns
/// the start of the upper part.
fn split<T: Copy>(w: &mut [T], less: &impl Fn(&T, &T) -> bool) -> usize {
    let len = w.len();
    let median = median_of_three(w, 1, len / 2, len - 1, less);
    w.swap(0, median);
    let pivot = w[0];
    let mut left = 1;
    let mut right = len;
    loop {
        while less(&w[left], &pivot) {
            left += 1;
        }
        right -= 1;
        while less(&pivot, &w[right]) {
            right -= 1;
        }
        if left >= right {
            return left;
        }
        w.swap(left, right);
        left += 1;
    }
}

/// The position among `a`, `b` and `c` that holds the median, found by the fixed comparison sequence.
fn median_of_three<T: Copy>(
    w: &[T],
    a: usize,
    b: usize,
    c: usize,
    less: &impl Fn(&T, &T) -> bool,
) -> usize {
    if less(&w[a], &w[b]) {
        if less(&w[b], &w[c]) {
            b
        } else if less(&w[a], &w[c]) {
            c
        } else {
            a
        }
    } else if less(&w[a], &w[c]) {
        a
    } else if less(&w[b], &w[c]) {
        c
    } else {
        b
    }
}

/// The final pass: a guarded insertion sort over the first run, then unguarded insertion of every later
/// element (the partition phase guarantees a smaller-or-equal element to its left).
fn insertion_phase<T: Copy>(v: &mut [T], less: &impl Fn(&T, &T) -> bool) {
    let head = v.len().min(SMALL_RUN);
    for i in 1..head {
        let x = v[i];
        if less(&x, &v[0]) {
            v.copy_within(0..i, 1);
            v[0] = x;
        } else {
            slide_left(v, i, less);
        }
    }
    for i in head..v.len() {
        slide_left(v, i, less);
    }
}

/// Moves the element at `i` left past every greater element; it stops behind its equals.
fn slide_left<T: Copy>(v: &mut [T], i: usize, less: &impl Fn(&T, &T) -> bool) {
    let x = v[i];
    let mut hole = i;
    while less(&x, &v[hole - 1]) {
        v[hole] = v[hole - 1];
        hole -= 1;
    }
    v[hole] = x;
}

/// Heap sort of the whole slice `w`.
fn heap_sort<T: Copy>(w: &mut [T], less: &impl Fn(&T, &T) -> bool) {
    build_heap(w, less);
    for last in (1..w.len()).rev() {
        let moved = w[last];
        w[last] = w[0];
        sink_then_raise(w, 0, last, moved, less);
    }
}

/// Arranges `w` as a max-heap, fixing the internal nodes from the last one up to the root.
fn build_heap<T: Copy>(w: &mut [T], less: &impl Fn(&T, &T) -> bool) {
    let len = w.len();
    if len < 2 {
        return;
    }
    for node in (0..=(len - 2) / 2).rev() {
        let x = w[node];
        sink_then_raise(w, node, len, x, less);
    }
}

/// Moves `x` from the hole `hole` towards `top` while its parent is strictly smaller, then stores it.
fn raise<T: Copy>(w: &mut [T], mut hole: usize, top: usize, x: T, less: &impl Fn(&T, &T) -> bool) {
    while hole > top {
        let parent = (hole - 1) / 2;
        if !less(&w[parent], &x) {
            break;
        }
        w[hole] = w[parent];
        hole = parent;
    }
    w[hole] = x;
}

/// Fills the hole at `start` by pulling the larger child up all the way to a leaf of the heap `w[..len]`
/// (the right child on ties), then raises `x` from that leaf, but not above `start`.
fn sink_then_raise<T: Copy>(
    w: &mut [T],
    start: usize,
    len: usize,
    x: T,
    less: &impl Fn(&T, &T) -> bool,
) {
    let mut hole = start;
    let mut child = start;
    while child < (len - 1) / 2 {
        child = 2 * child + 2;
        if less(&w[child], &w[child - 1]) {
            child -= 1;
        }
        w[hole] = w[child];
        hole = child;
    }
    if len.is_multiple_of(2) && child == (len - 2) / 2 {
        let only = 2 * child + 1;
        w[hole] = w[only];
        hole = only;
    }
    raise(w, hole, start, x, less);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lcg(state: &mut u64) -> u32 {
        *state = state
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        (*state >> 33) as u32
    }

    /// FNV-1a 64 over the indices, in order.
    fn fnv(v: &[(u32, u32)]) -> u64 {
        v.iter().fold(14_695_981_039_346_656_037, |h, e| {
            (h ^ u64::from(e.1)).wrapping_mul(1_099_511_628_211)
        })
    }

    /// (n, keys, sort hash, heap hash), recorded from the reference C++ standard library.
    const ORACLE: [(usize, u32, u64, u64); 28] = [
        (17, 2, 0x7646ce04c2223f63, 0x0176f1b37ce9aa83),
        (17, 3, 0xfa5f58b9d9e54dfb, 0x408917a49b371bcb),
        (17, 7, 0x5f9ae972e174b843, 0xf239af3e97d140df),
        (17, 1000, 0xb1263a5d01c50d79, 0xb8dda4548c1ccdaf),
        (31, 2, 0x74b1e7f363fbe280, 0xdbb579e16e2a44da),
        (31, 3, 0xdf6097ce7569c730, 0xf2451798150819b6),
        (31, 7, 0x0fb39495487a88aa, 0x5aa75373ff9db63e),
        (31, 1000, 0xd248790723485314, 0xa9be38191abc91a2),
        (64, 2, 0x207ac4a015f7f549, 0xa7ed8069cfab4423),
        (64, 3, 0x6bbb0b891faf729f, 0x6a3758149d7ead1b),
        (64, 7, 0x525a03f75210d9cb, 0xa99476c26aa3a935),
        (64, 1000, 0xbbb1c5f56b2278ef, 0xce58074b00587c73),
        (100, 2, 0x1ee9a0cc0ef8f7fd, 0xbf4b03408a07a303),
        (100, 3, 0x79337cc5cf92a8a9, 0xe0518417a6c9d3c7),
        (100, 7, 0xef347bf1a63312b3, 0xe0510a04743de7ab),
        (100, 1000, 0x34f1b2ed9f55c413, 0x46232e8c774adbc3),
        (257, 2, 0x28ef6811f468c26f, 0x6f3a85ea3451a52f),
        (257, 3, 0x26c7ed943f1ead05, 0xdec920d3168caf0b),
        (257, 7, 0x8a283a8a39c4e0f9, 0x7708a43649d099f7),
        (257, 1000, 0x17c4f68e6c763af1, 0x077431fcc8a78c0d),
        (1000, 2, 0xb98417ba4f9a703b, 0xa417748885d46de7),
        (1000, 3, 0x7247872c17880727, 0x0285b01e24e23035),
        (1000, 7, 0x6d90fddb24e72901, 0x13a5a1e9b3d51e7d),
        (1000, 1000, 0x54a631c0bc06db27, 0x1b191ca9c942f347),
        (4096, 2, 0xf6bc3561acc0c7ad, 0x3fec848841f97099),
        (4096, 3, 0x9ea944852d2683cd, 0xf7d1117d169d92e9),
        (4096, 7, 0xe2bbb12d418780c7, 0x94bc4adb2552ba39),
        (4096, 1000, 0x8075b6997cf57645, 0x9f2b6f0e42485cd7),
    ];

    #[test]
    fn equal_keys_come_out_in_the_reference_order() {
        let less = |a: &(u32, u32), b: &(u32, u32)| a.0 < b.0;
        for (n, keys, sorted, heaped) in ORACLE {
            let mut state = (n as u64) * 1000 + u64::from(keys);
            let v: Vec<(u32, u32)> = (0..n as u32).map(|i| (lcg(&mut state) % keys, i)).collect();
            let mut s = v.clone();
            sort(&mut s, &less);
            assert_eq!(fnv(&s), sorted, "sort of {n} with {keys} keys");
            let (mut heap, mut popped) = (Vec::new(), Vec::new());
            for &e in &v {
                heap_push(&mut heap, e, &less);
                if e.1 % 3 == 2 {
                    popped.extend(heap_pop(&mut heap, &less));
                }
            }
            while let Some(e) = heap_pop(&mut heap, &less) {
                popped.push(e);
            }
            assert_eq!(fnv(&popped), heaped, "heap of {n} with {keys} keys");
        }
    }

    fn sample(n: usize, keys: u32, seed: u64) -> Vec<(u32, u32)> {
        let mut state = seed;
        (0..n as u32).map(|i| (lcg(&mut state) % keys, i)).collect()
    }

    #[test]
    fn sort_gives_a_sorted_permutation() {
        let less = |a: &(u32, u32), b: &(u32, u32)| a.0 < b.0;
        for n in [0, 1, 2, 3, 15, 16, 17, 33, 200, 5000] {
            for keys in [1, 2, 10, 100_000] {
                let v = sample(n, keys, n as u64 + u64::from(keys));
                let mut s = v.clone();
                sort(&mut s, &less);
                assert!(s.windows(2).all(|p| p[0].0 <= p[1].0), "n {n}, keys {keys}");
                let mut seen: Vec<u32> = s.iter().map(|e| e.1).collect();
                seen.sort_unstable();
                assert!(seen.iter().copied().eq(0..n as u32), "n {n}, keys {keys}");
            }
        }
    }

    #[test]
    fn sort_handles_presorted_and_reversed_input() {
        let less = |a: &u32, b: &u32| a < b;
        let mut up: Vec<u32> = (0..3000).collect();
        let mut down: Vec<u32> = (0..3000).rev().collect();
        sort(&mut up, &less);
        sort(&mut down, &less);
        assert!(up.iter().copied().eq(0..3000));
        assert_eq!(up, down);
    }

    #[test]
    fn heap_pops_greatest_first() {
        let less = |a: &u32, b: &u32| a < b;
        let mut heap = Vec::new();
        assert_eq!(heap_pop(&mut heap, &less), None);
        let mut state = 7;
        let mut values: Vec<u32> = (0..500).map(|_| lcg(&mut state) % 50).collect();
        for &x in &values {
            heap_push(&mut heap, x, &less);
        }
        let popped: Vec<u32> = std::iter::from_fn(|| heap_pop(&mut heap, &less)).collect();
        values.sort_unstable_by(|a, b| b.cmp(a));
        assert_eq!(popped, values);
        assert!(heap.is_empty());
    }

    #[test]
    fn reversed_less_makes_a_min_heap() {
        let greater = |a: &i32, b: &i32| a > b;
        let mut heap = Vec::new();
        for x in [5, -3, 9, 0, 9, -3, 2] {
            heap_push(&mut heap, x, &greater);
        }
        let popped: Vec<i32> = std::iter::from_fn(|| heap_pop(&mut heap, &greater)).collect();
        assert_eq!(popped, [-3, -3, 0, 2, 5, 9, 9]);
    }
}
