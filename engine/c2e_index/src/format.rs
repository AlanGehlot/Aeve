//! THE ON-DISK LAYOUT. One file, little-endian u32 throughout, every section
//! aligned to 8 bytes so a reader can mmap it and index straight in.
//!
//! WHY FLAT ARRAYS AND INTERNED IDS
//! The Python index held the same information in dicts of lists of tuples:
//! 2,621 MB live for 751 files, against 25 MB when pickled -- 104x, because
//! every posting was a separate Python object paying its own header. Here a
//! posting is a u32. Nothing is allocated per posting, per line or per token
//! beyond the arena it lives in.
//!
//! WHAT IS NOT STORED, DELIBERATELY
//! `post[tok] -> [(file, line)]` is not a section. It is `lindex[tok]` mapped
//! through `lines`, so storing it duplicates 2.72 million entries to save one
//! indirection. In Python it was the single largest structure in the index.
//!
//!   magic    8   b"AEVEIDX1"
//!   header  N_SECTIONS x u64 section offsets, then n_files/n_tokens/n_lines
//!           as u64. THE COUNT IS `N_SECTIONS` BELOW AND NOWHERE ELSE -- this
//!           comment said 10 and the Python reader said 17 while the writer
//!           wrote 21, and a reader that is short by four slots reads every
//!           offset from the wrong place and reports no error.
//!
//!   FILES     u32 count, (count+1) u32 offsets, utf8 blob
//!   TOKENS    u32 count, (count+1) u32 offsets, utf8 blob  -- SORTED, so a
//!             reader binary-searches it and needs no hash map
//!   LINES     n x u32 file_id | n x u32 line_no | (n+1) x u32 tok offset
//!   LINETOK   u32 total, then u32 token ids (the tokens of every line, in
//!             order, sliced by the LINES tok offsets)
//!   POST      (n_tokens+1) x u32 offsets, then u32 line ids
//!   TF        n_tokens x u32   total occurrences
//!   DF        n_tokens x u32   distinct files

pub const MAGIC: &[u8; 8] = b"AEVEIDX1";
pub const N_SECTIONS: usize = 21;

pub const S_FILES: usize = 0;
pub const S_TOKENS: usize = 1;
pub const S_LINES: usize = 2;
pub const S_LINETOK: usize = 3;
pub const S_POST: usize = 4;
pub const S_TF: usize = 5;
pub const S_DF: usize = 6;
/// TOKEN CLASS AND WEIGHT, RESOLVED AT BUILD TIME.
///
/// `tok_class` is a pure function of the token text and the corpus-union
/// KEYWORD/PUNCT sets, and those sets are fixed once the walk is done. Storing
/// the answer here is what lets the scorer run without the grammar: otherwise
/// every scored line would need the `.scm` rules loaded to ask whether "(" is
/// punctuation. The values are EMITTED BY PYTHON, not recomputed here, so the
/// classification has exactly one definition.
pub const S_CLASS: usize = 7;
pub const S_CTXTOK: usize = 8;
pub const S_SWAPCTX: usize = 9;
pub const S_OMITCTX: usize = 10;
pub const S_NUMCTX: usize = 11;
pub const S_NUMVAL: usize = 12;
pub const S_PSCOPE: usize = 13;
pub const S_SCOPE: usize = 14;
pub const S_CONTAINS: usize = 15;
pub const S_WHOLE: usize = 16;
/// PER-OCCURRENCE DATA THE SCORER NEEDS AND THE BUILDER ALREADY HAD.
///
/// `oddity` asks of every position whether it is a string piece, a
/// capital-spelled keyword or a numeric literal -- and what that literal was.
/// The builder knew all four and threw them away after building the context
/// tables, so a scorer reading the index could not reproduce the very
/// statistics the index was built from.
pub const S_LINEKIND: usize = 17;   // n_linetok x u8
pub const S_LINENUM: usize = 18;    // n_linetok x u32 (numval id, MAX if none)
/// Per token: bit0 swappable, bit1 omittable, bit2 kw_ident.
/// `kw_ident` is DERIVED at build time -- an omittable token used where only a
/// name can go, three times or more -- and there is no way to recompute it
/// from the index alone, so it is stored.
pub const S_TOKFLAG: usize = 19;    // n_tokens x u8
/// token id -> context-key id, with a string piece mapped onto "#str".
pub const S_TOK2CTX: usize = 20;    // n_tokens x u32

/// A STRING -> SET OF u32 MAP, self-contained: its own sorted key table, then
/// offsets, then the values. `pscope`, `scope_files`, `contains` and `whole`
/// are all this shape, so they are all one writer and one reader.
///
///   (sorted string table: count, offsets, blob)
///   (count+1) x u32 value offsets
///   n_values x u32
pub fn write_smap(o: &mut Out, keys: &[String], offs: &[u32], vals: &[u32]) {
    write_strings(o, keys);
    o.align8();
    for &v in offs {
        o.u32(v);
    }
    for &v in vals {
        o.u32(v);
    }
}

/// A CONTEXT TABLE: keys sorted by (left, right), each with a run of
/// (token, count). Keys live in their own string space -- CTXTOK -- because
/// they are not vocabulary: they include the wildcard "*" and the
/// end-of-line "$", and they map a string-piece neighbour onto "#str".
///
///   u32 n_keys
///   n_keys x (u32 left, u32 right)      sorted
///   (n_keys+1) x u32 entry offsets
///   n_entries x (u32 token, u32 count)
pub fn write_ctx(o: &mut Out, keys: &[(u32, u32)], offs: &[u32], ents: &[(u32, u32)]) {
    o.align8();
    o.u32(keys.len() as u32);
    for &(l, r) in keys {
        o.u32(l);
        o.u32(r);
    }
    for &v in offs {
        o.u32(v);
    }
    for &(t, c) in ents {
        o.u32(t);
        o.u32(c);
    }
}

pub struct Out {
    pub buf: Vec<u8>,
}

impl Out {
    pub fn new() -> Self {
        Out { buf: Vec::with_capacity(1 << 20) }
    }
    pub fn u32(&mut self, v: u32) {
        self.buf.extend_from_slice(&v.to_le_bytes());
    }
    pub fn u64(&mut self, v: u64) {
        self.buf.extend_from_slice(&v.to_le_bytes());
    }
    pub fn bytes(&mut self, b: &[u8]) {
        self.buf.extend_from_slice(b);
    }
    /// Sections start 8-aligned so a reader can cast without copying.
    pub fn align8(&mut self) {
        while self.buf.len() % 8 != 0 {
            self.buf.push(0);
        }
    }
    pub fn pos(&self) -> u64 {
        self.buf.len() as u64
    }
    pub fn patch_u64(&mut self, at: usize, v: u64) {
        self.buf[at..at + 8].copy_from_slice(&v.to_le_bytes());
    }
}

/// count + (count+1) offsets + blob. Used for both the file list and the
/// token list; the only difference is that tokens are sorted first.
pub fn write_strings(o: &mut Out, items: &[String]) {
    o.align8();
    o.u32(items.len() as u32);
    let mut off: u32 = 0;
    o.u32(0);
    for s in items {
        off += s.len() as u32;
        o.u32(off);
    }
    for s in items {
        o.bytes(s.as_bytes());
    }
}
