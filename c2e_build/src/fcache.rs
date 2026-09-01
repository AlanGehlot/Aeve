//! fcache.rs -- the per-file cache, the same one `Web.build` keeps.
//!
//! Python stores `(content_sig, tokenised_lines, declared_in)` per path in
//! `.c2e_web_files_<SCHEMA>.pkl`, which is why a warm Python build is 78s
//! instead of 198s: it skips tokenising AND parsing, the two stages this crate
//! exists to make fast. Without the same cache the Rust build redoes all of it
//! every run, which is why it looked SLOWER than Python in a warm comparison
//! while being ~13x faster cold.
//!
//! KEYED ON CONTENT, NOT mtime -- the one thing that must not be got wrong.
//! `plant_bugs` writes the same twenty edits from the same seed before every
//! run and reverts them after, so the BYTES repeat while the timestamps never
//! do. An mtime key would miss on every single run, which is exactly the bug
//! `Web.build`'s comment records having already been made once.
//!
//! The hash is FNV-1a, not SHA-1: this cache is only ever compared against
//! itself, so it needs to be fast and collision-free across ~20k files, not
//! cryptographic. A wrong hit would be a silently stale corpus, so the LENGTH
//! is folded in too -- a collision now needs to match on both.
//!
//! FORMAT (little-endian)
//!   "C2FC" | version u32 | n_entries u32
//!   per entry: path, hash u64, n_lines u32,
//!              per line: n_tokens u32, tokens
//!              n_containers u32, per: name, n_kids u32, kids
//!   (strings are len u32 + utf8 bytes)

use crate::decl::Decls;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::io::{BufWriter, Read, Write};

pub type Entry = (u64, Vec<Vec<String>>, Decls);

pub fn hash(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100_0000_01b3);
    }
    // Fold the length in: a collision must now match on content AND size.
    h ^ (bytes.len() as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)
}

fn rd_u32(r: &mut impl Read) -> Option<u32> {
    let mut b = [0u8; 4];
    r.read_exact(&mut b).ok()?;
    Some(u32::from_le_bytes(b))
}
fn rd_u64(r: &mut impl Read) -> Option<u64> {
    let mut b = [0u8; 8];
    r.read_exact(&mut b).ok()?;
    Some(u64::from_le_bytes(b))
}
fn rd_str(r: &mut impl Read) -> Option<String> {
    let n = rd_u32(r)? as usize;
    let mut v = vec![0u8; n];
    r.read_exact(&mut v).ok()?;
    Some(String::from_utf8_lossy(&v).into_owned())
}
fn w32(w: &mut impl Write, v: u32) {
    let _ = w.write_all(&v.to_le_bytes());
}
fn wstr(w: &mut impl Write, s: &str) {
    w32(w, s.len() as u32);
    let _ = w.write_all(s.as_bytes());
}

pub fn load(path: &str) -> HashMap<String, Entry> {
    let mut out = HashMap::new();
    let f = match std::fs::File::open(path) {
        Ok(f) => f,
        Err(_) => return out,
    };
    let mut r = std::io::BufReader::with_capacity(1 << 20, f);
    let mut magic = [0u8; 4];
    if r.read_exact(&mut magic).is_err() || &magic != b"C2FC" {
        return out;
    }
    // A version bump invalidates rather than misreads. The tokeniser has
    // changed twice already (the numeric-literal fix, the UTF-8 fix), and each
    // time every cached sequence became wrong.
    if rd_u32(&mut r) != Some(CACHE_VERSION) {
        return out;
    }
    let n = match rd_u32(&mut r) {
        Some(n) => n,
        None => return out,
    };
    for _ in 0..n {
        let (path, h, nl) = match (rd_str(&mut r), rd_u64(&mut r), rd_u32(&mut r)) {
            (Some(a), Some(b), Some(c)) => (a, b, c),
            _ => return out,
        };
        let mut seqs = Vec::with_capacity(nl as usize);
        for _ in 0..nl {
            let nt = match rd_u32(&mut r) {
                Some(v) => v,
                None => return out,
            };
            let mut line = Vec::with_capacity(nt as usize);
            for _ in 0..nt {
                match rd_str(&mut r) {
                    Some(s) => line.push(s),
                    None => return out,
                }
            }
            seqs.push(line);
        }
        let nc = match rd_u32(&mut r) {
            Some(v) => v,
            None => return out,
        };
        let mut d: Decls = BTreeMap::new();
        for _ in 0..nc {
            let name = match rd_str(&mut r) {
                Some(s) => s,
                None => return out,
            };
            let nk = match rd_u32(&mut r) {
                Some(v) => v,
                None => return out,
            };
            let mut kids = BTreeSet::new();
            for _ in 0..nk {
                match rd_str(&mut r) {
                    Some(s) => {
                        kids.insert(s);
                    }
                    None => return out,
                }
            }
            d.insert(name, kids);
        }
        out.insert(path, (h, seqs, d));
    }
    out
}

pub const CACHE_VERSION: u32 = 1;

pub fn save(path: &str, m: &HashMap<String, Entry>) {
    let f = match std::fs::File::create(path) {
        Ok(f) => f,
        Err(_) => return,
    };
    let mut w = BufWriter::with_capacity(1 << 22, f);
    let _ = w.write_all(b"C2FC");
    w32(&mut w, CACHE_VERSION);
    w32(&mut w, m.len() as u32);
    for (p, (h, seqs, d)) in m {
        wstr(&mut w, p);
        let _ = w.write_all(&h.to_le_bytes());
        w32(&mut w, seqs.len() as u32);
        for line in seqs {
            w32(&mut w, line.len() as u32);
            for t in line {
                wstr(&mut w, t);
            }
        }
        w32(&mut w, d.len() as u32);
        for (c, kids) in d {
            wstr(&mut w, c);
            w32(&mut w, kids.len() as u32);
            for k in kids {
                wstr(&mut w, k);
            }
        }
    }
    let _ = w.flush();
}
