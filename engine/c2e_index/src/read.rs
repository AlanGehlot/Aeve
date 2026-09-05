//! Read an AEVEIDX1 index from Rust. Borrowed, not parsed: every accessor is
//! an offset into one buffer, so opening costs a read and nothing else.
//!
//! THE BUFFER IS ALIGNED ON PURPOSE. `std::fs::read` returns a `Vec<u8>`
//! aligned to 1, and every u32 slice in this file would then be an unaligned
//! read -- undefined behaviour, not merely slow. So the file is read into a
//! `Vec<u64>` and viewed as bytes, which guarantees 8-byte alignment, and the
//! writer aligns every section to 8 to match.

use crate::format::*;

pub struct Owned {
    _v: Vec<u64>,
    len: usize,
    ptr: *const u8,
}

impl Owned {
    pub fn open(path: &str) -> std::io::Result<Owned> {
        use std::io::Read;
        let mut f = std::fs::File::open(path)?;
        let len = f.metadata()?.len() as usize;
        let mut v: Vec<u64> = vec![0; len.div_ceil(8)];
        {
            let b = unsafe {
                std::slice::from_raw_parts_mut(v.as_mut_ptr() as *mut u8, len)
            };
            f.read_exact(b)?;
        }
        let ptr = v.as_ptr() as *const u8;
        Ok(Owned { _v: v, len, ptr })
    }
    pub fn bytes(&self) -> &[u8] {
        unsafe { std::slice::from_raw_parts(self.ptr, self.len) }
    }
}

fn u32_at(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([b[at], b[at + 1], b[at + 2], b[at + 3]])
}
fn u64_at(b: &[u8], at: usize) -> u64 {
    let mut a = [0u8; 8];
    a.copy_from_slice(&b[at..at + 8]);
    u64::from_le_bytes(a)
}
fn u32s(b: &[u8], at: usize, n: usize) -> &[u32] {
    debug_assert!(at % 4 == 0, "unaligned u32 slice at {at}");
    unsafe { std::slice::from_raw_parts(b.as_ptr().add(at) as *const u32, n) }
}
fn align8(x: usize) -> usize { x + ((8 - x % 8) % 8) }

/// count + (count+1) offsets + blob, read in place.
//: A borrowed view of four numbers -- copying it is copying a slice
//: reference and three offsets, which is what `Copy` is for. Without it
//: `Index::new` cannot both store the token table and read three keyword
//: ids out of it.
#[derive(Clone, Copy)]
struct Strs<'a> { b: &'a [u8], n: usize, off: usize, base: usize }

impl<'a> Strs<'a> {
    fn at(b: &'a [u8], at: usize) -> Strs<'a> {
        let a = align8(at);
        let n = u32_at(b, a) as usize;
        let off = a + 4;
        Strs { b, n, off, base: off + 4 * (n + 1) }
    }
    fn get(&self, i: usize) -> &'a [u8] {
        let s = u32_at(self.b, self.off + 4 * i) as usize;
        let e = u32_at(self.b, self.off + 4 * i + 4) as usize;
        &self.b[self.base + s..self.base + e]
    }
    #[allow(dead_code)]
    fn end(&self) -> usize {
        self.base + u32_at(self.b, self.off + 4 * self.n) as usize
    }
    /// The tables are written sorted, so this is a binary search and the
    /// reader needs no map of its own.
    fn find(&self, k: &[u8]) -> Option<u32> {
        let (mut lo, mut hi) = (0usize, self.n);
        while lo < hi {
            let m = (lo + hi) / 2;
            if self.get(m) < k { lo = m + 1 } else { hi = m }
        }
        if lo < self.n && self.get(lo) == k { Some(lo as u32) } else { None }
    }
}

/// One context table: sorted (l, r) keys, offsets, then (token, count) pairs.
struct CtxT { n: usize, keys: usize, offs: usize, ents: usize }

pub struct Index<'a> {
    b: &'a [u8],
    pub n_files: u64,
    pub n_tokens: u64,
    pub n_lines: u64,
    l_file: usize,
    l_no: usize,
    l_tokoff: usize,
    files: Strs<'a>,
    //: THE TOKEN TABLE ITSELF, not just the ids into it. `new` built a `Strs`
    //: over S_TOKENS to resolve three keywords and then dropped it, so
    //: nothing could turn a token id back into its text -- which is all a
    //: scope pass, or any command that reports names, ever needs.
    toks: Strs<'a>,
    linetok: usize,
    linekind: usize,
    linenum: usize,
    df: usize,
    cls: usize,
    wt: usize,
    flag: usize,
    tok2ctx: usize,
    ctx: [CtxT; 3],
    star: u32,
    end: u32,
    strv: u32,
    head_skip: [u32; 3],
}

impl<'a> Index<'a> {
    pub fn new(b: &'a [u8]) -> Index<'a> {
        assert_eq!(&b[..8], MAGIC, "not an AEVEIDX1 index");
        let sec = |i: usize| u64_at(b, 8 + i * 8) as usize;
        let n_files = u64_at(b, 8 + N_SECTIONS * 8);
        let n_tokens = u64_at(b, 8 + N_SECTIONS * 8 + 8);
        let n_lines = u64_at(b, 8 + N_SECTIONS * 8 + 16) as usize;

        let toks = Strs::at(b, sec(S_TOKENS));
        let ctxs = Strs::at(b, sec(S_CTXTOK));

        let ln = align8(sec(S_LINES));
        let lt = align8(sec(S_LINETOK));
        let cl = align8(sec(S_CLASS));
        let wt = align8(cl + n_tokens as usize);

        let mk = |s: usize| -> CtxT {
            let a = align8(s);
            let n = u32_at(b, a) as usize;
            CtxT { n, keys: a + 4, offs: a + 4 + 8 * n,
                   ents: a + 4 + 8 * n + 4 * (n + 1) }
        };
        Index {
            b, n_files, n_tokens, n_lines: n_lines as u64,
            l_file: ln,
            l_no: ln + 4 * n_lines,
            l_tokoff: ln + 8 * n_lines,
            files: Strs::at(b, sec(S_FILES)),
            toks,
            linetok: lt + 4,
            linekind: align8(sec(S_LINEKIND)),
            linenum: align8(sec(S_LINENUM)),
            df: align8(sec(S_DF)),
            cls: cl, wt,
            flag: align8(sec(S_TOKFLAG)),
            tok2ctx: align8(sec(S_TOK2CTX)),
            ctx: [mk(sec(S_SWAPCTX)), mk(sec(S_OMITCTX)), mk(sec(S_NUMCTX))],
            star: ctxs.find(b"*").unwrap_or(u32::MAX),
            end: ctxs.find(b"$").unwrap_or(u32::MAX),
            strv: ctxs.find(b"#str").unwrap_or(u32::MAX),
            head_skip: [toks.find(b"import").unwrap_or(u32::MAX),
                        toks.find(b"from").unwrap_or(u32::MAX),
                        toks.find(b"class").unwrap_or(u32::MAX)],
        }
    }

    #[inline] pub fn star_id(&self) -> u32 { self.star }
    #[inline] pub fn end_id(&self) -> u32 { self.end }
    #[inline] pub fn df(&self, t: u32) -> u32 { u32_at(self.b, self.df + 4 * t as usize) }
    #[inline] pub fn class(&self, t: u32) -> u8 { self.b[self.cls + t as usize] }
    #[inline] pub fn weight(&self, t: u32) -> f64 {
        let p = self.wt + 8 * t as usize;
        let mut a = [0u8; 8];
        a.copy_from_slice(&self.b[p..p + 8]);
        f64::from_le_bytes(a)
    }
    #[inline] fn flag(&self, t: u32) -> u8 { self.b[self.flag + t as usize] }
    #[inline] pub fn is_swappable(&self, t: u32) -> bool { self.flag(t) & 1 != 0 }
    #[inline] pub fn is_omittable(&self, t: u32) -> bool { self.flag(t) & 2 != 0 }
    #[inline] pub fn is_kw_ident(&self, t: u32) -> bool { self.flag(t) & 4 != 0 }
    #[inline] pub fn is_head_skip(&self, t: u32) -> bool { self.head_skip.contains(&t) }

    /// What a token counts as when it is a NEIGHBOUR: a string piece is the
    /// string it came from, not a word in the syntax.
    #[inline] pub fn ctx_of(&self, t: u32, kind: u8) -> u32 {
        if kind == 1 { self.strv } else { u32_at(self.b, self.tok2ctx + 4 * t as usize) }
    }
    #[inline] pub fn line_file(&self, lid: u32) -> u32 {
        u32_at(self.b, self.l_file + 4 * lid as usize)
    }
    #[inline] pub fn line_no(&self, lid: u32) -> u32 {
        u32_at(self.b, self.l_no + 4 * lid as usize)
    }
    /// A file's path, as the corpus walk saw it.
    ///
    /// FILES IS NOT SORTED -- it is in walk order, because `fi` indexes into
    /// it and the Python side numbers files the same way. So `Strs::find` (a
    /// binary search) must never be pointed at this table; build a map.
    /// A token id back to its text. The table is utf8 and was written by the
    /// same tokeniser Python uses, so this is the identical string -- and
    /// `SPiece`, `CapKw` and `NumTok` are all `str` subclasses on that side,
    /// so a plain string compares and hashes the same as the typed one.
    pub fn tok(&self, t: u32) -> &'a str {
        std::str::from_utf8(self.toks.get(t as usize)).unwrap_or("")
    }

    pub fn file(&self, fi: u32) -> &'a str {
        std::str::from_utf8(self.files.get(fi as usize)).unwrap_or("")
    }
    /// `Web.is_test`. A PLANTED DEFECT IS NEVER IN A TEST, and a test file
    /// holding a top-3 slot is one the true line cannot occupy -- 28 of 60 on
    /// ha_core before Python demoted them. Same three rules, same order.
    pub fn is_test(&self, fi: u32) -> bool {
        let r = self.file(fi).replace('\\', "/").to_lowercase();
        r.contains("/tests/") || r.contains("/test_")
            || r.ends_with("/conftest.py")
    }
    #[inline] pub fn line_span(&self, lid: u32) -> (usize, usize) {
        (u32_at(self.b, self.l_tokoff + 4 * lid as usize) as usize,
         u32_at(self.b, self.l_tokoff + 4 * lid as usize + 4) as usize)
    }
    #[inline] pub fn linetok(&self, a: usize, b: usize) -> &'a [u32] {
        u32s(self.b, self.linetok + 4 * a, b - a)
    }
    #[inline] pub fn linekinds(&self, a: usize, b: usize) -> &'a [u8] {
        &self.b[self.linekind + a..self.linekind + b]
    }
    #[inline] pub fn linenums(&self, a: usize, b: usize) -> &'a [u32] {
        u32s(self.b, self.linenum + 4 * a, b - a)
    }

    // ---- context tables: 0 swap, 1 omit, 2 num ----------------------------
    pub fn ctx_row(&self, table: u8, l: u32, r: u32) -> Option<usize> {
        let t = &self.ctx[table as usize];
        let (mut lo, mut hi) = (0usize, t.n);
        while lo < hi {
            let m = (lo + hi) / 2;
            let kl = u32_at(self.b, t.keys + 8 * m);
            let kr = u32_at(self.b, t.keys + 8 * m + 4);
            if (kl, kr) < (l, r) { lo = m + 1 } else { hi = m }
        }
        if lo < t.n
            && u32_at(self.b, t.keys + 8 * lo) == l
            && u32_at(self.b, t.keys + 8 * lo + 4) == r
        {
            Some((table as usize) << 32 | lo)
        } else {
            None
        }
    }
    fn row_span(&self, row: usize) -> (&CtxT, usize, usize) {
        let t = &self.ctx[row >> 32];
        let i = row & 0xffff_ffff;
        (t, u32_at(self.b, t.offs + 4 * i) as usize,
            u32_at(self.b, t.offs + 4 * i + 4) as usize)
    }
    pub fn ctx_sum(&self, row: usize) -> u32 {
        let (t, a, b) = self.row_span(row);
        (a..b).map(|j| u32_at(self.b, t.ents + 8 * j + 4)).sum()
    }
    pub fn ctx_sum_of(&self, row: usize, fam: &[u32]) -> u32 {
        let (t, a, b) = self.row_span(row);
        (a..b).filter(|j| fam.contains(&u32_at(self.b, t.ents + 8 * j)))
              .map(|j| u32_at(self.b, t.ents + 8 * j + 4)).sum()
    }
    pub fn ctx_get(&self, row: usize, tok: u32) -> u32 {
        let (t, a, b) = self.row_span(row);
        for j in a..b {
            if u32_at(self.b, t.ents + 8 * j) == tok {
                return u32_at(self.b, t.ents + 8 * j + 4);
            }
        }
        0
    }
    pub fn ctx_argmax(&self, row: usize) -> (u32, u32) {
        let (t, a, b) = self.row_span(row);
        let mut best = (u32::MAX, 0u32);
        for j in a..b {
            let c = u32_at(self.b, t.ents + 8 * j + 4);
            if c > best.1 { best = (u32_at(self.b, t.ents + 8 * j), c) }
        }
        best
    }
    /// THE FAMILY: only swappable alternatives count toward the total, so a
    /// slot the corpus also fills with names does not dilute the probability
    /// of the operator that is actually there.
    pub fn ctx_family(&self, table: u8, l: u32, r: u32) -> Vec<u32> {
        match self.ctx_row(table, l, r) {
            None => Vec::new(),
            Some(row) => {
                let (t, a, b) = self.row_span(row);
                (a..b).map(|j| u32_at(self.b, t.ents + 8 * j))
                      .filter(|&x| x != u32::MAX && self.is_swappable(x))
                      .collect()
            }
        }
    }
}
