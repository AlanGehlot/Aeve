//! The tokeniser. Must agree with `memweb.py` CHARACTER FOR CHARACTER, because
//! a corpus indexed by one and queried by the other is not the same corpus and
//! nothing in the numbers would say so.
//!
//! Python: `[A-Za-z_][A-Za-z0-9_]*|\d+`, then each word yields itself lowered
//! plus its pieces (split on `_`, then camel runs), and pieces are appended
//! only when they differ from the whole.

pub fn is_word_start(c: u8) -> bool {
    c.is_ascii_alphabetic() || c == b'_'
}
pub fn is_word(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

/// `pool_p` -> [pool, p]. `AeveWeb` -> [aeve, web]. A word with no seam
/// yields itself once, so callers need no special case.
pub fn pieces(word: &str, out: &mut Vec<String>) {
    for part in word.split('_') {
        if part.is_empty() {
            continue;
        }
        let b = part.as_bytes();
        let mut i = 0usize;
        while i < b.len() {
            let start = i;
            if b[i].is_ascii_uppercase() {
                // `[A-Z]+(?![a-z])` -- a run of capitals, giving back the last
                // one when a lowercase follows (HTTPServer -> http, server).
                let mut j = i + 1;
                while j < b.len() && b[j].is_ascii_uppercase() {
                    j += 1;
                }
                if j - i > 1 && j < b.len() && b[j].is_ascii_lowercase() {
                    j -= 1;
                }
                if j - i == 1 {
                    // `[A-Z][a-z0-9]*`
                    while j < b.len() && (b[j].is_ascii_lowercase() || b[j].is_ascii_digit()) {
                        j += 1;
                    }
                }
                i = j;
            } else {
                let mut j = i;
                while j < b.len() && (b[j].is_ascii_lowercase() || b[j].is_ascii_digit()) {
                    j += 1;
                }
                if j == i {
                    i += 1;
                    continue;
                }
                i = j;
            }
            out.push(part[start..i].to_ascii_lowercase());
        }
    }
    if out.is_empty() {
        out.push(word.to_ascii_lowercase());
    }
}

/// Tokens of one line: the whole word AND its pieces, both.
pub fn tokenize(text: &str, out: &mut Vec<String>) {
    let b = text.as_bytes();
    let mut i = 0usize;
    while i < b.len() {
        if is_word_start(b[i]) {
            let s = i;
            while i < b.len() && is_word(b[i]) {
                i += 1;
            }
            emit(&text[s..i], out);
        } else if b[i].is_ascii_digit() {
            let s = i;
            while i < b.len() && b[i].is_ascii_digit() {
                i += 1;
            }
            emit(&text[s..i], out);
        } else {
            i += 1;
        }
    }
}

fn emit(w: &str, out: &mut Vec<String>) {
    let lw = w.to_ascii_lowercase();
    out.push(lw.clone());
    let mut ps = Vec::new();
    pieces(w, &mut ps);
    if ps.len() > 1 || ps[0] != lw {
        out.extend(ps);
    }
}
