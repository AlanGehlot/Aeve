//! The index. Flat arrays and interned u32 ids, not dicts of strings.
//!
//! This is the representation lesson from the code index, applied here before
//! it is needed rather than after: the Python `Web` holds every token as a
//! separate `str` object inside per-line lists, and that, not the language,
//! is what made the code side cost 2.6 GB where the same data pickles to 25.

use std::collections::HashMap;

pub struct Index {
    /// interned token text, id == position
    pub tokens: Vec<String>,
    pub tok_id: HashMap<String, u32>,
    /// doc_id text per record
    pub docs: Vec<String>,
    /// tags text per record, parallel to `docs`
    pub tags: Vec<String>,
    /// links, record -> records
    pub links: Vec<Vec<u32>>,
    /// one entry per LINE: which record it belongs to
    pub line_doc: Vec<u32>,
    /// token ids of every line, flattened, with `line_at[i]..line_at[i+1]`
    pub line_tok: Vec<u32>,
    pub line_at: Vec<u32>,
    /// document frequency and line frequency per token
    pub df: Vec<u32>,
    pub ldf: Vec<u32>,
    pub n_docs: u32,
    /// tokens in more than 35% of records -- the corpus's own stop set
    pub top: Vec<bool>,
    /// `Links:` names are resolved after every record is known, because a
    /// record routinely names one written later.
    pending_links: Vec<(u32, Vec<String>)>,
}

impl Index {
    pub fn new() -> Self {
        Index {
            tokens: Vec::new(), tok_id: HashMap::new(),
            docs: Vec::new(), tags: Vec::new(), links: Vec::new(),
            line_doc: Vec::new(), line_tok: Vec::new(), line_at: vec![0],
            df: Vec::new(), ldf: Vec::new(), n_docs: 0, top: Vec::new(),
            pending_links: Vec::new(),
        }
    }

    fn intern(&mut self, t: &str) -> u32 {
        if let Some(&id) = self.tok_id.get(t) {
            return id;
        }
        let id = self.tokens.len() as u32;
        self.tokens.push(t.to_string());
        self.tok_id.insert(t.to_string(), id);
        self.df.push(0);
        self.ldf.push(0);
        id
    }

    pub fn add(&mut self, doc_id: &str, text: &str) {
        let di = self.docs.len() as u32;
        self.docs.push(doc_id.to_string());
        self.tags.push(String::new());
        self.links.push(Vec::new());

        let mut seen_doc: Vec<u32> = Vec::new();
        let mut buf = Vec::new();
        for line in text.lines() {
            // `Tags:` / `Links:` with or without markdown decoration, first
            // match per record wins -- same rule as the Python parser.
            if let Some((k, v)) = line.split_once(':') {
                let key = k.trim().trim_matches(|c| c == '*' || c == '#').to_ascii_lowercase();
                if key == "tags" && self.tags[di as usize].is_empty() {
                    self.tags[di as usize] =
                        v.trim().trim_matches('*').trim().to_string();
                } else if key == "links" && self.links[di as usize].is_empty() {
                    let names: Vec<String> = v.replace(',', " ")
                        .split_whitespace().map(|s| s.to_string()).collect();
                    // resolved after every record is known
                    self.pending_links.push((di, names));
                }
            }
            buf.clear();
            crate::tok::tokenize(line, &mut buf);
            if buf.is_empty() {
                continue;
            }
            let mut ids: Vec<u32> = Vec::with_capacity(buf.len());
            for t in &buf {
                let id = self.intern(t);
                ids.push(id);
            }
            self.line_doc.push(di);
            let mut uniq = ids.clone();
            uniq.sort_unstable();
            uniq.dedup();
            for &t in &uniq {
                self.ldf[t as usize] += 1;
            }
            seen_doc.extend_from_slice(&uniq);
            self.line_tok.extend_from_slice(&ids);
            self.line_at.push(self.line_tok.len() as u32);
        }
        seen_doc.sort_unstable();
        seen_doc.dedup();
        for t in seen_doc {
            self.df[t as usize] += 1;
        }
        self.n_docs += 1;
    }

    pub fn finish(&mut self) {
        let cut = 0.35 * self.n_docs as f64;
        self.top = self.df.iter().map(|&d| (d as f64) > cut).collect();
        let by_id: HashMap<&str, u32> =
            self.docs.iter().enumerate().map(|(i, d)| (d.as_str(), i as u32)).collect();
        let pending = std::mem::take(&mut self.pending_links);
        for (di, names) in pending {
            for n in names {
                if let Some(&o) = by_id.get(n.as_str()) {
                    if !self.links[di as usize].contains(&o) {
                        self.links[di as usize].push(o);
                    }
                }
            }
        }
    }

    pub fn n_lines(&self) -> usize { self.line_doc.len() }
    pub fn line(&self, i: usize) -> &[u32] {
        &self.line_tok[self.line_at[i] as usize..self.line_at[i + 1] as usize]
    }
    pub fn idf(&self, t: u32) -> f64 {
        let d = self.df[t as usize];
        if d == 0 { return 0.0; }
        ((self.n_docs as f64 + 1.0) / (d as f64 + 0.5)).ln()
    }
    /// Shape, not syntax: prose has no classes, so the only thing left to
    /// weigh is whether a word was chosen. Bounded so it reorders, never
    /// dominates idf.
    pub fn weight(&self, t: u32) -> f64 {
        let s = &self.tokens[t as usize];
        1.0 + 0.25 * ((s.len() >= 8) as i32 as f64) + 0.25 * (s.contains('_') as i32 as f64)
    }
}

impl Index {
    pub fn get(&self, t: &str) -> Option<u32> { self.tok_id.get(t).copied() }
}
