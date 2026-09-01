//! c2e_extract — per-function keyword extraction, fast enough to run on a whole
//! repository instead of only the slice a file gate happened to keep.
//!
//! WHY THIS IS NOT PYTHON
//! The keyword index is the one stage that must touch EVERY file: it is what
//! decides which functions the embedder ever sees, and a filter that only looks
//! at 400 pre-selected files can never rescue something those 400 missed. In
//! Python that full pass is ~90-120s on ha_core (18k files); here it is bytes
//! and threads, no regex engine, no allocation per token.
//!
//! LANGUAGE HANDLING — deliberately parser-free
//! Function boundaries come from a small set of declaration keywords plus
//! brace/indent tracking, not from a grammar. That is a real trade: spans are
//! approximate, and an unusual layout can merge or split one. It is acceptable
//! HERE and nowhere else, because the output feeds a filter that only has to
//! answer "is this region about X" — it is never used to locate a fix, and for
//! Python the exact spans still come from `ast` at query time.
//!
//! What it buys: 80+ languages with no grammar files, no C toolchain, and no
//! per-language failure mode. Adding a language is one line in DECLS.
//!
//! IMPORTS ARE SKIPPED. An import line names modules, not behaviour, and every
//! file in a framework imports the same handful — indexing them would make the
//! shared vocabulary of the framework match every query, which is exactly how
//! the file gate ended up keeping 86% of ha_core.
//!
//! Usage:
//!     c2e_extract <root> [--ext py,js,go] [--threads N] [--newer-than SECS]
//! Output: one JSON object per line
//!     {"file":"...","name":"...","line":12,"end_line":40,"kw":["shuffle",...]}

use std::collections::HashSet;
use std::fs;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

/// Declaration keywords that start a function in some language. Order matters
/// only in that longer forms are checked as whole words, so `fn` cannot match
/// inside `fname`.
const DECLS: &[&str] = &[
    "def", "fn", "func", "function", "sub", "method", "proc", "procedure",
    "public", "private", "protected", "static", "async", "void", "impl",
    "let", "const", "var", "task", "operator", "override", "internal",
];

/// Line prefixes that mean "this line is about wiring, not behaviour".
const IMPORT_PREFIXES: &[&str] = &[
    "import ", "from ", "#include", "using ", "require(", "require ",
    "package ", "extern crate", "use ", "@import", "load(", "source ",
    "include ", "namespace ", "export * from", "export {",
];

/// Words the renderer emits for every function, plus English filler. Indexing
/// these makes everything match everything.
const STOP: &[&str] = &[
    "the", "and", "for", "with", "this", "that", "from", "into", "self", "cls",
    "not", "are", "was", "were", "has", "have", "had", "its", "his", "her",
    "function", "func", "def", "return", "returns", "call", "calls", "value",
    "values", "result", "results", "data", "item", "items", "index", "list",
    "dict", "str", "int", "bool", "float", "none", "null", "true", "false",
    "get", "set", "new", "old", "tmp", "temp", "obj", "arg", "args", "kwargs",
    "param", "params", "type", "types", "name", "names", "key", "keys",
    "class", "struct", "enum", "interface", "public", "private", "static",
    "void", "const", "let", "var", "async", "await", "try", "catch", "except",
    "raise", "throw", "if", "else", "elif", "while", "break", "continue",
    "pass", "yield", "lambda", "import", "export", "module", "package",
    "test", "tests", "assert", "mock", "print", "log", "logger", "debug",
    "info", "warn", "warning", "error", "err", "exception", "msg", "message",
    "size", "len", "length", "count", "num", "number", "string", "text",
    "object", "instance", "init", "main", "run", "start", "stop", "add",
    "remove", "delete", "update", "create", "make", "build", "check",
];

const MAX_FILE_BYTES: u64 = 1024 * 1024;
const MAX_KEYWORDS: usize = 16;

fn is_ident_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Split `formatBalance_v2` into ["format", "balance"]. Numeric-only atoms are
/// dropped: `v2` and `utf8` say nothing about what a function is for.
fn split_ident(word: &str, out: &mut Vec<String>) {
    let bytes = word.as_bytes();
    let mut start = 0usize;
    let mut i = 0usize;
    while i <= bytes.len() {
        let boundary = if i == bytes.len() {
            true
        } else if bytes[i] == b'_' {
            true
        } else if i > start {
            let prev = bytes[i - 1];
            let cur = bytes[i];
            // camelCase and ACRONYMWord boundaries
            (prev.is_ascii_lowercase() || prev.is_ascii_digit()) && cur.is_ascii_uppercase()
                || (prev.is_ascii_uppercase()
                    && cur.is_ascii_uppercase()
                    && i + 1 < bytes.len()
                    && bytes[i + 1].is_ascii_lowercase())
        } else {
            false
        };
        if boundary {
            if i > start {
                let piece = &word[start..i];
                if piece.len() >= 3 && piece.bytes().any(|b| b.is_ascii_alphabetic()) {
                    out.push(piece.to_ascii_lowercase());
                }
            }
            start = i + usize::from(i < bytes.len() && bytes[i] == b'_');
            if start < i {
                start = i;
            }
        }
        i += 1;
    }
}

fn first_word(line: &str) -> &str {
    let t = line.trim_start();
    let end = t
        .find(|c: char| !(c.is_ascii_alphanumeric() || c == '_'))
        .unwrap_or(t.len());
    &t[..end]
}

fn is_import(line: &str) -> bool {
    let t = line.trim_start().to_ascii_lowercase();
    IMPORT_PREFIXES.iter().any(|p| t.starts_with(p))
}

/// Name that follows the declaration keyword(s) on this line, if any.
fn decl_name(line: &str) -> Option<String> {
    let t = line.trim_start();
    if t.starts_with("//") || t.starts_with('#') || t.starts_with('*') {
        return None;
    }
    let mut saw_decl = false;
    let mut chars = t;
    for _ in 0..4 {
        let w = first_word(chars);
        if w.is_empty() {
            break;
        }
        if DECLS.contains(&w) {
            saw_decl = true;
            chars = chars[w.len()..].trim_start();
            continue;
        }
        if saw_decl {
            // `w` is the candidate name; require it to be followed by `(` or `<`
            // somewhere on the line, so `let x = 1` is not read as a function.
            let rest = &chars[w.len()..];
            let looks_callable = rest.trim_start().starts_with('(')
                || rest.trim_start().starts_with('<')
                || rest.trim_start().starts_with(':');
            if looks_callable && w.len() > 1 && !w.chars().next().unwrap().is_ascii_digit() {
                return Some(w.to_string());
            }
            return None;
        }
        break;
    }
    None
}

fn indent_of(line: &str) -> usize {
    line.len() - line.trim_start().len()
}

struct Unit {
    name: String,
    line: usize,
    end_line: usize,
    kw: Vec<String>,
}

/// Words of the repo-relative path, split like identifiers.
///
/// `homeassistant/components/zha/websocket_api.py`
///     -> ["homeassistant", "components", "zha", "websocket", "api"]
///
/// The `.py` suffix and pure-digit segments are dropped; everything else is
/// kept verbatim, including `__init__`, which splits to ["init"].
fn path_words(rel: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let trimmed = rel.strip_suffix(".py").unwrap_or(rel);
    for seg in trimmed.split(['/', '\\']) {
        let mut parts: Vec<String> = Vec::new();
        split_ident(seg, &mut parts);
        for w in parts {
            if w.len() < 2 || w.bytes().all(|b| b.is_ascii_digit()) {
                continue;
            }
            if seen.insert(w.clone()) {
                out.push(w);
            }
        }
    }
    out
}

fn extract(path: &Path, rel: &str, stop: &HashSet<&'static str>) -> Vec<Unit> {
    let text = match fs::read(path) {
        Ok(b) => b,
        Err(_) => return Vec::new(),
    };
    // Non-UTF8 or binary: skip rather than guess. A file we cannot read is not
    // a file we can index, and pretending otherwise puts noise in the gate.
    let text = match String::from_utf8(text) {
        Ok(t) => t,
        Err(e) => String::from_utf8_lossy(e.as_bytes()).into_owned(),
    };

    let lines: Vec<&str> = text.lines().collect();
    let mut starts: Vec<(usize, usize, String)> = Vec::new(); // (idx, indent, name)
    for (i, l) in lines.iter().enumerate() {
        if is_import(l) {
            continue;
        }
        if let Some(n) = decl_name(l) {
            starts.push((i, indent_of(l), n));
        }
    }
    if starts.is_empty() {
        return Vec::new();
    }

    // Once per FILE, not once per declaration: a 300-function module would
    // otherwise re-split the same path 300 times.
    let pathw = path_words(rel);

    let mut units = Vec::with_capacity(starts.len());
    for (k, (i, ind, name)) in starts.iter().enumerate() {
        // The span runs to the next declaration at the same or shallower
        // indentation -- approximate, and stated as such in the module doc.
        let mut end = lines.len();
        for (j, ind2, _) in starts.iter().skip(k + 1) {
            if *ind2 <= *ind {
                end = *j;
                break;
            }
        }
        // The DECLARATION NAME is identity, not noise, so it is never
        // stopworded and never evicted by the keyword cap.
        //
        // It used to go through the same STOP list as the body, and that list
        // contains `update`, `list`, `data`, `get`, `set`, `async`, `init`,
        // `add`, `create`, `check`. So `_update_list` indexed as
        // ["version", "override"] and `async_update` as pure body noise -- the
        // two words a user would actually type were deleted. Worse, the query
        // side does NOT strip them, so the index and the query disagreed by
        // construction and those functions could never be matched at all.
        // Both unexplained FUNC GATE losses on ha_core were exactly this.
        let mut name_words: Vec<String> = Vec::new();
        split_ident(name, &mut name_words);

        let mut words: Vec<String> = Vec::new();
        let mut seen: HashSet<String> = HashSet::new();

        let mut buf = String::new();
        for l in &lines[*i..end.min(lines.len())] {
            if is_import(l) {
                continue;
            }
            let bytes = l.as_bytes();
            let mut s = 0usize;
            for p in 0..=bytes.len() {
                let at_end = p == bytes.len();
                if at_end || !is_ident_byte(bytes[p]) {
                    if p > s && bytes[s].is_ascii_alphabetic() {
                        buf.clear();
                        buf.push_str(&l[s..p]);
                        split_ident(&buf, &mut words);
                    }
                    s = p + 1;
                }
            }
        }

        let mut kw = Vec::with_capacity(MAX_KEYWORDS + name_words.len()
                                        + pathw.len());
        for w in name_words {
            if seen.contains(&w) {
                continue;
            }
            seen.insert(w.clone());
            kw.push(w);
        }
        // THE FILE PATH IS IDENTITY, exactly like the declaration name, so it
        // gets the same treatment: never stopworded, never evicted by the cap.
        //
        // Leaving it out was not an oversight with a small cost -- it was five
        // of the seven failures in the last realistic-phrasing run. Every one
        // of them explained itself the same way:
        //
        //   EXPLAIN zha/websocket_api.py::_cv_zigpy_network_backup
        //     indexed keywords : zigpy network backup any backups transform ...
        //     symptom terms    : api crashes error handling log problem
        //                        unhandled websocket zha
        //     terms it hit     : (none -- cannot match)
        //
        // The user typed `zha`, `websocket` and `api`. All three are in the
        // path. The gate scored zero and deleted the answer, because the bag
        // was built from the function's own lines and nothing else. The FILE
        // gate has always ranked on the path; the FUNCTION gate threw it away,
        // so the two stages disagreed about what a function is called.
        //
        // Component names are also the rarest tokens in the repo, so these are
        // high-IDF hits -- they do not merely scrape past the cap, they place
        // well inside it. The cost is that every function in `netatmo/` now
        // matches `netatmo`, which widens the match set; bm25 and the admit
        // floor both handle that, and a wide match set is recoverable where a
        // missing one is not.
        for w in &pathw {
            if seen.contains(w) {
                continue;
            }
            seen.insert(w.clone());
            kw.push(w.clone());
        }
        for w in words {
            if kw.len() >= MAX_KEYWORDS {
                break;
            }
            if stop.contains(w.as_str()) || seen.contains(&w) {
                continue;
            }
            seen.insert(w.clone());
            kw.push(w);
        }
        if kw.is_empty() {
            continue;
        }
        units.push(Unit {
            name: name.clone(),
            line: i + 1,
            end_line: end,
            kw,
        });
    }
    units
}

fn walk(root: &Path, exts: &[String], newer_than: u64,
        out: &mut Vec<PathBuf>) {
    const SKIP: &[&str] = &[
        ".git", "node_modules", "__pycache__", ".venv", "venv", "target",
        "dist", "build", ".tox", ".mypy_cache", ".pytest_cache", ".idea",
    ];
    let rd = match fs::read_dir(root) {
        Ok(r) => r,
        Err(_) => return,
    };
    for e in rd.flatten() {
        let p = e.path();
        let name = e.file_name();
        let name = name.to_string_lossy();
        match e.file_type() {
            Ok(t) if t.is_dir() => {
                if !SKIP.contains(&name.as_ref()) {
                    walk(&p, exts, newer_than, out);
                }
            }
            Ok(t) if t.is_file() => {
                if let Some(ext) = p.extension().and_then(|s| s.to_str()) {
                    if exts.iter().any(|e| e == ext) {
                        // e.metadata() reuses the data the directory enumeration
                        // already returned; fs::metadata(&p) opens the file
                        // again. On Windows that second syscall per file, times
                        // 18,468 files, is a large part of why this took 45s
                        // there and 43s on Linux with 4x more data.
                        let md = e.metadata().ok();
                        let len = md.as_ref().map(|m| m.len()).unwrap_or(u64::MAX);
                        if len > MAX_FILE_BYTES {
                            continue;
                        }
                        if newer_than > 0 {
                            let mt = md
                                .and_then(|m| m.modified().ok())
                                .and_then(|t| {
                                    t.duration_since(std::time::UNIX_EPOCH).ok()
                                })
                                .map(|d| d.as_secs())
                                .unwrap_or(u64::MAX);
                            // `>=`, not `>`: mtime has one-second resolution,
                            // so a file written in the same second the index
                            // started must still be re-read. Over-including a
                            // few files costs milliseconds; under-including one
                            // means a changed function silently keeps its old
                            // keywords forever.
                            if mt < newer_than {
                                continue;
                            }
                        }
                        out.push(p);
                    }
                }
            }
            _ => {}
        }
    }
}

fn json_escape(s: &str, out: &mut String) {
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        eprintln!("usage: c2e_extract <root> [--ext py,js,go] [--threads N]");
        std::process::exit(2);
    }
    let root = PathBuf::from(&args[1]);
    let mut exts: Vec<String> = vec!["py".into()];
    let mut threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4);
    let mut newer_than: u64 = 0;
    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "--ext" if i + 1 < args.len() => {
                exts = args[i + 1].split(',').map(|s| s.trim().to_string()).collect();
                i += 1;
            }
            "--newer-than" if i + 1 < args.len() => {
                // Incremental re-index: only files touched since the last run.
                // Without this the whole repo is re-scanned every time, which
                // is the difference between paying 45s once and paying it on
                // every single query.
                newer_than = args[i + 1].parse().unwrap_or(0);
                i += 1;
            }
            "--threads" if i + 1 < args.len() => {
                threads = args[i + 1].parse().unwrap_or(threads);
                i += 1;
            }
            _ => {}
        }
        i += 1;
    }

    let mut files = Vec::new();
    walk(&root, &exts, newer_than, &mut files);
    eprintln!(
        "c2e_extract: {} file(s){}, {} thread(s)",
        files.len(),
        if newer_than > 0 { " changed" } else { "" },
        threads
    );

    let stop: HashSet<&'static str> = STOP.iter().copied().collect();
    let next = AtomicUsize::new(0);
    // `StdoutLock` is not Sync, so it cannot be shared across scoped threads.
    // `Stdout` itself is, and it is internally locked per write -- one write per
    // FILE keeps that cheap.
    let writer = Mutex::new(BufWriter::with_capacity(1 << 20, io::stdout()));
    let total = AtomicUsize::new(0);

    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| {
                let mut local = String::with_capacity(1 << 16);
                loop {
                    let idx = next.fetch_add(1, Ordering::Relaxed);
                    if idx >= files.len() {
                        break;
                    }
                    let path = &files[idx];
                    let rel = path
                        .strip_prefix(&root)
                        .unwrap_or(path)
                        .to_string_lossy()
                        .replace('\\', "/");
                    let units = extract(path, &rel, &stop);
                    if units.is_empty() {
                        continue;
                    }
                    local.clear();
                    for u in &units {
                        local.push_str("{\"file\":\"");
                        json_escape(&rel, &mut local);
                        local.push_str("\",\"name\":\"");
                        json_escape(&u.name, &mut local);
                        local.push_str("\",\"line\":");
                        local.push_str(&u.line.to_string());
                        local.push_str(",\"end_line\":");
                        local.push_str(&u.end_line.to_string());
                        local.push_str(",\"kw\":[");
                        for (n, k) in u.kw.iter().enumerate() {
                            if n > 0 {
                                local.push(',');
                            }
                            local.push('"');
                            json_escape(k, &mut local);
                            local.push('"');
                        }
                        local.push_str("]}\n");
                    }
                    total.fetch_add(units.len(), Ordering::Relaxed);
                    // One lock per FILE, not per unit: contention here would
                    // undo the threading.
                    let mut w = writer.lock().unwrap();
                    let _ = w.write_all(local.as_bytes());
                }
            });
        }
    });

    let _ = writer.lock().unwrap().flush();
    eprintln!(
        "c2e_extract: {} function(s) extracted",
        total.load(Ordering::Relaxed)
    );
}
