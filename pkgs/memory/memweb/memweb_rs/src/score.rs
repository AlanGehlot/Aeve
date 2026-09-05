//! Scoring: score each line, pool into the record. Multithreaded over lines.

use crate::index::Index;
use std::collections::HashMap;

pub struct Params {
    pub ctx: usize,
    pub pool_p: f64,
    pub boiler: bool,
    pub threads: usize,
}
impl Default for Params {
    fn default() -> Self { Params { ctx: 1, pool_p: 0.5, boiler: true, threads: 0 } }
}

/// How many threads this corpus is worth. A thread that scores 400 lines
/// costs more to start than it saves, so the count follows the work.
pub fn threads_for(n_lines: usize, want: usize) -> usize {
    if want > 0 { return want; }
    let cpus = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1);
    cpus.min(1 + n_lines / 20_000).max(1)
}

pub struct Hit { pub doc: u32, pub score: f64 }

pub fn run(ix: &Index, landed: &HashMap<u32, f64>, p: &Params, keep: usize) -> Vec<Hit> {
    let n = ix.n_lines();
    let nt = threads_for(n, p.threads);
    let boiler_cut = 0.10 * n as f64;

    let line_score = |i: usize| -> f64 {
        let toks = ix.line(i);
        let mut uniq: Vec<u32> = toks.to_vec();
        uniq.sort_unstable();
        uniq.dedup();
        let mut w = 0.0f64;
        let mut hit = 0u32;
        for &t in &uniq {
            if let Some(&c) = landed.get(&t) {
                w += c * ix.idf(t).min(6.0) * ix.weight(t);
                hit += 1;
            }
        }
        if hit == 0 { return 0.0; }
        //: LENGTH IS NOT EVIDENCE -- a soft divisor, not a hard
        //: normalisation, so a long line that really does match is not
        //: punished into nothing.
        w /= 1.0 + 0.06 * toks.len() as f64;
        if p.boiler {
            //: A LINE EVERY RECORD HAS SAYS NOTHING ABOUT WHICH RECORD.
            let rare = uniq.iter().filter(|&&t| (ix.ldf[t as usize] as f64) <= boiler_cut).count();
            w *= 0.5 + 0.5 * (rare as f64 / uniq.len().max(1) as f64);
        }
        w
    };

    let mut raw = vec![0.0f64; n];
    if nt <= 1 {
        for i in 0..n { raw[i] = line_score(i); }
    } else {
        let chunk = (n + nt - 1) / nt;
        let slices: Vec<&mut [f64]> = raw.chunks_mut(chunk).collect();
        std::thread::scope(|s| {
            for (k, sl) in slices.into_iter().enumerate() {
                let ls = &line_score;
                s.spawn(move || {
                    let base = k * chunk;
                    for (j, v) in sl.iter_mut().enumerate() { *v = ls(base + j); }
                });
            }
        });
    }

    //: RUNS. Neighbouring lines that both score are one piece of evidence
    //: about a passage, not two about two lines. A bonus: it cannot admit a
    //: record with no hit of its own.
    let mut sc = raw.clone();
    if p.ctx > 0 {
        for i in 0..n {
            if raw[i] <= 0.0 { continue; }
            let mut extra = 0.0;
            for d in 1..=p.ctx {
                if i >= d && ix.line_doc[i - d] == ix.line_doc[i] {
                    extra += 0.25 * raw[i - d] / d as f64;
                }
                if i + d < n && ix.line_doc[i + d] == ix.line_doc[i] {
                    extra += 0.25 * raw[i + d] / d as f64;
                }
            }
            sc[i] = raw[i] + extra;
        }
    }

    let mut tot: HashMap<u32, (f64, u32)> = HashMap::new();
    for i in 0..n {
        if sc[i] <= 0.0 { continue; }
        let e = tot.entry(ix.line_doc[i]).or_insert((0.0, 0));
        e.0 += sc[i];
        e.1 += 1;
    }
    let mut out: Vec<Hit> = tot.into_iter()
        .map(|(doc, (s, c))| Hit { doc, score: if c > 0 { s / (c as f64).powf(p.pool_p) } else { 0.0 } })
        .collect();
    out.sort_unstable_by(|a, b| b.score.partial_cmp(&a.score).unwrap_or(std::cmp::Ordering::Equal)
        .then(a.doc.cmp(&b.doc)));
    out.truncate(keep);
    out
}
