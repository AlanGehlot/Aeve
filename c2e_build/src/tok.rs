//! tok.rs -- `_strip` and `line_tokens`, ported byte-for-byte from c2e_web.py.
//!
//! THIS FILE IS ONLY WORTH ANYTHING IF IT MATCHES EXACTLY.
//!
//! Every table downstream -- vocab, df, lindex, post, swapctx, whole -- is
//! keyed on these tokens. A tokeniser that is 99.9% the same produces a corpus
//! that is subtly not the one the query side was measured against, and the
//! failure would show up as a few cases quietly dropping out of 20/20 with no
//! error anywhere. So `--selftest` diffs this against the Python on every file
//! of a real corpus, and the port is not finished until that is zero.
//!
//! Two details that are easy to get wrong and were:
//!
//! * `_strip` MUST NOT MOVE A LINE. A docstring is replaced by exactly as many
//!   newlines as it contained, because every stored candidate is (file, line)
//!   and a shifted line number points at unrelated source.
//! * The `num` branch consumes a numeric literal WHOLE, separators, exponent,
//!   hex and all. The Python used to stop at the first `_`, and the `name`
//!   branch then matched the remainder -- `1.000_00716e-05` became the fake
//!   identifier `_00716e`. Those sorted rarest-first and led the shortlists.

/// `_NOISE` from c2e_web, SET BY THE CALLER, not written here.
///
/// It was a literal array in this file, which made it a SECOND definition of
/// something Python already defines -- and two definitions of the same set is
/// how they drift. Nothing here is corpus-specific (no identifier from any
/// repo appears in this crate), but a duplicated constant is still a
/// maintenance trap: change `_NOISE` in c2e_web and this silently disagrees.
/// It now arrives in cfg.json with `keyword`, `swappable` and `omittable`,
/// which already come from Python's `.scm` loader for exactly this reason.
pub static NOISE: std::sync::OnceLock<std::collections::HashSet<String>> =
    std::sync::OnceLock::new();

pub fn set_noise(v: std::collections::HashSet<String>) {
    let _ = NOISE.set(v);
}

pub fn is_noise_pub(s: &str) -> bool {
    is_noise(s)
}

fn is_noise(s: &str) -> bool {
    NOISE.get().map(|n| n.contains(s)).unwrap_or(false)
}

/// Remove comments and docstrings, preserving every newline.
pub fn strip(src: &str) -> String {
    let b = src.as_bytes();
    let n = b.len();
    let mut out = String::with_capacity(n);
    let mut i = 0usize;
    while i < n {
        // Jump to the next interesting position rather than walking every
        // byte: at 18,468 files the character-by-character version was a third
        // of the build on its own.
        let mut j = i;
        let mut hit: Option<(usize, u8, bool)> = None; // (pos, quote, triple)
        while j < n {
            let c = b[j];
            if c == b'#' {
                hit = Some((j, b'#', false));
                break;
            }
            if c == b'"' || c == b'\'' {
                let triple = j + 2 < n && b[j + 1] == c && b[j + 2] == c;
                hit = Some((j, c, triple));
                break;
            }
            j += 1;
        }
        let (pos, quote, triple) = match hit {
            None => {
                out.push_str(&src[i..]);
                break;
            }
            Some(h) => h,
        };
        out.push_str(&src[i..pos]);
        i = pos;
        if quote == b'#' {
            i = match src[i..].find('\n') {
                Some(k) => i + k,
                None => n,
            };
        } else if triple {
            let pat = &src[i..i + 3];
            let end = match src[i + 3..].find(pat) {
                Some(k) => i + 3 + k + 3,
                None => n,
            };
            for _ in 0..src[i..end].matches('\n').count() {
                out.push('\n');
            }
            i = end;
        } else {
            // THE SAME BYTE-VS-CHARACTER TRAP, ONE LEVEL DOWN.
            //
            // Python's `j += 2 if src[j] == "\\"` skips an escape and the
            // character after it, and Python indexes by CHARACTER. Here `j` is
            // a BYTE index, so "\\" followed by a multi-byte character -- a
            // literal like "\\u00e9é" or "\\ˢ" -- put `j` inside that
            // character and `&src[i..j]` panicked. The op branch above had the
            // identical bug and was found first only because it is hit more
            // often; this one was waiting for a corpus with an escape before a
            // non-ASCII character.
            let mut j = i + 1;
            while j < n && b[j] != quote && b[j] != b'\n' {
                if b[j] == b'\\' {
                    j += 1;
                    // skip ONE WHOLE character, however many bytes it is
                    if j < n {
                        j += 1;
                        while j < n && (b[j] & 0xC0) == 0x80 {
                            j += 1;
                        }
                    }
                } else {
                    j += 1;
                }
            }
            let mut j = (j + 1).min(n);
            // The closing quote is ASCII, so `j` is normally a boundary
            // already; an unterminated literal at EOF is the exception.
            while j < n && !src.is_char_boundary(j) {
                j += 1;
            }
            out.push_str(&src[i..j]);
            i = j;
        }
    }
    out
}

#[inline]
fn ident_start(c: u8) -> bool {
    c.is_ascii_alphabetic() || c == b'_'
}
#[inline]
fn ident_cont(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

/// `_STRKEY`: ^[A-Za-z_][A-Za-z0-9_.\-]{1,40}$
fn strkey(s: &str) -> bool {
    let b = s.as_bytes();
    if b.len() < 2 || b.len() > 41 {
        return false;
    }
    if !ident_start(b[0]) {
        return false;
    }
    b[1..]
        .iter()
        .all(|&c| c.is_ascii_alphanumeric() || c == b'_' || c == b'.' || c == b'-')
}

/// The operator alternatives of `_TOK`, longest first so `**=` beats `**`.
const OPS: [&str; 25] = [
    "**=", "//=", ">>=", "<<=", "**", "//", "<<", ">>", "<=", ">=", "==", "!=",
    "+=", "-=", "*=", "/=", "->", ":=", "-", "+", "*", "/", "%", "<", ">",
];
const OPS1: [u8; 9] = [b'=', b'!', b'&', b'|', b'^', b'~', b'-', b'+', b'*'];
const PUNCT: [u8; 10] = [b'(', b')', b'[', b']', b'{', b'}', b':', b',', b'.', b'\0'];

/// One line of source -> the token sequence, exactly as `line_tokens` yields it.
pub fn line_tokens(text: &str, out: &mut Vec<String>) {
    let b = text.as_bytes();
    let n = b.len();
    let mut i = 0usize;
    while i < n {
        let c = b[i];
        // ---- name ----------------------------------------------------------
        if ident_start(c) {
            let s = i;
            i += 1;
            while i < n && ident_cont(b[i]) {
                i += 1;
            }
            let low = text[s..i].to_ascii_lowercase();
            if !is_noise(&low) {
                out.push(low);
            }
            continue;
        }
        // ---- num -----------------------------------------------------------
        // WHOLE literal: 0x1f_ab, 1_000_000, 1.000_007e-05, 12j. Stopping at
        // the first `_` is what leaked `_00716e` into the vocabulary.
        if c.is_ascii_digit() {
            let s = i;
            if c == b'0' && i + 1 < n && matches!(b[i + 1], b'x' | b'X' | b'o' | b'O' | b'b' | b'B')
            {
                i += 2;
                while i < n && (b[i].is_ascii_hexdigit() || b[i] == b'_') {
                    i += 1;
                }
            } else {
                while i < n && (b[i].is_ascii_digit() || b[i] == b'_') {
                    i += 1;
                }
                if i < n && b[i] == b'.' {
                    i += 1;
                    while i < n && (b[i].is_ascii_digit() || b[i] == b'_') {
                        i += 1;
                    }
                }
                if i < n && (b[i] == b'e' || b[i] == b'E') {
                    let save = i;
                    let mut k = i + 1;
                    if k < n && (b[k] == b'+' || b[k] == b'-') {
                        k += 1;
                    }
                    if k < n && b[k].is_ascii_digit() {
                        k += 1;
                        while k < n && (b[k].is_ascii_digit() || b[k] == b'_') {
                            k += 1;
                        }
                        i = k;
                    } else {
                        i = save;
                    }
                }
                if i < n && (b[i] == b'j' || b[i] == b'J') {
                    i += 1;
                }
            }
            let _ = s;
            out.push("#num".to_string());
            continue;
        }
        // ---- str -----------------------------------------------------------
        if c == b'"' || c == b'\'' {
            let mut j = i + 1;
            while j < n && b[j] != c && b[j] != b'\n' {
                j += 1;
            }
            if j >= n || b[j] != c {
                i += 1; // unterminated: the regex would not match; skip the quote
                continue;
            }
            let inner = &text[i + 1..j];
            i = j + 1;
            out.push("#str".to_string());
            if strkey(inner) {
                for pc in inner
                    .to_ascii_lowercase()
                    .replace('.', " ")
                    .replace('-', " ")
                    .split_whitespace()
                {
                    if pc.len() > 2 && !is_noise(pc) {
                        out.push(pc.to_string());
                    }
                }
            }
            continue;
        }
        // ---- op ------------------------------------------------------------
        // COMPARED AS BYTES, NOT AS A STRING SLICE.
        //
        // `text[i..].starts_with(op)` panics the moment `i` lands inside a
        // multi-byte character -- "start byte index 40 is not a char boundary;
        // it is inside 'ת'" -- because this walks `b` by BYTE while slicing
        // `text` as a str. Real corpora contain Hebrew, Chinese and emoji in
        // string literals and comments, so this is not an edge case: it killed
        // the build on ha_core at file ~18,000. Operators are pure ASCII, so
        // comparing the raw bytes is both correct and cheaper.
        let mut matched = false;
        for op in OPS.iter() {
            let ob = op.as_bytes();
            if i + ob.len() <= n && &b[i..i + ob.len()] == ob {
                out.push((*op).to_string());
                i += ob.len();
                matched = true;
                break;
            }
        }
        if matched {
            continue;
        }
        if OPS1.contains(&c) {
            out.push((c as char).to_string());
            i += 1;
            continue;
        }
        // ---- punct ---------------------------------------------------------
        if PUNCT.contains(&c) && c != b'\0' {
            out.push((c as char).to_string());
            i += 1;
            continue;
        }
        // Anything else -- whitespace, or a non-ASCII character -- is not a
        // token. Skip the WHOLE character: advancing one byte would leave `i`
        // inside a multi-byte sequence, which is what the op branch above then
        // panicked on. Python's `_TOK` has no alternative that matches these,
        // so skipping matches its behaviour exactly.
        i += 1;
        while i < n && (b[i] & 0xC0) == 0x80 {
            i += 1; // UTF-8 continuation byte
        }
    }
}
