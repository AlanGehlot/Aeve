//! memweb -- memory retrieval, ported from `memweb.py`.
//!
//!   memweb build <corpus_dir>                     index and report
//!   memweb query <corpus_dir> [--keep N] [--threads N] [--follow N]
//!         channels on stdin, one per line, each `tok:closeness` space separated
//!         first line = the query's own tokens, further lines = bridge etc.
//!
//! The union discipline lives here, not in the scorer: each channel is run
//! separately and the pools are interleaved. Merging them into one landed map
//! is the thing that measured worse.

mod tok;
mod index;
mod score;

use std::collections::HashMap;
use std::io::Read;

fn load(dir: &str) -> std::io::Result<index::Index> {
    let mut ix = index::Index::new();
    let mut names: Vec<_> = std::fs::read_dir(dir)?
        .filter_map(|e| e.ok())
        .filter(|e| e.path().is_file())
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    for n in names {
        let txt = std::fs::read_to_string(std::path::Path::new(dir).join(&n))
            .unwrap_or_default();
        //: THE RECORD ID IS THE STEM, NOT THE FILENAME -- the same rule the
        //: Python side had to be corrected to, and for the same reason: an
        //: id that disagrees with the filter's id space fails silently.
        let stem = n.rsplit_once('.').map(|(a, _)| a).unwrap_or(&n).to_string();
        ix.add(&stem, &txt);
    }
    ix.finish();
    Ok(ix)
}

fn arg(a: &[String], name: &str, d: usize) -> usize {
    a.iter().position(|x| x == name)
        .and_then(|i| a.get(i + 1)).and_then(|v| v.parse().ok()).unwrap_or(d)
}

fn main() -> std::io::Result<()> {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 3 {
        eprintln!("usage: memweb build|query <corpus_dir> [--keep N] [--threads N] [--follow N]");
        std::process::exit(2);
    }
    let t0 = std::time::Instant::now();
    let ix = load(&a[2])?;
    let build_ms = t0.elapsed().as_secs_f64() * 1000.0;

    match a[1].as_str() {
        "build" => {
            println!("records   {}", ix.n_docs);
            println!("lines     {}", ix.n_lines());
            println!("tokens    {}", ix.tokens.len());
            println!("postings  {}", ix.line_tok.len());
            println!("with tags {}", ix.tags.iter().filter(|t| !t.is_empty()).count());
            println!("with links{}", ix.links.iter().filter(|l| !l.is_empty()).count());
            println!("build     {:.0} ms", build_ms);
        }
        "query" => {
            let keep = arg(&a, "--keep", 20);
            let threads = arg(&a, "--threads", 0);
            let mut src = String::new();
            std::io::stdin().read_to_string(&mut src)?;
            let mut channels: Vec<HashMap<u32, f64>> = Vec::new();
            for line in src.lines() {
                if line.trim().is_empty() { continue; }
                let mut m = HashMap::new();
                for pair in line.split_whitespace() {
                    let (t, c) = pair.rsplit_once(':').unwrap_or((pair, "1"));
                    if let Some(id) = ix.get(t) {
                        m.insert(id, c.parse().unwrap_or(1.0));
                    }
                }
                if !m.is_empty() { channels.push(m); }
            }
            let p = score::Params { threads, ..Default::default() };
            let t1 = std::time::Instant::now();
            let pools: Vec<Vec<score::Hit>> =
                channels.iter().map(|c| score::run(&ix, c, &p, keep)).collect();
            let q_ms = t1.elapsed().as_secs_f64() * 1000.0;

            //: interleave the SCORED channels; linked records come after,
            //: with the score of the record that named them.
            let mut seen = std::collections::HashSet::new();
            let mut out: Vec<(u32, f64)> = Vec::new();
            for i in 0..keep {
                for pl in &pools {
                    if i < pl.len() && seen.insert(pl[i].doc) {
                        out.push((pl[i].doc, pl[i].score));
                    }
                }
            }
            let follow = arg(&a, "--follow", usize::MAX);
            if follow > 0 {
                let mut linked = Vec::new();
                for pl in &pools {
                    for h in pl {
                        for &o in ix.links[h.doc as usize].iter().take(follow) {
                            if seen.insert(o) { linked.push((o, h.score)); }
                        }
                    }
                }
                out.extend(linked);
            }
            eprintln!("  {} channels | {} lines | {} threads | build {:.0} ms | score {:.1} ms",
                      pools.len(), ix.n_lines(),
                      score::threads_for(ix.n_lines(), threads), build_ms, q_ms);
            for (d, s) in out {
                println!("{}\t{:.17e}\t{}", ix.docs[d as usize], s, ix.tags[d as usize]);
            }
        }
        _ => { eprintln!("unknown command"); std::process::exit(2); }
    }
    Ok(())
}
