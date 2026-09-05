//! build.rs -- fills `Agg`, following `Web.build` statement for statement.
//!
//! The rules that are NOT obvious from reading the Python once, and that a
//! from-scratch reimplementation gets wrong:
//!
//! * `lindex` is filled only for NON-EMPTY lines (a blank line gets no line
//!   id), but `post` is filled for EVERY line including empty ones. The two
//!   loops look parallel and are not.
//! * Both are capped at 40,000 entries per token -- "a cap, not a filter".
//!   Dropping the cap changes which lines a common token can reach.
//! * `whole` is filled once per (file, token) via `seen_split`, not once per
//!   occurrence, so a token appearing 500 times in a file contributes once.
//! * `df` counts FILES, from the set of tokens in the file, not occurrences.
//! * The `omitctx` gap pass runs AFTER the corpus loop and only for pairs that
//!   already exist, then both context tables are pruned by total support
//!   (swap < 8, omit < 12). Pruning before the gap pass would delete rows the
//!   gap pass is meant to complete.
//! * `scope_files`/`pscope` drop any word owning more than 20% of the corpus.
//!   The checkout directory is the worst offender: it prefixes every path, so
//!   it matched every file and silently made "restrict to the named scope" a
//!   no-op the first time this was measured.

use crate::agg::{Agg, Interner, POST_CAP};
use crate::{decl, fcache, tok};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};

/// What one worker thread produces for one file. Everything up to this point
/// is per-file and independent -- reading, `_strip`, tokenising, and the
/// rustpython parse -- which is roughly half the build and all of the part
/// that does not touch shared state.
struct FileWork {
    seqs: Vec<Vec<String>>,
    decls: decl::Decls,
    ok: bool,
    hash: u64,
    cached: bool,
    /// Parsed for tokens but NOT for bindings. Distinct from `!ok` (unreadable)
    /// and from "parsed and found nothing", which look identical downstream.
    decl_failed: bool,
}

fn one_file(path: &str, cache: Option<&HashMap<String, fcache::Entry>>) -> FileWork {
    let raw = match std::fs::read(path) {
        Ok(b) => b,
        Err(_) => {
            return FileWork {
                seqs: Vec::new(),
                decls: Default::default(),
                ok: false,
                decl_failed: false,
                hash: 0,
                cached: false,
            }
        }
    };
    // CACHE HIT: skip tokenising AND parsing, which is everything expensive
    // about this function. The file still had to be READ to hash it, exactly
    // as the Python does -- the saving is the work after the read, not the I/O.
    let h = fcache::hash(&raw);
    if let Some(c) = cache {
        if let Some((old, seqs, decls)) = c.get(path) {
            if *old == h {
                return FileWork {
                    seqs: seqs.clone(),
                    decls: decls.clone(),
                    ok: true,
                    decl_failed: false,
                    hash: h,
                    cached: true,
                };
            }
        }
    }
    let src = String::from_utf8_lossy(&raw);
    let stripped = tok::strip(&src);
    let before = decl::PARSE_FAILURES.load(Ordering::Relaxed);
    let decls = decl::declared_in(&src);
    let decl_failed = decl::PARSE_FAILURES.load(Ordering::Relaxed) != before;
    let mut seqs: Vec<Vec<String>> = Vec::new();
    let mut toks: Vec<String> = Vec::with_capacity(64);
    for line in stripped.split('\n') {
        toks.clear();
        tok::line_tokens(line, &mut toks);
        seqs.push(toks.clone());
    }
    // splitlines() drops a trailing empty field; split('\n') keeps it.
    if stripped.ends_with('\n') {
        seqs.pop();
    }
    FileWork { seqs, decls, ok: true, decl_failed, hash: h, cached: false }
}

pub struct Cfg {
    /// Which token starts a declaration. Python's `build` tests
    /// `seq[0] in ("class", "def")`; passing it keeps ONE definition rather
    /// than a second copy here that has to be remembered when a language is
    /// added.
    pub decl_words: HashSet<String>,
    pub keyword: HashSet<String>,
    pub swappable: HashSet<String>,
    pub omittable: HashSet<String>,
    pub gap: String,
}

/// `split_ident`: camelCase / _ / - / . -> words, minus noise and keywords.
pub fn split_ident(name: &str, kw: &HashSet<String>, out: &mut Vec<String>) {
    let b = name.as_bytes();
    let mut spaced = String::with_capacity(name.len() + 8);
    for (i, &c) in b.iter().enumerate() {
        if i > 0 && c.is_ascii_uppercase() {
            let p = b[i - 1];
            if p.is_ascii_lowercase() || p.is_ascii_digit() {
                spaced.push(' ');
            }
        }
        spaced.push(if c == b'_' || c == b'-' || c == b'.' { ' ' } else { c as char });
    }
    for p in spaced.to_ascii_lowercase().split_whitespace() {
        if p.len() > 2 && !tok::is_noise_pub(p) && !kw.contains(p) {
            out.push(p.to_string());
        }
    }
}

fn bump(m: &mut HashMap<(u32, u32, u32), u32>, k: (u32, u32, u32)) {
    *m.entry(k).or_insert(0) += 1;
}

/// Files per parallel batch. Bounded on purpose: the workers hold every token
/// of their batch as `String`s before the main thread interns them, so an
/// unbounded batch would hold the whole corpus's tokens in memory at once.
/// 256 files is a few MB and keeps every thread fed.
const BATCH: usize = 256;

pub fn build(paths: &[String], rels: &[String], cfg: &Cfg, threads: usize,
             cache_path: Option<&str>) -> (Interner, Agg)
{
    let cache = cache_path.map(fcache::load).unwrap_or_default();
    let mut fresh: HashMap<String, fcache::Entry> = HashMap::new();
    let mut hits = 0usize;
    let mut it = Interner::new();
    let mut a = Agg::default();
    let star = it.intern("*");
    let gap = it.intern(&cfg.gap);
    a.grow(it.list.len());
    a.fscope = vec![Vec::new(); paths.len()];
    let mut scope_files: BTreeMap<u32, HashSet<u32>> = BTreeMap::new();
    let mut pscope: BTreeMap<u32, HashSet<u32>> = BTreeMap::new();
    let mut contains: BTreeMap<u32, HashSet<u32>> = BTreeMap::new();
    let mut container: BTreeMap<u32, HashSet<u32>> = BTreeMap::new();
    let mut whole: BTreeMap<u32, HashSet<u32>> = BTreeMap::new();
    let mut fscope: Vec<HashSet<u32>> = vec![HashSet::new(); paths.len()];
    a.line_off.push(0);

    let mut pieces: Vec<String> = Vec::with_capacity(8);

    // PARALLEL FRONT END, SERIAL AGGREGATION.
    //
    // Reading, `_strip`, tokenising and the rustpython parse are per-file and
    // share nothing, and they are about half the build. Interning and every
    // table are shared mutable state, so those stay on this thread -- a lock
    // around them would serialise the same work while adding contention.
    //
    // Batched rather than one big fan-out so memory stays bounded: workers
    // hold their batch's tokens as Strings until this thread interns them.
    let done = AtomicUsize::new(0);
    let total = paths.len();
    let mut batch_start = 0usize;
    let mut pending: Vec<FileWork> = Vec::new();
    let mut pending_at = 0usize;

    for (fi, _path) in paths.iter().enumerate() {
        if fi >= batch_start + pending.len() || pending.is_empty() {
            batch_start = fi;
            let end = (fi + BATCH).min(total);
            let slice = &paths[fi..end];
            let nth = threads.max(1).min(slice.len().max(1));
            let chunk = (slice.len() + nth - 1) / nth;
            let mut parts: Vec<Vec<FileWork>> = Vec::new();
            let cache_ref = if cache.is_empty() { None } else { Some(&cache) };
            std::thread::scope(|sc| {
                let mut hs = Vec::new();
                for c in slice.chunks(chunk) {
                    let d = &done;
                    hs.push(sc.spawn(move || {
                        let mut v = Vec::with_capacity(c.len());
                        for p in c {
                            v.push(one_file(p, cache_ref));
                            let k = d.fetch_add(1, Ordering::Relaxed) + 1;
                            if k % 2000 == 0 {
                                eprintln!("    {k}/{total} files");
                            }
                        }
                        v
                    }));
                }
                for h in hs {
                    parts.push(h.join().unwrap_or_default());
                }
            });
            pending = parts.into_iter().flatten().collect();
            pending_at = batch_start;
        }
        let fi_u = fi as u32;
        let work = &pending[fi - pending_at];
        if !work.ok {
            continue;
        }
        if work.cached {
            hits += 1;
        }
        if cache_path.is_some() && !work.decl_failed {
            // DO NOT CACHE A PARSE FAILURE.
            //
            // A file rustpython could not read yields `{}` -- identical to a
            // file with no bindings. Cache that and the failure is baked in:
            // every later run gets `{}` from the cache, PARSE_FAILURES reads
            // zero, the warning never prints and .badparse.txt is empty, while
            // the bindings are still missing. The diagnostic would then be
            // wrong on precisely the warm runs that are most common.
            //
            // Re-parsing these each time costs almost nothing (they are a
            // handful of files) and keeps the count honest.
            fresh.insert(
                paths[fi].clone(),
                (work.hash, work.seqs.clone(), work.decls.clone()),
            );
        }
        let decls = &work.decls;
        let mut seqs: Vec<Vec<u32>> = Vec::with_capacity(work.seqs.len());
        for line in &work.seqs {
            let mut ids = Vec::with_capacity(line.len());
            for t in line {
                ids.push(it.intern(t));
            }
            seqs.push(ids);
        }
        a.grow(it.list.len());

        // df: FILES containing the token, from the union over the file.
        let mut seen_here: HashSet<u32> = HashSet::new();
        for s in &seqs {
            seen_here.extend(s.iter().copied());
        }
        for t in &seen_here {
            a.df[*t as usize] += 1;
        }

        // swapctx / omitctx, with the two one-sided backoffs.
        for s in &seqs {
            if s.len() < 3 {
                continue;
            }
            for i in 1..s.len() - 1 {
                let (p, c, n) = (s[i - 1], s[i], s[i + 1]);
                if cfg.swappable.contains(&it.list[c as usize]) {
                    bump(&mut a.swapctx, (p, n, c));
                    bump(&mut a.swapctx, (p, star, c));
                    bump(&mut a.swapctx, (star, n, c));
                }
                if cfg.omittable.contains(&it.list[c as usize]) {
                    bump(&mut a.omitctx, (p, n, c));
                    bump(&mut a.omitctx, (p, star, c));
                    bump(&mut a.omitctx, (star, n, c));
                }
            }
        }

        // lines / lindex / post. NOTE the asymmetry: lindex only for non-empty.
        for (li, s) in seqs.iter().enumerate() {
            let li_u = li as u32;
            if !s.is_empty() {
                let lid = a.line_file.len() as u32;
                a.line_file.push(fi_u);
                a.line_no.push(li_u);
                a.line_tok.extend_from_slice(s);
                a.line_off.push(a.line_tok.len() as u64);
                let uniq: HashSet<u32> = s.iter().copied().collect();
                let mut u: Vec<u32> = uniq.into_iter().collect();
                u.sort_unstable();
                for t in &u {
                    if a.lindex[*t as usize].len() < POST_CAP {
                        a.lindex[*t as usize].push(lid);
                    }
                }
            }
            let uniq: HashSet<u32> = s.iter().copied().collect();
            for t in uniq {
                if a.post[t as usize].len() < POST_CAP {
                    a.post[t as usize].push((fi_u, li_u));
                }
            }
        }

        // Scope words: path segments, then every class/def name in the file.
        let rel = &rels[fi];
        let stem = rel.strip_suffix(".py").unwrap_or(rel);
        let mut path_words: HashSet<String> = HashSet::new();
        for seg in stem.split('/') {
            pieces.clear();
            split_ident(seg, &cfg.keyword, &mut pieces);
            for p in pieces.iter() {
                path_words.insert(p.clone());
            }
            if seg.len() > 2 {
                path_words.insert(seg.to_ascii_lowercase());
            }
        }
        let mut scope_words = path_words.clone();
        for w in &path_words {
            let id = it.intern(w);
            pscope.entry(id).or_default().insert(fi_u);
        }
        a.grow(it.list.len());
        for s in &seqs {
            if s.len() > 1 {
                let head = &it.list[s[0] as usize];
                if cfg.decl_words.contains(head.as_str()) {
                    let nm = it.list[s[1] as usize].clone();
                    pieces.clear();
                    split_ident(&nm, &cfg.keyword, &mut pieces);
                    for p in pieces.iter() {
                        scope_words.insert(p.clone());
                    }
                    scope_words.insert(nm);
                }
            }
        }
        for w in &scope_words {
            let id = it.intern(w);
            a.grow(it.list.len());
            scope_files.entry(id).or_default().insert(fi_u);
            fscope[fi].insert(id);
        }

        for (cont, kids) in decls {
            let cid = it.intern(cont);
            a.grow(it.list.len());
            for k in kids {
                let kid = it.intern(k);
                a.grow(it.list.len());
                contains.entry(cid).or_default().insert(kid);
                container.entry(kid).or_default().insert(cid);
            }
        }

        // vocab and whole, over the file's whole token stream.
        let mut seen_split: HashSet<u32> = HashSet::new();
        for s in &seqs {
            for t in s {
                a.vocab[*t as usize] += 1;
                let text = &it.list[*t as usize];
                if text.as_bytes()[0].is_ascii_alphabetic() && seen_split.insert(*t) {
                    pieces.clear();
                    split_ident(text, &cfg.keyword, &mut pieces);
                    let owned: Vec<String> =
                        pieces.iter().filter(|p| *p != text).cloned().collect();
                    for p in owned {
                        let pid = it.intern(&p);
                        a.grow(it.list.len());
                        whole.entry(pid).or_default().insert(*t);
                    }
                }
            }
        }
    }

    // ---- post-build, in the Python's order -------------------------------
    // swapctx pruned by TOTAL support per (prev,next) key, not per row.
    let mut swap_tot: HashMap<(u32, u32), u32> = HashMap::new();
    for ((p, n, _t), c) in a.swapctx.iter() {
        *swap_tot.entry((*p, *n)).or_insert(0) += *c;
    }
    a.swapctx.retain(|(p, n, _t), _| swap_tot[&(*p, *n)] >= 8);

    // The gap pass runs BEFORE pruning omitctx, and only for existing keys.
    let mut omit_keys: HashSet<(u32, u32)> = HashSet::new();
    for ((p, n, _t), _) in a.omitctx.iter() {
        omit_keys.insert((*p, *n));
    }
    let mut lid = 0usize;
    while lid < a.line_file.len() {
        let s = &a.line_tok[a.line_off[lid] as usize..a.line_off[lid + 1] as usize];
        for i in 0..s.len().saturating_sub(1) {
            for k in [(s[i], s[i + 1]), (s[i], star), (star, s[i + 1])] {
                if omit_keys.contains(&k) {
                    bump(&mut a.omitctx, (k.0, k.1, gap));
                }
            }
        }
        lid += 1;
    }
    let mut omit_tot: HashMap<(u32, u32), u32> = HashMap::new();
    for ((p, n, _t), c) in a.omitctx.iter() {
        *omit_tot.entry((*p, *n)).or_insert(0) += *c;
    }
    a.omitctx.retain(|(p, n, _t), _| omit_tot[&(*p, *n)] >= 12);

    // A scope word owning >20% of the corpus names nothing.
    let n_f = paths.len().max(1) as f64;
    let drop_sf: Vec<u32> = scope_files
        .iter()
        .filter(|(_, fs)| fs.len() as f64 / n_f > 0.2)
        .map(|(k, _)| *k)
        .collect();
    for sw in &drop_sf {
        if let Some(fs) = scope_files.remove(sw) {
            for fi in fs {
                fscope[fi as usize].remove(sw);
            }
        }
        pscope.remove(sw);
    }
    let drop_ps: Vec<u32> = pscope
        .iter()
        .filter(|(_, fs)| fs.len() as f64 / n_f > 0.2)
        .map(|(k, _)| *k)
        .collect();
    for pw in &drop_ps {
        pscope.remove(pw);
    }

    let sortset = |m: BTreeMap<u32, HashSet<u32>>| -> BTreeMap<u32, Vec<u32>> {
        m.into_iter()
            .map(|(k, v)| {
                let mut x: Vec<u32> = v.into_iter().collect();
                x.sort_unstable();
                (k, x)
            })
            .collect()
    };
    a.whole = sortset(whole);
    a.pscope = sortset(pscope);
    a.scope_files = sortset(scope_files);
    a.contains = sortset(contains);
    a.container = sortset(container);
    a.fscope = fscope
        .into_iter()
        .map(|s| {
            let mut x: Vec<u32> = s.into_iter().collect();
            x.sort_unstable();
            x
        })
        .collect();
    if let Some(cp) = cache_path {
        eprintln!("c2e_build: {} of {} files from cache", hits, paths.len());
        fcache::save(cp, &fresh);
    }
    (it, a)
}
