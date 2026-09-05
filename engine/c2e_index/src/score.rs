//! The scorer: `compose` and `oddity`, over the mmapped index, on N threads.
//!
//! WHY THIS IS THE LATENCY WIN. With the index prebuilt, a query no longer
//! pays for tokenising or building anything -- what is left is this loop, and
//! on cc/ it was ~20 s of the 65 s a query took. It is pure integer and float
//! work over `lines`, `linetok` and the three context tables: no grammar, no
//! allocation per line, and every line independent of every other.
//!
//! THREADS ARE FREE HERE AND ONLY HERE. Lines are scored independently, so
//! the corpus is split into contiguous chunks and each thread returns its own
//! `Vec` of hits. Nothing is shared mutably; the index is `&[u8]` behind an
//! immutable borrow. The merge is a sort of at most `keep` per thread.
//!
//! `std::thread::scope`, not a thread pool crate -- this crate keeps its zero
//! dependencies, and a scoped spawn per chunk costs microseconds against a
//! multi-second scan.

use crate::read::Index;
use std::collections::HashMap;

pub const GAP: u32 = u32::MAX;

/// `Web.reduce_odd` -- what a line's disagreement MEANS.
///
/// Not a detail. `rig` replaces `Web.oddity` at import time with one that
/// reduces by `odd_reduce` and scales by `odd_k`, and `best_cn.BEST` sets
/// `odd_reduce="rate", odd_k=3.0`. Summing here (the unpatched `c2e_web`
/// default) therefore matches a `compose` the pipeline never calls: `rate`
/// divides by the line's length, so `sum` favours long lines by exactly the
/// factor `rate` exists to remove.
#[derive(Clone, Copy, PartialEq)]
pub enum Reduce { Sum, Max, Mean, Rate }

impl Reduce {
    pub fn parse(s: &str) -> Option<Reduce> {
        match s {
            "sum" => Some(Reduce::Sum),
            "max" => Some(Reduce::Max),
            "mean" => Some(Reduce::Mean),
            "rate" => Some(Reduce::Rate),
            _ => None,
        }
    }
    /// `parts` are the per-position surprises; `n_seq` is the line's length,
    /// which only `rate` uses.
    pub fn apply(&self, parts: &[f64], n_seq: usize) -> f64 {
        if parts.is_empty() {
            return 0.0;
        }
        let sum: f64 = parts.iter().sum();
        match self {
            Reduce::Sum => sum,
            Reduce::Max => parts.iter().cloned().fold(f64::MIN, f64::max),
            Reduce::Mean => sum / parts.len() as f64,
            Reduce::Rate => sum / (n_seq as f64).max(1.0),
        }
    }
}

pub struct Params {
    pub min_hit: usize,
    pub max_p: f64,
    pub min_seen: u32,
    pub frac_w: f64,
    pub close: f64,
    pub odd_w: f64,
    pub keep: usize,
    pub threads: usize,
    pub reduce: Reduce,
    /// `odd_k` -- applied to the reduced value, before `odd_w`.
    pub odd_k: f64,
    /// `odd_nums=0` switches the numeric-literal channel off.
    pub odd_nums: bool,
}

impl Default for Params {
    fn default() -> Self {
        Params {
            min_hit: 1,
            max_p: 0.15,
            min_seen: 8,
            frac_w: 0.0,
            close: 0.0,
            //: `sc = w + 3.0 * odd` in `compose`.
            odd_w: 3.0,
            keep: 900,
            threads: 0,
            //: `c2e_web.Web.oddity`'s own default, not `best_cn.BEST`'s. The
            //: caller states the config; the default is the unpatched one.
            reduce: Reduce::Sum,
            odd_k: 1.0,
            odd_nums: true,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Hit {
    pub lid: u32,
    pub score: f64,
    pub w: f64,
    pub odd: f64,
    pub n_hit: u32,
    /// Carried on the hit, not looked up at sort time: `top_k` runs inside
    /// each thread and has no index to ask.
    pub is_test: bool,
}

/// How many threads to actually use.
///
/// DERIVED, NOT GUESSED, for the same reason the emitter's pool is: a thread
/// here costs a stack and a result vector, so the ceiling is work, not memory
/// -- but a thread per line on a small corpus is pure overhead. One thread per
/// 20k lines, capped at the machine's parallelism.
pub fn threads_for(n_lines: usize, want: usize) -> usize {
    if want > 0 {
        return want;
    }
    let hw = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    let by_work = (n_lines / 20_000).max(1);
    hw.min(by_work).max(1)
}

pub struct Scorer<'a> {
    pub ix: &'a Index<'a>,
    /// token id -> how close the query landed on it
    pub landed: HashMap<u32, f64>,
    pub p: Params,
    /// per-file multiplier, already resolved to file ids
    pub fmul: HashMap<u32, f64>,
    /// `compose(only=...)`: the file ids the scan is restricted to.
    ///
    /// A GATE, NOT A WEIGHT -- `prefer` multiplies, this admits. They are
    /// different questions and the call site passes both, so they stay
    /// separate here too. `None` scans the corpus.
    pub only: Option<std::collections::HashSet<u32>>,
    n_files: f64,
}

impl<'a> Scorer<'a> {
    pub fn new(ix: &'a Index<'a>, landed: HashMap<u32, f64>, p: Params,
               fmul: HashMap<u32, f64>) -> Self {
        let n_files = ix.n_files as f64;
        Scorer { ix, landed, p, fmul, only: None, n_files }
    }

    /// Rarity of a token, floored at one occurrence. Matches `Web.idf`.
    fn idf(&self, t: u32) -> f64 {
        let df = (self.ix.df(t) as f64).max(1.0).min(self.n_files);
        (self.n_files / df).ln() + 1.0
    }

    /// The corpus's habit here, backing off when the pair is unseen.
    /// Exact pair is the sharpest evidence; a backed-off context is weaker,
    /// so the caller discounts it by 0.6.
    fn ctx(&self, table: u8, l: u32, r: u32, star: u32, fam: Option<&[u32]>)
        -> Option<(usize, u32, f64)> {
        for (key, disc) in [((l, r), 1.0f64), ((l, star), 0.6), ((star, r), 0.6)] {
            if let Some(row) = self.ix.ctx_row(table, key.0, key.1) {
                let tot: u32 = match fam {
                    Some(f) => self.ix.ctx_sum_of(row, f),
                    None => self.ix.ctx_sum(row),
                };
                if tot >= self.p.min_seen {
                    return Some((row, tot, disc));
                }
            }
        }
        None
    }

    /// How much does this line disagree with its own codebase?
    ///
    /// Three questions, one shape -- what does the corpus usually put in this
    /// slot? A token the repo chooses 2% of the time there is worth reading;
    /// one it chooses 90% of the time is ordinary.
    /// Returns the per-position surprises, NOT their sum: `oddity_parts` in
    /// Python, for the same reason -- "keeping them apart lets a caller decide
    /// whether a line's disagreement is its sum, its worst position, or its
    /// rate", and the caller does decide.
    fn oddity_parts(&self, toks: &[u32], kinds: &[u8], nums: &[u32]) -> Vec<f64> {
        let n = toks.len();
        let mut parts: Vec<f64> = Vec::new();
        if n < 2 {
            return parts;
        }
        let star = self.ix.star_id();
        let end = self.ix.end_id();

        // 1. WHAT IS MISSING -- on adjacent pairs, because the token this bug
        //    removes leaves no position behind to inspect.
        for i in 0..n - 1 {
            if kinds[i] == 1 || kinds[i + 1] == 1 {
                continue;                     // a string's pieces are not a gap
            }
            if self.ix.is_omittable(toks[i]) || self.ix.is_omittable(toks[i + 1]) {
                continue;                     // the present-check below covers it
            }
            let l = self.ix.ctx_of(toks[i], kinds[i]);
            let r = self.ix.ctx_of(toks[i + 1], kinds[i + 1]);
            if let Some((row, tot, disc)) = self.ctx(1, l, r, star, None) {
                let p = self.ix.ctx_get(row, GAP) as f64 / tot as f64;
                if p <= self.p.max_p {
                    parts.push(disc * -(p.max(1.0 / (tot as f64 + 1.0)).ln()));
                }
            }
        }

        // 2. WHAT IS PRESENT THAT USUALLY IS NOT -- EXACT PAIR ONLY.
        //    The backed-off question ("how often does `as` follow `)`") has
        //    the answer "rarely" for every keyword, and produced 421 of 8,905
        //    lines as surprises, none of them bugs.
        for i in 1..n.saturating_sub(1) {
            let t = toks[i];
            if !self.ix.is_omittable(t) || self.ix.is_kw_ident(t)
                || kinds[i] == 1 || kinds[i] == 2 {
                continue;
            }
            if kinds[i - 1] == 1 || kinds[i + 1] == 1 {
                continue;
            }
            let l = self.ix.ctx_of(toks[i - 1], kinds[i - 1]);
            let r = self.ix.ctx_of(toks[i + 1], kinds[i + 1]);
            if let Some(row) = self.ix.ctx_row(1, l, r) {
                let tot = self.ix.ctx_sum(row);
                if tot < self.p.min_seen {
                    continue;
                }
                let p = self.ix.ctx_get(row, t) as f64 / tot as f64;
                if p <= self.p.max_p {
                    parts.push(-(p.max(1.0 / (tot as f64 + 1.0)).ln()));
                }
            }
        }

        // 3. WHAT IS THERE THAT THE CORPUS WRITES DIFFERENTLY.
        for i in 1..n {
            let t = toks[i];
            if kinds[i] == 1 || kinds[i] == 2 {
                continue;
            }
            let l = self.ix.ctx_of(toks[i - 1], kinds[i - 1]);
            let r = if i + 1 < n { self.ix.ctx_of(toks[i + 1], kinds[i + 1]) } else { end };
            if kinds[i] == 3 {
                if !self.p.odd_nums {
                    continue;          //: `odd_nums=0`
                }
                //: A VALUE IS A SURPRISE ONLY WHERE ONE VALUE DOMINATES.
                //: `c == 43`, `c == 45`, `c == 47` in a tokenizer are each
                //: rare and none is wrong.
                if let Some((row, tot, disc)) = self.ctx(2, l, r, star, None) {
                    let v = nums[i];
                    let p = self.ix.ctx_get(row, v) as f64 / tot as f64;
                    let (best, bestc) = self.ix.ctx_argmax(row);
                    if p <= self.p.max_p
                        && bestc as f64 / tot as f64 >= 0.5
                        && best != v {
                        parts.push(disc * -(p.max(1.0 / (tot as f64 + 1.0)).ln()));
                    }
                }
                continue;
            }
            if !self.ix.is_swappable(t) {
                continue;
            }
            //: THE FAMILY. Only swappable alternatives count toward the total,
            //: so a slot the corpus fills with names does not dilute the
            //: probability of the operator that is actually there.
            //: `fam = [...] or [t]` -- WHEN THE EXACT PAIR OFFERS NO
            //: SWAPPABLE ALTERNATIVE THE FAMILY IS THE TOKEN ITSELF, not
            //: "everything". Passing None here summed the whole row, which
            //: inflates the total, shrinks p and reports a surprise the
            //: corpus never had: line 53009 of cc/ scored odd 21.09 against
            //: Python's 13.48 on exactly this.
            let mut fam = self.ix.ctx_family(0, l, r);
            if fam.is_empty() {
                fam = vec![t];
            }
            let famref: Option<&[u32]> = Some(&fam);
            if let Some((row, tot, disc)) = self.ctx(0, l, r, star, famref) {
                let p = self.ix.ctx_get(row, t) as f64 / tot as f64;
                if p <= self.p.max_p {
                    parts.push(disc * -(p.max(1.0 / (tot as f64 + 1.0)).ln()));
                }
            }
        }
        parts
    }

    fn score_line(&self, lid: u32) -> Option<Hit> {
        //: `if only is not None and fi not in only: continue` -- first, so a
        //: restricted scan does not pay for lines it will discard.
        if let Some(keep) = &self.only {
            if !keep.contains(&self.ix.line_file(lid)) {
                return None;
            }
        }
        let (a, b) = self.ix.line_span(lid);
        if b <= a {
            return None;
        }
        let toks = self.ix.linetok(a, b);
        //: A BUG IS NEVER IN AN IMPORT OR A BARE DECLARATION. `sum(landed x
        //: idf)` rewards density of rare names, and the densest place for rare
        //: names in any component is its import block.
        if self.ix.is_head_skip(toks[0]) {
            return None;
        }
        let kinds = self.ix.linekinds(a, b);
        let nums = self.ix.linenums(a, b);

        let mut seen: Vec<u32> = toks.to_vec();
        seen.sort_unstable();
        seen.dedup();
        let hit: Vec<u32> = seen.into_iter()
            .filter(|t| self.landed.contains_key(t)).collect();
        if hit.len() < self.p.min_hit {
            return None;
        }

        //: Each token's contribution is CAPPED and the line normalised by its
        //: own length, so three rare names on a long line cannot beat one on
        //: the line that matters.
        let mut w = 0.0f64;
        for &t in &hit {
            w += self.landed[&t] * self.idf(t).min(6.0) * self.ix.weight(t);
        }
        w /= 1.0 + 0.06 * toks.len() as f64;

        //: `odd, why = self.oddity(seq)` then `sc = w + 3.0 * odd`, where
        //: rig's `oddity` is `reduce_odd(parts, seq, odd_reduce) * odd_k`.
        //: Two multipliers, deliberately: `odd_k` belongs to the reduction
        //: (it rescales `rate`, whose values are a length smaller than
        //: `sum`'s) and `odd_w` is compose's own fixed 3.0.
        let parts = self.oddity_parts(toks, kinds, nums);
        let odd = self.p.reduce.apply(&parts, toks.len()) * self.p.odd_k;
        let mut sc = w + self.p.odd_w * odd;

        if self.p.close > 0.0 {
            //: RATE THE LINE BY HOW CLOSE IT IS TO THE QUERY, NOTHING ELSE.
            //: `landed[t]` already IS closeness, so corpus rarity and
            //: syntactic class get no vote the query never asked for.
            let (mut num, mut den) = (0.0f64, 0.0f64);
            for &t in toks {
                if self.ix.class(t) == 0 {
                    continue;                 // punctuation
                }
                den += 1.0;
                num += *self.landed.get(&t).unwrap_or(&0.0);
            }
            let cl = if den > 0.0 { num / den } else { 0.0 };
            sc = (1.0 - self.p.close) * sc + self.p.close * cl * 100.0;
        }

        if self.p.frac_w > 0.0 {
            //: COVERAGE AS A SIGNAL, NOT A GATE. As a filter it cut the list
            //: 36% and lost 4 of 20; as a multiplier presence is untouched by
            //: construction and a long line carrying one landed name simply
            //: stops beating a short line the query explains.
            let (mut cov, mut tot) = (0.0f64, 0.0f64);
            for &t in toks {
                let tw = self.ix.weight(t);
                tot += tw;
                if self.landed.contains_key(&t) {
                    cov += tw;
                }
            }
            let frac = if tot > 0.0 { cov / tot } else { 0.0 };
            sc *= (1.0 - self.p.frac_w) + self.p.frac_w * frac;
        }

        if !self.fmul.is_empty() {
            //: PATH PRIORITY. Multiplies, never admits or removes.
            if let Some(m) = self.fmul.get(&self.ix.line_file(lid)) {
                sc *= m;
            }
        }
        Some(Hit { lid, score: sc, w, odd, n_hit: hit.len() as u32,
                   is_test: self.ix.is_test(self.ix.line_file(lid)) })
    }

    /// Score every line, on N threads, and return the best `keep`.
    pub fn run(&self) -> Vec<Hit> {
        let n = self.ix.n_lines as usize;
        let nt = threads_for(n, self.p.threads);
        if nt <= 1 {
            let mut out: Vec<Hit> = (0..n as u32).filter_map(|l| self.score_line(l)).collect();
            top_k(&mut out, self.p.keep);
            return out;
        }
        let chunk = n.div_ceil(nt);
        let mut parts: Vec<Vec<Hit>> = Vec::with_capacity(nt);
        std::thread::scope(|s| {
            let mut hs = Vec::with_capacity(nt);
            for c in 0..nt {
                let lo = c * chunk;
                let hi = ((c + 1) * chunk).min(n);
                hs.push(s.spawn(move || {
                    let mut v: Vec<Hit> = Vec::new();
                    for l in lo..hi {
                        if let Some(h) = self.score_line(l as u32) {
                            v.push(h);
                        }
                    }
                    //: Trim inside the thread. The merge then moves at most
                    //: `keep` per thread instead of the whole corpus.
                    top_k(&mut v, self.p.keep);
                    v
                }));
            }
            for h in hs {
                parts.push(h.join().expect("scorer thread panicked"));
            }
        });
        let mut out: Vec<Hit> = parts.into_iter().flatten().collect();
        top_k(&mut out, self.p.keep);
        out
    }
}

/// `sorted(idx.items(), key=lambda kv: (self.is_test(fi), -score))[:n]`.
///
/// THE TEST DEMOTION IS PART OF THE ORDER, NOT A FILTER. Nothing is dropped
/// for being a test -- presence is untouched -- but a test never outranks a
/// non-test of any score, because a slot a test holds is one the true line
/// cannot. Sorting on score alone left 28 of 60 top-3 slots to
/// `tests/.../test_*.py` on ha_core.
fn top_k(v: &mut Vec<Hit>, k: usize) {
    v.sort_unstable_by(|a, b| {
        a.is_test.cmp(&b.is_test)
            .then_with(|| b.score.partial_cmp(&a.score)
                       .unwrap_or(std::cmp::Ordering::Equal))
            //: TIES BREAK BY LINE ID, AND THAT IS NOT COSMETIC.
            //:
            //: Python sorts `idx.items()` with `key=(is_test, -sc)`. Its sort
            //: is STABLE and `idx` was filled by walking lines in order, so
            //: equal scores come back in ascending lid. Here the sort is
            //: unstable AND the corpus is split across threads, so tied rows
            //: landed in whatever order the merge produced: same scores to
            //: the last bit, 26 of the top 50 rows in a different place, and
            //: a different order on the next run of the same query.
            //:
            //: Scores tie constantly -- every line whose only evidence is one
            //: landed token scores exactly alike -- so this decides most of
            //: the list below the first few rows. Ascending lid reproduces
            //: Python exactly and makes the output deterministic whatever
            //: `--threads` is.
            .then_with(|| a.lid.cmp(&b.lid))
    });
    v.truncate(k);
}
