//! agg.rs -- the aggregation half of `Web.build`, and the binary it writes.
//!
//! WHY A BINARY AND NOT JSON
//!
//! `c2e_extract` streams JSON lines, which is right for its output: a few
//! thousand units. This produces the tables `Web.build` produces, and measured
//! on one corpus they are 84% `lines`, `post` and `lindex` -- pure integers,
//! 264MB of pickle on ha_core. As JSON that is larger than the source it came
//! from and Python would spend longer parsing it than it now spends building
//! it, which would make the port a loss.
//!
//! So: a string table plus CSR integer arrays, which Python reads with
//! `numpy.fromfile` at memcpy speed.
//!
//! WHY PYTHON STILL REBUILDS THE DICTS
//!
//! It would be faster again to hand Python array-backed objects and let the
//! query side index into them. It would also mean rewriting `lindex[t]`,
//! `post[t]` and `swapctx[(a,b)]` throughout a query path that currently
//! scores 20/20 and 48/48 -- the first change in this effort to touch code
//! already known to work, with the failure mode being a few cases quietly
//! dropping out and no error anywhere.
//!
//! Rebuilding real dicts from flat arrays is a tight loop over ints with no
//! per-token regex, no `split_ident`, no `defaultdict` miss. It keeps the
//! entire query side untouched and still moves the expensive work here.
//!
//! LAYOUT  (all little-endian; u32 unless stated)
//!   magic "C2EB" | version u32 | n_tok u32 | n_files u32 | n_lines u32
//!   strings:  n_tok  x (len u32, utf8 bytes)     -- token id -> text
//!   paths:    n_files x (len u32, utf8 bytes)
//!   vocab:    n_tok  x u32                        -- corpus count
//!   df:       n_tok  x u32                        -- files containing
//!   lines:    n_lines x (file u32, lineno u32)
//!             + offsets (n_lines+1) x u64 + token ids
//!   lindex:   n_tok+1 x u64 offsets + line ids
//!   post:     n_tok+1 x u64 offsets + (file,lineno) pairs
//!   whole:    n_piece x (piece_id u32) + CSR to token ids
//!   ctx:      n_rows x (prev u32, next u32, tok u32, count u32) x2 tables
//!   sets:     contains/container/scope_files/fscope/pscope as CSR
//!
//! Every table is emitted in TOKEN ID ORDER so Python can slice without a
//! lookup, and ids are assigned in first-seen order so a rebuild is stable.

use std::collections::{BTreeMap, HashMap};
use std::io::{BufWriter, Write};

pub struct Interner {
    pub map: HashMap<String, u32>,
    pub list: Vec<String>,
}

impl Interner {
    pub fn new() -> Self {
        Interner { map: HashMap::new(), list: Vec::new() }
    }
    pub fn intern(&mut self, s: &str) -> u32 {
        if let Some(&i) = self.map.get(s) {
            return i;
        }
        let i = self.list.len() as u32;
        self.map.insert(s.to_string(), i);
        self.list.push(s.to_string());
        i
    }
}

/// Caps copied from the Python: "a cap, not a filter".
pub const POST_CAP: usize = 40000;

#[derive(Default)]
pub struct Agg {
    pub vocab: Vec<u32>,
    pub df: Vec<u32>,
    pub line_file: Vec<u32>,
    pub line_no: Vec<u32>,
    pub line_off: Vec<u64>,
    pub line_tok: Vec<u32>,
    pub lindex: Vec<Vec<u32>>,
    pub post: Vec<Vec<(u32, u32)>>,
    pub whole: BTreeMap<u32, Vec<u32>>,
    pub swapctx: HashMap<(u32, u32, u32), u32>,
    pub omitctx: HashMap<(u32, u32, u32), u32>,
    pub pscope: BTreeMap<u32, Vec<u32>>,
    pub scope_files: BTreeMap<u32, Vec<u32>>,
    pub fscope: Vec<Vec<u32>>,
    pub contains: BTreeMap<u32, Vec<u32>>,
    pub container: BTreeMap<u32, Vec<u32>>,
}

impl Agg {
    pub fn grow(&mut self, n: usize) {
        while self.vocab.len() < n {
            self.vocab.push(0);
            self.df.push(0);
            self.lindex.push(Vec::new());
            self.post.push(Vec::new());
        }
    }
}

fn w32<W: Write>(w: &mut W, v: u32) {
    let _ = w.write_all(&v.to_le_bytes());
}
fn w64<W: Write>(w: &mut W, v: u64) {
    let _ = w.write_all(&v.to_le_bytes());
}
fn wstr<W: Write>(w: &mut W, s: &str) {
    w32(w, s.len() as u32);
    let _ = w.write_all(s.as_bytes());
}

/// CSR from a map keyed by id: keys array, offsets, values.
fn wcsr_map<W: Write>(w: &mut W, m: &BTreeMap<u32, Vec<u32>>) {
    w32(w, m.len() as u32);
    for k in m.keys() {
        w32(w, *k);
    }
    let mut off: u64 = 0;
    w64(w, 0);
    for v in m.values() {
        off += v.len() as u64;
        w64(w, off);
    }
    for v in m.values() {
        for x in v {
            w32(w, *x);
        }
    }
}

fn wcsr_vec<W: Write>(w: &mut W, v: &[Vec<u32>]) {
    w32(w, v.len() as u32);
    let mut off: u64 = 0;
    w64(w, 0);
    for e in v {
        off += e.len() as u64;
        w64(w, off);
    }
    for e in v {
        for x in e {
            w32(w, *x);
        }
    }
}

fn wctx<W: Write>(w: &mut W, m: &HashMap<(u32, u32, u32), u32>) {
    // Sorted so the file is byte-stable for the same corpus -- a build that
    // differs only in HashMap iteration order would defeat any checksum
    // comparison between two runs.
    let mut rows: Vec<_> = m.iter().collect();
    rows.sort_by_key(|(k, _)| **k);
    w32(w, rows.len() as u32);
    for ((a, b, t), c) in rows {
        w32(w, *a);
        w32(w, *b);
        w32(w, *t);
        w32(w, *c);
    }
}

pub fn write<W: Write>(w: &mut BufWriter<W>, it: &Interner, paths: &[String], a: &Agg) {
    let _ = w.write_all(b"C2EB");
    w32(w, 2); // format version; bump when the layout changes
    w32(w, it.list.len() as u32);
    w32(w, paths.len() as u32);
    w32(w, a.line_file.len() as u32);
    for s in &it.list {
        wstr(w, s);
    }
    for p in paths {
        wstr(w, p);
    }
    for v in &a.vocab {
        w32(w, *v);
    }
    for v in &a.df {
        w32(w, *v);
    }
    for i in 0..a.line_file.len() {
        w32(w, a.line_file[i]);
        w32(w, a.line_no[i]);
    }
    for o in &a.line_off {
        w64(w, *o);
    }
    for t in &a.line_tok {
        w32(w, *t);
    }
    wcsr_vec(w, &a.lindex);
    // post: pairs, so a CSR of 2x u32
    w32(w, a.post.len() as u32);
    let mut off: u64 = 0;
    w64(w, 0);
    for e in &a.post {
        off += e.len() as u64;
        w64(w, off);
    }
    for e in &a.post {
        for (f, l) in e {
            w32(w, *f);
            w32(w, *l);
        }
    }
    wcsr_map(w, &a.whole);
    wctx(w, &a.swapctx);
    wctx(w, &a.omitctx);
    wcsr_map(w, &a.pscope);
    wcsr_map(w, &a.scope_files);
    wcsr_vec(w, &a.fscope);
    wcsr_map(w, &a.contains);
    wcsr_map(w, &a.container);
    let _ = w.flush();
}
