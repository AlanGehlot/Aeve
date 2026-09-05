//! c2e_index -- build the token-web index as a flat, mmap-able file.
//!
//! WHY THIS EXISTS
//! The Python index is 2,621 MB live for 751 source files and pickles to 25
//! MB. That 104x is not information, it is Python object headers: every
//! posting was a tuple in a list in a dict. At 3.5 MB per file the index
//! cannot hold a large repository in memory at all -- Chromium's 23,024 files
//! were OOM-killed at 6 GB, twice, with the build only 90% done.
//!
//! WHAT MOVED AND WHAT DID NOT
//! Only the STORAGE moved. Tokenisation stays in Python, because it runs on
//! tree-sitter through `queries/<lang>/highlights.scm` and that is what makes
//! the tool work on 366 languages rather than the handful a hand-rolled
//! lexer would reach. Re-implementing it here would either pull in the C
//! grammars -- and with them the toolchain this crate exists to avoid -- or
//! replace a parser with brace-counting, which is acceptable for keyword
//! extraction (`c2e_extract`) and is NOT acceptable for the index that
//! decides which lines a query can reach.
//!
//! So Python parses and streams; this builds and stores.
//!
//! INPUT, on stdin, one record per line, tab-separated:
//!     F <TAB> path                       declares file N (in order, from 0)
//!     L <TAB> lineno <TAB> tok tok tok   a line of the current file
//! Tokens are separated by 0x01, never whitespace, because a token may be
//! "(" or "#str" or contain anything the grammar calls a token.
//!
//! USAGE
//!     python3 emit.py <root> | c2e_index build <out.bin>
//!     c2e_index stat <out.bin>

mod format;
mod read;
mod score;
use format::*;
use std::collections::HashMap;

type Ctx = HashMap<(u32, u32), HashMap<u32, u32>>;

/// THE EXACT PAIR IS TOO SPECIFIC TO FIRE. Measured on twenty planted bugs,
/// eleven target lines had no swappable position with any context at all, so
/// every position is also counted against its left neighbour alone and its
/// right neighbour alone, and `oddity` backs off to those.
fn bump3(m: &mut Ctx, l: u32, r: u32, star: u32, t: u32) {
    for k in [(l, r), (l, star), (star, r)] {
        *m.entry(k).or_default().entry(t).or_insert(0) += 1;
    }
}
use std::io::{self, BufWriter, Read, Write};

struct Build {
    files: Vec<String>,
    /// token text -> dense id, assigned on first sight
    tok_id: HashMap<String, u32>,
    tok_text: Vec<String>,
    /// per line
    l_file: Vec<u32>,
    l_no: Vec<u32>,
    l_tokoff: Vec<u32>,
    linetok: Vec<u32>,
    /// per token
    tf: Vec<u32>,
    /// (token, line) pairs, sorted into postings at the end
    post_pairs: Vec<(u32, u32)>,
    /// last file a token was seen in, to count document frequency in one pass
    df: Vec<u32>,
    df_last: Vec<u32>,
    cls: HashMap<String, (u8, f64)>,
    kw_ident: std::collections::HashSet<u32>,
    /// SWAPPABLE / OMITTABLE membership, supplied by the emitter.
    swappable: std::collections::HashSet<String>,
    omittable: std::collections::HashSet<String>,
    /// per token OCCURRENCE: 0 plain, 1 SPiece, 2 CapKw, 3 NumTok
    linekind: Vec<u8>,
    /// numeric literal id per occurrence (u32::MAX when not a NumTok)
    linenum: Vec<u32>,
    numval_id: HashMap<String, u32>,
    numval: Vec<String>,
    /// context-key strings: token texts plus "*" and "$"
    ctx_id: HashMap<String, u32>,
    ctx_txt: Vec<String>,
    /// path words / scope words -> the files that own them
    pscope: HashMap<String, std::collections::BTreeSet<u32>>,
    scopef: HashMap<String, std::collections::BTreeSet<u32>>,
    /// declaration name -> the names declared inside it
    contains: HashMap<String, std::collections::BTreeSet<String>>,
    /// identifier piece -> the whole identifiers it appears in
    whole: HashMap<String, std::collections::BTreeSet<String>>,
    /// postings written per token so far, for the cap below
    p_count: Vec<u32>,
    /// THE PYTHON BUILDER CAPS POSTINGS AT 40,000 PER TOKEN -- "a cap, not a
    /// filter", added because a punctuation token on 60,000 lines was memory
    /// the dict could not afford. Storage is no longer the reason to truncate
    /// here, but SILENTLY UNCAPPING CHANGES RANKING: on cc/ it takes `(` from
    /// 40,000 postings to 62,223, and those extra lines then compete. So the
    /// cap is kept, matching Python exactly, and `--cap 0` lifts it for anyone
    /// who wants to measure the difference deliberately.
    cap: u32,
}

impl Build {
    fn new() -> Self {
        Build {
            files: Vec::new(),
            tok_id: HashMap::with_capacity(1 << 16),
            tok_text: Vec::new(),
            l_file: Vec::new(),
            l_no: Vec::new(),
            l_tokoff: vec![0],
            linetok: Vec::new(),
            tf: Vec::new(),
            post_pairs: Vec::new(),
            df: Vec::new(),
            df_last: Vec::new(),
            cls: HashMap::new(),
            kw_ident: std::collections::HashSet::new(),
            swappable: std::collections::HashSet::new(),
            omittable: std::collections::HashSet::new(),
            linekind: Vec::new(),
            linenum: Vec::new(),
            numval_id: HashMap::new(),
            numval: Vec::new(),
            ctx_id: HashMap::new(),
            ctx_txt: Vec::new(),
            pscope: HashMap::new(),
            scopef: HashMap::new(),
            contains: HashMap::new(),
            whole: HashMap::new(),
            p_count: Vec::new(),
            cap: 40_000,
        }
    }

    fn intern(&mut self, t: &str) -> u32 {
        if let Some(&i) = self.tok_id.get(t) {
            return i;
        }
        let i = self.tok_text.len() as u32;
        self.tok_id.insert(t.to_string(), i);
        self.tok_text.push(t.to_string());
        self.tf.push(0);
        self.df.push(0);
        self.df_last.push(u32::MAX);
        self.p_count.push(0);
        i
    }

    fn ctx(&mut self, s: &str) -> u32 {
        if let Some(&i) = self.ctx_id.get(s) {
            return i;
        }
        let i = self.ctx_txt.len() as u32;
        self.ctx_id.insert(s.to_string(), i);
        self.ctx_txt.push(s.to_string());
        i
    }

    fn numv(&mut self, s: &str) -> u32 {
        if let Some(&i) = self.numval_id.get(s) {
            return i;
        }
        let i = self.numval.len() as u32;
        self.numval_id.insert(s.to_string(), i);
        self.numval.push(s.to_string());
        i
    }

    fn line(&mut self, file: u32, no: u32, toks: &str) {
        let line_id = self.l_file.len() as u32;
        self.l_file.push(file);
        self.l_no.push(no);
        //: A LINE'S POSTING IS EMITTED ONCE PER DISTINCT TOKEN, not once per
        //: occurrence. `foo(foo(foo))` must not put the line in `foo`'s
        //: postings three times -- the Python side deduplicated implicitly by
        //: appending the line id once per token position and then relying on
        //: callers; doing it here keeps the postings honest and smaller.
        let mut seen_from = self.linetok.len();
        for raw in toks.split('\u{1}') {
            if raw.is_empty() {
                continue;
            }
            //: "<kind><text>" and, for a NumTok, "\x02<value>" after it.
            let kind = raw.as_bytes()[0] - b'0';
            let body = &raw[1..];
            let (text, val) = match body.find('\u{2}') {
                Some(p) => (&body[..p], &body[p + 1..]),
                None => (body, ""),
            };
            let id = self.intern(text);
            self.tf[id as usize] += 1;
            if self.df_last[id as usize] != file {
                self.df_last[id as usize] = file;
                self.df[id as usize] += 1;
            }
            self.linetok.push(id);
            self.linekind.push(kind);
            let nv = if kind == 3 { self.numv(val) } else { u32::MAX };
            self.linenum.push(nv);
        }
        // distinct tokens of this line -> postings
        let end = self.linetok.len();
        let mut slice: Vec<u32> = self.linetok[seen_from..end].to_vec();
        slice.sort_unstable();
        slice.dedup();
        for id in slice {
            if self.cap != 0 && self.p_count[id as usize] >= self.cap {
                continue;
            }
            self.p_count[id as usize] += 1;
            self.post_pairs.push((id, line_id));
        }
        seen_from = end;
        let _ = seen_from;
        self.l_tokoff.push(end as u32);
    }


    /// The three context tables, built exactly as `Web.build` builds them.
    ///
    /// A NOTE ON THE WILDCARD, which is a real defect faithfully reproduced.
    /// The back-off keys are `(l, "*")` and `("*", r)`, and `"*"` is spelled
    /// as an ordinary string -- so in a corpus containing the multiplication
    /// operator, the key `("+", "*")` means BOTH "after + , anything" and
    /// "after + , then a literal asterisk". Their counts are summed into one
    /// bucket. That is what the Python does, so it is what this does; a
    /// divergence here would show up as an unexplained ranking change rather
    /// than as a fix. `--fix-wildcard` separates them for anyone measuring.
    fn contexts(&mut self, fix_wildcard: bool)
        -> (Ctx, Ctx, Ctx) {
        // (kw_ident is recorded into self.kw_ident for the TOKFLAG section)
        let star = self.ctx(if fix_wildcard { "\u{0}*" } else { "*" });
        let end = self.ctx("$");
        let strv = self.ctx("#str");

        // ---- kw_ident: an OMITTABLE token used where only a name can go ----
        let mut ident_pos: HashMap<u32, u32> = HashMap::new();
        for li in 0..self.l_file.len() {
            let a = self.l_tokoff[li] as usize;
            let b = self.l_tokoff[li + 1] as usize;
            for i in a..b {
                let id = self.linetok[i];
                let k = self.linekind[i];
                if k == 1 || k == 2 {
                    continue;
                }
                if !self.omittable.contains(&self.tok_text[id as usize]) {
                    continue;
                }
                let left_dot = i > a && self.tok_text[self.linetok[i - 1] as usize] == ".";
                let right_sep = i + 1 < b && {
                    let t = &self.tok_text[self.linetok[i + 1] as usize];
                    t == "," || t == ";" || t == "=" || t == ")"
                };
                if left_dot || right_sep {
                    *ident_pos.entry(id).or_insert(0) += 1;
                }
            }
        }
        let kw_ident: std::collections::HashSet<u32> =
            ident_pos.iter().filter(|(_, &n)| n >= 3).map(|(&t, _)| t).collect();
        self.kw_ident = kw_ident.clone();

        let mut swap: Ctx = HashMap::new();
        let mut omit: Ctx = HashMap::new();
        let mut num: Ctx = HashMap::new();

        // ---- main pass ----
        for li in 0..self.l_file.len() {
            let a = self.l_tokoff[li] as usize;
            let b = self.l_tokoff[li + 1] as usize;
            for i in (a + 1)..b {
                let id = self.linetok[i];
                let kind = self.linekind[i];
                if kind == 1 || kind == 2 {
                    continue;              // SPiece / CapKw take no statistics
                }
                let l = self.ctxtok(i - 1, strv);
                let r = if i + 1 < b { self.ctxtok(i + 1, strv) } else { end };
                let txt = &self.tok_text[id as usize];
                if self.swappable.contains(txt) {
                    bump3(&mut swap, l, r, star, id);
                }
                if self.omittable.contains(txt) && !kw_ident.contains(&id) {
                    bump3(&mut omit, l, r, star, id);
                }
                if kind == 3 {
                    bump3(&mut num, l, r, star, self.linenum[i]);
                }
            }
        }
        // A context seen fewer than 8 times is a coincidence, not a habit.
        swap.retain(|_, c| c.values().sum::<u32>() >= 8);

        // ---- second pass: count the GAPS, only for pairs already known ----
        //: Counting "nothing here" for every adjacent pair in the corpus is
        //: millions of rows for no reason.
        let gap = u32::MAX;
        for li in 0..self.l_file.len() {
            let a = self.l_tokoff[li] as usize;
            let b = self.l_tokoff[li + 1] as usize;
            for i in a..b.saturating_sub(1) {
                if self.linekind[i] == 1 || self.linekind[i + 1] == 1 {
                    continue;          // a string's own pieces are not a gap
                }
                let l = self.ctxtok(i, strv);
                let r = self.ctxtok(i + 1, strv);
                for k in [(l, r), (l, star), (star, r)] {
                    if let Some(c) = omit.get_mut(&k) {
                        *c.entry(gap).or_insert(0) += 1;
                    }
                }
            }
        }
        omit.retain(|_, c| c.values().sum::<u32>() >= 12);
        num.retain(|_, c| c.values().sum::<u32>() >= 8);
        (swap, omit, num)
    }

    fn ctxtok(&mut self, i: usize, strv: u32) -> u32 {
        //: A STRING PIECE IS THE STRING IT CAME FROM, not a word in the syntax.
        if self.linekind[i] == 1 {
            return strv;
        }
        let t = self.tok_text[self.linetok[i] as usize].clone();
        self.ctx(&t)
    }

    fn finish(mut self, out: &mut Out, fix_wildcard: bool) {
        //: BUILT BEFORE THE TOKEN IDS ARE RESORTED, because the context
        //: tables key on the pre-sort ids; they are remapped below with
        //: everything else.
        let (swap, omit, num) = self.contexts(fix_wildcard);
        let n_tok = self.tok_text.len();
        let n_lines = self.l_file.len();
        let n_files = self.files.len();

        //: TOKENS ARE STORED SORTED so a reader binary-searches the blob and
        //: needs no hash map of its own -- the difference between a Python
        //: reader that builds a 24k-entry dict on open and one that opens in
        //: microseconds.
        let mut order: Vec<u32> = (0..n_tok as u32).collect();
        order.sort_unstable_by(|&a, &b| self.tok_text[a as usize].cmp(&self.tok_text[b as usize]));
        // old id -> new (sorted) id
        let mut remap = vec![0u32; n_tok];
        for (new, &old) in order.iter().enumerate() {
            remap[old as usize] = new as u32;
        }
        let sorted_text: Vec<String> = order.iter().map(|&o| self.tok_text[o as usize].clone()).collect();
        let sorted_tf: Vec<u32> = order.iter().map(|&o| self.tf[o as usize]).collect();
        let sorted_df: Vec<u32> = order.iter().map(|&o| self.df[o as usize]).collect();
        for v in self.linetok.iter_mut() {
            *v = remap[*v as usize];
        }
        for p in self.post_pairs.iter_mut() {
            p.0 = remap[p.0 as usize];
        }

        // postings: group by token, ascending line id inside each
        self.post_pairs.sort_unstable();
        let mut post_off = vec![0u32; n_tok + 1];
        {
            let mut counts = vec![0u32; n_tok];
            for &(t, _) in &self.post_pairs {
                counts[t as usize] += 1;
            }
            let mut acc = 0u32;
            for i in 0..n_tok {
                post_off[i] = acc;
                acc += counts[i];
            }
            post_off[n_tok] = acc;
        }

        // ---- header ----
        out.bytes(MAGIC);
        let hdr_at = out.buf.len();
        for _ in 0..N_SECTIONS {
            out.u64(0);
        }
        out.u64(n_files as u64);
        out.u64(n_tok as u64);
        out.u64(n_lines as u64);

        let mut secs = [0u64; N_SECTIONS];

        secs[S_FILES] = out.pos();
        write_strings(out, &self.files);

        secs[S_TOKENS] = out.pos();
        write_strings(out, &sorted_text);

        secs[S_LINES] = out.pos();
        out.align8();
        for v in &self.l_file {
            out.u32(*v);
        }
        for v in &self.l_no {
            out.u32(*v);
        }
        for v in &self.l_tokoff {
            out.u32(*v);
        }

        secs[S_LINETOK] = out.pos();
        out.align8();
        out.u32(self.linetok.len() as u32);
        for v in &self.linetok {
            out.u32(*v);
        }

        secs[S_POST] = out.pos();
        out.align8();
        for v in &post_off {
            out.u32(*v);
        }
        for &(_, l) in &self.post_pairs {
            out.u32(l);
        }

        secs[S_TF] = out.pos();
        out.align8();
        for v in &sorted_tf {
            out.u32(*v);
        }

        secs[S_DF] = out.pos();
        out.align8();
        for v in &sorted_df {
            out.u32(*v);
        }

        secs[S_CLASS] = out.pos();
        out.align8();
        for t in &sorted_text {
            out.buf.push(self.cls.get(t).map(|c| c.0).unwrap_or(0));
        }
        out.align8();
        for t in &sorted_text {
            let w: f64 = self.cls.get(t).map(|c| c.1).unwrap_or(0.0);
            out.bytes(&w.to_le_bytes());
        }

        //: SORTED, LIKE THE TOKEN TABLE, because the reader binary-searches
        //: it. Written in insertion order it looked correct -- the right
        //: number of keys, the right entries -- and every lookup returned
        //: nothing, because the search was over unsorted strings.
        let mut c_order: Vec<u32> = (0..self.ctx_txt.len() as u32).collect();
        c_order.sort_unstable_by(|&a, &b| {
            self.ctx_txt[a as usize].cmp(&self.ctx_txt[b as usize])
        });
        let mut c_remap = vec![0u32; self.ctx_txt.len()];
        for (new, &old) in c_order.iter().enumerate() {
            c_remap[old as usize] = new as u32;
        }
        let c_sorted: Vec<String> =
            c_order.iter().map(|&o| self.ctx_txt[o as usize].clone()).collect();

        let mut n_order: Vec<u32> = (0..self.numval.len() as u32).collect();
        n_order.sort_unstable_by(|&a, &b| {
            self.numval[a as usize].cmp(&self.numval[b as usize])
        });
        let mut n_remap = vec![0u32; self.numval.len()];
        for (new, &old) in n_order.iter().enumerate() {
            n_remap[old as usize] = new as u32;
        }
        let n_sorted: Vec<String> =
            n_order.iter().map(|&o| self.numval[o as usize].clone()).collect();

        secs[S_CTXTOK] = out.pos();
        write_strings(out, &c_sorted);

        //: The context tables key on PRE-SORT token ids for their VALUES
        //: (the token being predicted), so remap those; the KEYS are ctx ids
        //: and were never part of the vocabulary.
        //: NOT `mut`. These closures capture nothing they mutate -- they
        //: take the output stream as an argument -- so `mut` claimed a
        //: shared borrow the compiler could see was unnecessary, and two
        //: permanent warnings are two warnings nobody reads when a real
        //: one appears.
        let emit_ctx = |o: &mut Out, m: &Ctx, vals: u8| {
            let mut keys: Vec<(u32, u32)> =
                m.keys().map(|&(l, r)| (c_remap[l as usize], c_remap[r as usize])).collect();
            keys.sort_unstable();
            let back: HashMap<(u32, u32), (u32, u32)> = m
                .keys()
                .map(|&(l, r)| ((c_remap[l as usize], c_remap[r as usize]), (l, r)))
                .collect();
            let mut offs: Vec<u32> = Vec::with_capacity(keys.len() + 1);
            let mut ents: Vec<(u32, u32)> = Vec::new();
            for k in &keys {
                offs.push(ents.len() as u32);
                let mut v: Vec<(u32, u32)> = m[&back[k]]
                    .iter()
                    .map(|(&t, &c)| {
                        let t2 = if t == u32::MAX {
                            t
                        } else if vals == 1 {
                            remap[t as usize]
                        } else if vals == 2 {
                            n_remap[t as usize]
                        } else {
                            t
                        };
                        (t2, c)
                    })
                    .collect();
                v.sort_unstable();
                ents.extend(v);
            }
            offs.push(ents.len() as u32);
            write_ctx(o, &keys, &offs, &ents);
        };
        secs[S_SWAPCTX] = out.pos();
        emit_ctx(out, &swap, 1);
        secs[S_OMITCTX] = out.pos();
        emit_ctx(out, &omit, 1);
        secs[S_NUMCTX] = out.pos();
        emit_ctx(out, &num, 2);
        secs[S_NUMVAL] = out.pos();
        write_strings(out, &n_sorted);

        //: A SCOPE WORD IN MORE THAN A FIFTH OF THE CORPUS OWNS NOTHING.
        //: `scope_files` is "which files does this name own"; a word in 20%+
        //: of files answers "most of them", which is not an answer. Python
        //: prunes these and also removes them from `fscope`; `fscope` is the
        //: inverse of what survives here, so pruning once is enough.
        let n_f = std::cmp::max(1, n_files) as f64;
        //: A WORD PRUNED FROM `scope_files` LEAVES `pscope` TOO. Python pops
        //: it from both -- the pruned word owns most of the corpus, so it
        //: answers "which files does this name own" no better as a path word
        //: than as a scope word. `pscope` then gets the same 20% test applied
        //: to its own counts. Missing the first of those left `export` and
        //: `cc_export` in the Rust index and in no other.
        let pruned: Vec<String> = self
            .scopef
            .iter()
            .filter(|(_, fs)| (fs.len() as f64) / n_f > 0.2)
            .map(|(w, _)| w.clone())
            .collect();
        for w in &pruned {
            self.scopef.remove(w);
            self.pscope.remove(w);
        }
        self.pscope.retain(|_, fs| (fs.len() as f64) / n_f <= 0.2);

        let write_map = |o: &mut Out, m: &HashMap<String, std::collections::BTreeSet<u32>>| {
            let mut keys: Vec<String> = m.keys().cloned().collect();
            keys.sort_unstable();
            let mut offs = Vec::with_capacity(keys.len() + 1);
            let mut vals: Vec<u32> = Vec::new();
            for k in &keys {
                offs.push(vals.len() as u32);
                vals.extend(m[k].iter().copied());
            }
            offs.push(vals.len() as u32);
            write_smap(o, &keys, &offs, &vals);
        };
        secs[S_PSCOPE] = out.pos();
        write_map(out, &self.pscope);
        secs[S_SCOPE] = out.pos();
        write_map(out, &self.scopef);

        //: `contains` and `whole` map a name to OTHER NAMES, so their values
        //: are ids into their own key table (contains) or into the token
        //: table (whole). A name declared inside something but never itself a
        //: container has no key of its own, so `contains` gets its own string
        //: space rather than borrowing the vocabulary.
        let mut decl_names: Vec<String> = self
            .contains
            .iter()
            .flat_map(|(k, v)| std::iter::once(k.clone()).chain(v.iter().cloned()))
            .collect();
        decl_names.sort_unstable();
        decl_names.dedup();
        let decl_id: HashMap<&String, u32> = decl_names
            .iter()
            .enumerate()
            .map(|(i, s)| (s, i as u32))
            .collect();
        {
            let mut keys: Vec<String> = decl_names.clone();
            let mut offs = Vec::with_capacity(keys.len() + 1);
            let mut vals: Vec<u32> = Vec::new();
            for k in &keys {
                offs.push(vals.len() as u32);
                if let Some(v) = self.contains.get(k) {
                    for kid in v {
                        vals.push(decl_id[kid]);
                    }
                }
            }
            offs.push(vals.len() as u32);
            secs[S_CONTAINS] = out.pos();
            write_smap(out, &mut keys, &offs, &vals);
        }
        {
            let mut keys: Vec<String> = self.whole.keys().cloned().collect();
            keys.sort_unstable();
            let mut offs = Vec::with_capacity(keys.len() + 1);
            let mut vals: Vec<u32> = Vec::new();
            let tid: HashMap<&String, u32> = sorted_text
                .iter()
                .enumerate()
                .map(|(i, s)| (s, i as u32))
                .collect();
            for k in &keys {
                offs.push(vals.len() as u32);
                for t in &self.whole[k] {
                    if let Some(&i) = tid.get(t) {
                        vals.push(i);
                    }
                }
            }
            offs.push(vals.len() as u32);
            secs[S_WHOLE] = out.pos();
            write_smap(out, &keys, &offs, &vals);
        }

        secs[S_LINEKIND] = out.pos();
        out.align8();
        for k in &self.linekind {
            out.buf.push(*k);
        }
        secs[S_LINENUM] = out.pos();
        out.align8();
        for v in &self.linenum {
            out.u32(if *v == u32::MAX { u32::MAX } else { n_remap[*v as usize] });
        }
        secs[S_TOKFLAG] = out.pos();
        out.align8();
        for (i, t) in sorted_text.iter().enumerate() {
            let mut b = 0u8;
            if self.swappable.contains(t) { b |= 1; }
            if self.omittable.contains(t) { b |= 2; }
            if self.kw_ident.contains(&order[i]) { b |= 4; }
            out.buf.push(b);
        }
        secs[S_TOK2CTX] = out.pos();
        out.align8();
        for t in &sorted_text {
            out.u32(*self.ctx_id.get(t).map(|i| &c_remap[*i as usize])
                    .unwrap_or(&u32::MAX));
        }

        for (i, s) in secs.iter().enumerate() {
            out.patch_u64(hdr_at + i * 8, *s);
        }
    }
}

fn build(path: &str, cap: u32, fix_wildcard: bool) -> io::Result<()> {
    let mut src = String::new();
    io::stdin().read_to_string(&mut src)?;
    let mut b = Build::new();
    b.cap = cap;
    let mut cur: u32 = u32::MAX;
    for rec in src.split('\n') {
        if rec.is_empty() {
            continue;
        }
        let mut it = rec.splitn(3, '\t');
        match it.next() {
            Some("F") => {
                let p = it.next().unwrap_or("");
                b.files.push(p.to_string());
                cur = (b.files.len() - 1) as u32;
            }
            Some("P") => {
                if cur != u32::MAX {
                    let w = it.next().unwrap_or("");
                    b.pscope.entry(w.to_string()).or_default().insert(cur);
                }
            }
            Some("S") => {
                if cur != u32::MAX {
                    let w = it.next().unwrap_or("");
                    b.scopef.entry(w.to_string()).or_default().insert(cur);
                }
            }
            Some("D") => {
                let c = it.next().unwrap_or("").to_string();
                let kids = it.next().unwrap_or("");
                let e = b.contains.entry(c).or_default();
                for k in kids.split('\u{1}') {
                    if !k.is_empty() {
                        e.insert(k.to_string());
                    }
                }
            }
            Some("H") => {
                let p = it.next().unwrap_or("").to_string();
                let t = it.next().unwrap_or("");
                b.whole.entry(p).or_default().insert(t.to_string());
            }
            Some("W") => {
                //: class + weight for one token, supplied by the emitter.
                let t = it.next().unwrap_or("");
                let rest = it.next().unwrap_or("");
                let mut p = rest.split('\t');
                let c: u8 = p.next().unwrap_or("0").parse().unwrap_or(0);
                let w: f64 = p.next().unwrap_or("0").parse().unwrap_or(0.0);
                let sw = p.next().unwrap_or("0") == "1";
                let om = p.next().unwrap_or("0") == "1";
                b.cls.insert(t.to_string(), (c, w));
                if sw { b.swappable.insert(t.to_string()); }
                if om { b.omittable.insert(t.to_string()); }
            }
            Some("L") => {
                if cur == u32::MAX {
                    continue;
                }
                let no: u32 = it.next().unwrap_or("0").parse().unwrap_or(0);
                let toks = it.next().unwrap_or("");
                b.line(cur, no, toks);
            }
            _ => {}
        }
    }
    let n_files = b.files.len();
    let n_lines = b.l_file.len();
    let n_tok = b.tok_text.len();
    let mut out = Out::new();
    b.finish(&mut out, fix_wildcard);
    let mut w = BufWriter::new(std::fs::File::create(path)?);
    w.write_all(&out.buf)?;
    w.flush()?;
    eprintln!(
        "  {} files | {} tokens | {} lines | {:.2} MB",
        n_files,
        n_tok,
        n_lines,
        out.buf.len() as f64 / 1e6
    );
    Ok(())
}

/// Score a query against a built index.
///
/// Landed tokens arrive on stdin as `token<TAB>closeness`, one per line --
/// `landed[t]` is already closeness (1.0 a word the user said, 0.9 an
/// identifier this repo builds from it, 0.7 through WordNet, 0.055 the
/// keyword floor), so the caller owns expansion and this owns ranking.
/// A file path as written on either side of the boundary.
///
/// The index stores whatever the corpus walk saw -- absolute, and on Windows
/// with backslashes. A caller writing an `--only` list has a repo-relative
/// path with forward slashes. Normalising the separator and matching on a
/// path-boundary suffix lets both spellings name the same file without the
/// caller having to know how the index was built.
fn norm_path(s: &str) -> String {
    s.trim().replace('\\', "/")
}

/// path -> file id, for `--only` and `--prefer`.
///
/// FILES IS IN WALK ORDER, NOT SORTED, so this is a linear build and a map --
/// never a binary search over the section.
fn file_ids(ix: &read::Index) -> (HashMap<String, u32>, Vec<String>) {
    let n = ix.n_files as usize;
    let mut m = HashMap::with_capacity(n);
    let mut all = Vec::with_capacity(n);
    for fi in 0..n as u32 {
        let p = norm_path(ix.file(fi));
        m.insert(p.clone(), fi);
        all.push(p);
    }
    (m, all)
}

fn resolve_file(key: &str, m: &HashMap<String, u32>, all: &[String]) -> Option<u32> {
    let k = norm_path(key);
    if let Some(&fi) = m.get(&k) {
        return Some(fi);
    }
    //: SUFFIX, ON A PATH BOUNDARY. Plain `ends_with` would let `b/x.py` match
    //: `.../ab/x.py`, which is a different file.
    let tail = format!("/{k}");
    let mut hit = None;
    for (i, p) in all.iter().enumerate() {
        if p.ends_with(&tail) {
            if hit.is_some() {
                return None;              // ambiguous: name it more fully
            }
            hit = Some(i as u32);
        }
    }
    hit
}

fn read_lines(path: &str) -> io::Result<Vec<String>> {
    Ok(std::fs::read_to_string(path)?
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty() && !l.starts_with('#'))
        .collect())
}

#[allow(clippy::too_many_arguments)]
fn query(path: &str, p: score::Params, only_path: Option<&str>,
         prefer_path: Option<&str>) -> io::Result<()> {
    use std::io::Read;
    let owned = read::Owned::open(path)?;
    let ix = read::Index::new(owned.bytes());
    let toks = format_tokens(owned.bytes());
    let (fmap, fall) = file_ids(&ix);

    let mut src = String::new();
    io::stdin().read_to_string(&mut src)?;
    let mut landed: HashMap<u32, f64> = HashMap::new();
    let mut unknown = 0usize;
    for line in src.lines() {
        let mut it = line.splitn(2, '\t');
        let t = it.next().unwrap_or("").trim();
        if t.is_empty() {
            continue;
        }
        let w: f64 = it.next().unwrap_or("1").trim().parse().unwrap_or(1.0);
        match toks.get(t) {
            Some(id) => { landed.insert(*id, w); }
            //: A QUERY TOKEN THE CORPUS DOES NOT CONTAIN IS NOT AN ERROR --
            //: expansion produces plenty -- but silence about how many landed
            //: is how a query that matched almost nothing looks like a query
            //: that found nothing.
            None => unknown += 1,
        }
    }

    //: `only=` -- a gate. Unresolvable entries are reported, never dropped
    //: quietly: an `--only` list that resolved to nothing would otherwise
    //: scan the whole corpus and look like it worked.
    let mut only: Option<std::collections::HashSet<u32>> = None;
    if let Some(op) = only_path {
        let mut keep = std::collections::HashSet::new();
        let (mut miss, mut amb) = (0usize, Vec::new());
        for k in read_lines(op)? {
            match resolve_file(&k, &fmap, &fall) {
                Some(fi) => { keep.insert(fi); }
                None => { miss += 1; if amb.len() < 5 { amb.push(k); } }
            }
        }
        if keep.is_empty() {
            eprintln!("error: --only matched no file in this index \
                       ({miss} unresolved, e.g. {amb:?})");
            std::process::exit(3);
        }
        if miss > 0 {
            eprintln!("  --only: {miss} of {} entries unresolved, e.g. {amb:?}",
                      keep.len() + miss);
        }
        only = Some(keep);
    }

    //: `prefer=` -- a multiplier. `path<TAB>mult`; a file not listed keeps 1.0,
    //: exactly as `prefer.get(fi, 1.0)` does.
    let mut fmul: HashMap<u32, f64> = HashMap::new();
    if let Some(pp) = prefer_path {
        for l in read_lines(pp)? {
            let mut it = l.splitn(2, '\t');
            let k = it.next().unwrap_or("");
            let m: f64 = it.next().unwrap_or("1").trim().parse().unwrap_or(1.0);
            if let Some(fi) = resolve_file(k, &fmap, &fall) {
                fmul.insert(fi, m);
            }
        }
        if fmul.is_empty() {
            eprintln!("  --prefer: no entry resolved to a file in this index");
        }
    }

    let t0 = std::time::Instant::now();
    let nt = score::threads_for(ix.n_lines as usize, p.threads);
    let mut sc = score::Scorer::new(&ix, landed, p, fmul);
    sc.only = only;
    let hits = sc.run();
    eprintln!("  {} landed ({unknown} not in corpus) | {} lines | {} scanned \
               | {} threads | {:.3}s",
              sc.landed.len(), ix.n_lines,
              sc.only.as_ref().map(|s| format!("{} files", s.len()))
                .unwrap_or_else(|| "all files".into()),
              nt, t0.elapsed().as_secs_f64());
    //: THE ROW `web_locator` UNPACKS IS `(sc, w, odd, why, fi, li, nh)`. Emit
    //: `fi` and `li` here rather than making every caller map `lid` back
    //: through the LINES section itself -- the index already knows, and a
    //: mapping done once in the wrong place is a class of bug this file has
    //: already paid for. `why` is unused downstream, so it is not emitted.
    println!("#lid\tfi\tli\tscore\tw\todd\tn_hit\tpath");
    for h in &hits {
        let fi = ix.line_file(h.lid);
        //: FULL PRECISION. At `{:.6}` the printed value differs from the
        //: computed one by up to 5e-7, which is indistinguishable from a
        //: porting error when you are trying to prove there isn't one.
        println!("{}\t{}\t{}\t{:.17e}\t{:.17e}\t{:.17e}\t{}\t{}",
                 h.lid, fi, ix.line_no(h.lid), h.score, h.w, h.odd, h.n_hit,
                 ix.file(fi));
    }
    Ok(())
}

/// token text -> id, for turning a query into ids once.
fn format_tokens(b: &[u8]) -> HashMap<String, u32> {
    let sec = |i: usize| -> usize {
        let mut a = [0u8; 8];
        a.copy_from_slice(&b[8 + i * 8..16 + i * 8]);
        u64::from_le_bytes(a) as usize
    };
    let mut at = sec(S_TOKENS);
    at += (8 - at % 8) % 8;
    let n = u32::from_le_bytes([b[at], b[at+1], b[at+2], b[at+3]]) as usize;
    let off = at + 4;
    let base = off + 4 * (n + 1);
    let g = |i: usize| -> usize {
        let p = off + 4 * i;
        u32::from_le_bytes([b[p], b[p+1], b[p+2], b[p+3]]) as usize
    };
    let mut m = HashMap::with_capacity(n);
    for i in 0..n {
        let s = String::from_utf8_lossy(&b[base + g(i)..base + g(i + 1)]).into_owned();
        m.insert(s, i as u32);
    }
    m
}

fn stat(path: &str) -> io::Result<()> {
    let buf = std::fs::read(path)?;
    if &buf[..8] != MAGIC {
        eprintln!("not an AEVEIDX1 file");
        std::process::exit(2);
    }
    let g = |i: usize| -> u64 {
        u64::from_le_bytes(buf[8 + i * 8..16 + i * 8].try_into().unwrap())
    };
    let n_files = g(N_SECTIONS);
    let n_tok = g(N_SECTIONS + 1);
    let n_lines = g(N_SECTIONS + 2);
    println!("files   {}", n_files);
    println!("tokens  {}", n_tok);
    println!("lines   {}", n_lines);
    println!("bytes   {}", buf.len());
    for (i, name) in ["FILES", "TOKENS", "LINES", "LINETOK", "POST", "TF", "DF",
                      "CLASS", "CTXTOK", "SWAPCTX", "OMITCTX", "NUMCTX", "NUMVAL",
                      "PSCOPE", "SCOPE", "CONTAINS", "WHOLE",
                      "LINEKIND", "LINENUM", "TOKFLAG", "TOK2CTX"]
        .iter()
        .enumerate()
    {
        let a = g(i);
        let b = if i + 1 < N_SECTIONS { g(i + 1) } else { buf.len() as u64 };
        println!("  {:8} {:>12} bytes", name, b - a);
    }
    Ok(())
}

//: `scope_idents`, WHICH WAS A FULL PASS OVER EVERY LINE IN PYTHON.
//:
//: "Which identifiers actually occur inside these files" is asked three or
//: four times per query -- `land_english` computes it, `hop_contains`
//: computes it again from inside `land_english`, and `rig`'s wrapper computes
//: it a third time. Memoising killed the repeats; the FIRST one is still a
//: walk of all 125,719 lines, decoding each into Python objects only to throw
//: them away, and it was 53% of the remaining Python in a warm case.
//:
//: Here it is a scan of LINETOK with two flat bit vectors and no allocation
//: per line. The output is the token TEXT, one per line, because the caller
//: wants a set of strings and the ids mean nothing outside this file.
//:
//:     c2e_index scope <index.bin>                 every file
//:     c2e_index scope <index.bin> --files 0,3,7   those file indexes
//:
//: `--files -` reads the list from stdin instead, one index per line, because
//: a scope can name thousands of files and Windows caps a command line at
//: 32,768 characters.
fn scope(path: &str, files: Option<&str>) -> std::io::Result<()> {
    use std::io::{BufWriter, Read, Write};
    let owned = read::Owned::open(path)?;
    let ix = read::Index::new(owned.bytes());

    let mut want = vec![false; ix.n_files as usize];
    match files {
        None => want.iter_mut().for_each(|w| *w = true),
        Some(spec) => {
            let mut text = String::new();
            let body: &str = if spec == "-" {
                std::io::stdin().read_to_string(&mut text)?;
                &text
            } else {
                spec
            };
            for p in body.split(|c: char| c == ',' || c.is_whitespace()) {
                let p = p.trim();
                if p.is_empty() {
                    continue;
                }
                match p.parse::<usize>() {
                    //: OUT OF RANGE IS A CALLER BUG, NOT A NO-OP. A file index
                    //: this index has never heard of means the caller walked a
                    //: different corpus than it is querying, and silently
                    //: returning a smaller scope would read downstream as "the
                    //: component is small" rather than "you asked wrong".
                    Ok(i) if i < want.len() => want[i] = true,
                    Ok(i) => {
                        eprintln!("error: file index {i} is not in this index \
                                   ({} files)", ix.n_files);
                        std::process::exit(2);
                    }
                    Err(_) => {
                        eprintln!("error: --files takes integers, got {p:?}");
                        std::process::exit(2);
                    }
                }
            }
        }
    }

    let mut seen = vec![false; ix.n_tokens as usize];
    for lid in 0..ix.n_lines as u32 {
        if !want[ix.line_file(lid) as usize] {
            continue;
        }
        let (a, b) = ix.line_span(lid);
        for &t in ix.linetok(a, b) {
            seen[t as usize] = true;
        }
    }

    let out = std::io::stdout();
    let mut w = BufWriter::new(out.lock());
    for t in 0..ix.n_tokens as u32 {
        if seen[t as usize] {
            w.write_all(ix.tok(t).as_bytes())?;
            w.write_all(b"\n")?;
        }
    }
    w.flush()
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let r = match (a.get(1).map(|s| s.as_str()), a.get(2)) {
        (Some("build"), Some(p)) => {
            let cap = a.iter().position(|x| x == "--cap")
                .and_then(|i| a.get(i + 1))
                .and_then(|v| v.parse::<u32>().ok())
                .unwrap_or(40_000);
            let fw = a.iter().any(|x| x == "--fix-wildcard");
            build(p, cap, fw)
        }
        (Some("stat"), Some(p)) => stat(p),
        (Some("scope"), Some(p)) => {
            let f = a.iter().position(|x| x == "--files")
                .and_then(|i| a.get(i + 1)).map(|s| s.as_str());
            scope(p, f)
        }
        (Some("query"), Some(p)) => {
            let val = |flag: &str| -> Option<&String> {
                a.iter().position(|x| x == flag).and_then(|i| a.get(i + 1))
            };
            let num = |flag: &str, d: usize| -> usize {
                val(flag).and_then(|v| v.parse().ok()).unwrap_or(d)
            };
            let flt = |flag: &str, d: f64| -> f64 {
                val(flag).and_then(|v| v.parse().ok()).unwrap_or(d)
            };
            let dflt = score::Params::default();
            //: EVERY KNOB THE SCORER ALREADY HAS. `min_hit`, `frac_w`,
            //: `close`, `max_p`, `min_seen` and `odd_w` were implemented and
            //: tested in `score.rs` and simply unreachable: `query` built
            //: `Params { keep, threads, ..Default::default() }`, so a caller
            //: could not ask for the behaviour the code already had.
            let pr = score::Params {
                min_hit:  num("--min-hit", dflt.min_hit),
                max_p:    flt("--max-p", dflt.max_p),
                min_seen: num("--min-seen", dflt.min_seen as usize) as u32,
                frac_w:   flt("--frac-w", dflt.frac_w),
                close:    flt("--close", dflt.close),
                odd_w:    flt("--odd-w", dflt.odd_w),
                keep:     num("--keep", dflt.keep),
                threads:  num("--threads", dflt.threads),
                reduce:   match val("--odd-reduce") {
                    None => dflt.reduce,
                    Some(v) => match score::Reduce::parse(v) {
                        Some(r) => r,
                        None => {
                            eprintln!("error: --odd-reduce must be one of \
                                       sum|max|mean|rate (got {v:?})");
                            std::process::exit(2);
                        }
                    },
                },
                odd_k:    flt("--odd-k", dflt.odd_k),
                odd_nums: num("--odd-nums", 1) != 0,
            };
            //: `--run` EXISTS IN `compose`'S SIGNATURE AND IS NEVER READ IN
            //: ITS BODY -- the call site's `run=8` has no effect in Python
            //: either. Accepted so a caller can pass its arguments through
            //: unchanged, and it says so rather than implying it did
            //: something.
            if val("--run").is_some() {
                eprintln!("  note: --run is accepted and ignored; `compose` \
                           never reads it either (c2e_web.py, signature only)");
            }
            //: `--pool` IS NOT IMPLEMENTED, AND SAYS SO. `func_p` groups lines
            //: by their enclosing def via `Web.func_of`, which reads the
            //: source at query time and is NOT a section of this index. It
            //: cannot be faked from what is stored, and a flag that silently
            //: does nothing is worse than one that is missing.
            if val("--pool").is_some() {
                eprintln!("error: --pool needs a line -> enclosing-function \
                           map, which this index does not store. Rank in \
                           Python, or add the section first.");
                std::process::exit(4);
            }
            query(p, pr, val("--only").map(|s| s.as_str()),
                  val("--prefer").map(|s| s.as_str()))
        }
        _ => {
            eprintln!("usage: c2e_index build <out.bin> [--cap N]  (records on stdin)");
            eprintln!("       --cap 40000 (default, matches the Python builder); 0 = no cap");
            eprintln!("       c2e_index stat  <out.bin>");
            eprintln!("       c2e_index scope <out.bin> [--files 0,3,7|-]");
            eprintln!("            the identifiers occurring in those files,");
            eprintln!("            one per line; no --files means every file,");
            eprintln!("            and `-` reads the indexes from stdin");
            eprintln!("       c2e_index query <out.bin> [flags]");
            eprintln!("            landed tokens on stdin: token<TAB>closeness");
            eprintln!("            --keep N      how many hits to return (compose n)");
            eprintln!("            --min-hit N   landed tokens a line must carry");
            eprintln!("            --only FILE   one path per line; restrict the scan");
            eprintln!("            --prefer FILE path<TAB>multiplier per line");
            eprintln!("            --frac-w F --close F --max-p F --min-seen N --odd-w F");
            eprintln!("            --odd-reduce sum|max|mean|rate   (rig's odd_reduce)");
            eprintln!("            --odd-k F --odd-nums 0|1         (rig's odd_k/odd_nums)");
            eprintln!("            --threads N   0 = derive from corpus size");
            eprintln!("            --run N       accepted, ignored (so is compose's)");
            std::process::exit(2);
        }
    };
    if let Err(e) = r {
        eprintln!("error: {}", e);
        std::process::exit(1);
    }
}
