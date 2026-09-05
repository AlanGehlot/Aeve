//! c2e_build -- the corpus build, in Rust.
//!
//! `--selftest` is the only mode implemented so far, and deliberately so: the
//! tokeniser is the foundation every table is keyed on, and a port that is
//! 99.9% right produces a corpus subtly unlike the one 20/20 and 48/48 were
//! measured against, with no error anywhere to notice. So it emits one JSON
//! line per file -- the whole token stream -- for the Python side to diff
//! against `line_tokens`, and nothing else gets written until that diff is
//! zero on a real corpus.
//!
//! No dependencies, matching c2e_extract's rule: a build tool that needs a
//! crates.io fetch fails on the machine without network, which is the machine
//! an offline localiser exists for.

mod agg;
mod fcache;
mod build;
mod decl;
mod tok;

use std::fs;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};

fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        Err(_) => return,
    };
    for e in rd.flatten() {
        let p = e.path();
        let name = e.file_name();
        let name = name.to_string_lossy();
        if p.is_dir() {
            // Same skips the Python walker uses; a vendored tree is not corpus.
            if name.starts_with('.')
                || matches!(
                    name.as_ref(),
                    "__pycache__" | "node_modules" | "venv" | ".venv" | "target" | "build"
                )
            {
                continue;
            }
            walk(&p, out);
        } else if name.ends_with(".py") {
            out.push(p);
        }
    }
}

fn json_escape(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// `--build <root> <cfg.json> <out.bin>`
///
/// The config comes from Python because KEYWORD, SWAPPABLE and OMITTABLE are
/// read out of tree-sitter `highlights.scm` by `c2e_scm`, and that loader
/// already works and is the thing that makes the token classes language-
/// neutral. Reimplementing .scm parsing in Rust would be a second place for
/// the language definition to drift.
fn do_build(args: &[String]) {
    use std::io::BufWriter;
    if args.len() < 5 {
        eprintln!("usage: c2e_build --build <root> <cfg.json> <out.bin> [--threads N]");
        std::process::exit(2);
    }
    let root = PathBuf::from(&args[2]);
    let cfg_raw = fs::read_to_string(&args[3]).expect("cfg.json");
    tok::set_noise(json_str_array(&cfg_raw, "noise"));
    let cfg = build::Cfg {
        decl_words: json_str_array(&cfg_raw, "decl_words"),
        keyword: json_str_array(&cfg_raw, "keyword"),
        swappable: json_str_array(&cfg_raw, "swappable"),
        omittable: json_str_array(&cfg_raw, "omittable"),
        gap: json_first_string(&cfg_raw, "gap"),
    };
    let mut files = Vec::new();
    walk(&root, &mut files);
    files.sort();
    let paths: Vec<String> = files.iter().map(|p| p.to_string_lossy().to_string()).collect();
    // `rel` matches the Python's os.path.relpath(f) -- relative to the CWD,
    // not to the root. Python is invoked from the Aeve directory, so this must
    // be too, or the path words differ and the scope changes.
    let cwd = std::env::current_dir().unwrap_or_default();
    let rels: Vec<String> = files
        .iter()
        .map(|p| {
            p.strip_prefix(&cwd)
                .unwrap_or(p)
                .to_string_lossy()
                .replace('\\', "/")
        })
        .collect();
    // LEAVE THE MACHINE A CORE.
    //
    // This is not a build server. It runs on the developer's laptop, next to
    // their editor, their own build, and the agent that called it -- and on a
    // 4-core machine, taking 4 workers means the rest of the system fights the
    // indexer for every one of them. The default is therefore cores MINUS ONE,
    // floored at 1 and capped at 6: past that the serial aggregation on this
    // thread is the bottleneck anyway, so more workers buy nothing and cost
    // memory (each holds a 256-file batch of tokens).
    //
    //   2 cores -> 1 worker    4 -> 3    8 -> 6    16 -> 6
    //
    // `--threads N` and C2E_THREADS override it, in that order. `--threads 0`
    // means "use every core", for the case where the machine IS dedicated.
    let explicit = args
        .iter()
        .position(|x| x == "--threads")
        .and_then(|i| args.get(i + 1))
        .and_then(|s| s.parse::<usize>().ok())
        .or_else(|| std::env::var("C2E_THREADS").ok().and_then(|s| s.parse().ok()));
    let cores = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(2);
    let threads: usize = match explicit {
        Some(0) => cores,
        Some(n) => n,
        None => cores.saturating_sub(1).max(1).min(6),
    };
    eprintln!(
        "c2e_build: {} files, {} worker thread(s) of {} core(s){}",
        paths.len(),
        threads,
        cores,
        if explicit.is_some() { " (set explicitly)" } else { " (one left free)" }
    );
    let t0 = std::time::Instant::now();
    // Same idea as Python's `.c2e_web_files_<SCHEMA>.pkl`, and the reason a
    // warm Python build was beating a cold Rust one.
    let cache_path = format!("{}.fcache", &args[4]);
    let (it, a) = build::build(&paths, &rels, &cfg, threads,
                               if args.iter().any(|x| x == "--no-cache") {
                                   None
                               } else {
                                   Some(cache_path.as_str())
                               });
    let dt = t0.elapsed().as_secs_f64();
    let f = fs::File::create(&args[4]).expect("out.bin");
    let mut w = BufWriter::with_capacity(1 << 22, f);
    agg::write(&mut w, &it, &paths, &a);
    let bad = decl::PARSE_FAILURES.load(std::sync::atomic::Ordering::Relaxed);
    eprintln!(
        "c2e_build: {} files, {} tokens, {} lines, {:.2}s",
        paths.len(),
        it.list.len(),
        a.line_file.len(),
        dt
    );
    if bad > 0 {
        // Write the list next to the binary output so the Python verifier can
        // attribute a contains/container difference to these files instead of
        // anyone guessing at it.
        let side = format!("{}.badparse.txt", &args[4]);
        if let Ok(g) = decl::BAD_FILES.lock() {
            let _ = fs::write(&side, g.join("\n"));
        }
        eprintln!("c2e_build: reasons written to {side}");
        // LOUD, because it is silent damage otherwise. Every one of these
        // files contributes NO containment, so `contains`/`container` come out
        // smaller than the Python's with no error anywhere.
        eprintln!(
            "c2e_build: WARNING -- rustpython could not parse {} of {} files. \
Their bindings are MISSING from contains/container. This is the parser being \
behind CPython (PEP 695 type params, PEP 701 f-strings), not a walk bug.",
            bad,
            paths.len()
        );
    }
}

/// Minimal JSON readers -- the config is ours, written by our own Python, so a
/// full parser would be 700 lines to read four keys.
fn json_str_array(src: &str, key: &str) -> std::collections::HashSet<String> {
    let mut out = std::collections::HashSet::new();
    let pat = format!("\"{}\"", key);
    let Some(i) = src.find(&pat) else { return out };
    let Some(open) = src[i..].find('[') else { return out };
    let start = i + open + 1;
    let Some(close) = src[start..].find(']') else { return out };
    let body = &src[start..start + close];
    let mut cur = String::new();
    let mut inq = false;
    let mut esc = false;
    for c in body.chars() {
        if esc {
            cur.push(match c { 'n' => '\n', 't' => '\t', o => o });
            esc = false;
        } else if c == '\\' && inq {
            esc = true;
        } else if c == '"' {
            if inq { out.insert(std::mem::take(&mut cur)); }
            inq = !inq;
        } else if inq {
            cur.push(c);
        }
    }
    out
}

fn json_first_string(src: &str, key: &str) -> String {
    let pat = format!("\"{}\"", key);
    let Some(i) = src.find(&pat) else { return String::new() };
    let rest = &src[i + pat.len()..];
    let Some(a) = rest.find('"') else { return String::new() };
    let after = &rest[a + 1..];
    let mut out = String::new();
    let mut esc = false;
    for c in after.chars() {
        if esc {
            match c {
                'u' => {}
                'n' => out.push('\n'),
                o => out.push(o),
            }
            esc = false;
        } else if c == '\\' {
            esc = true;
        } else if c == '"' {
            break;
        } else {
            out.push(c);
        }
    }
    out
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() >= 2 && args[1] == "--build" {
        return do_build(&args);
    }
    if args.len() < 3 || (args[1] != "--selftest" && args[1] != "--selftest-decl") {
        eprintln!("usage: c2e_build --selftest|--selftest-decl <root>");
        eprintln!("  --selftest       one JSON line/file: {{\"f\":path,\"lines\":[[tok,...],...]}}");
        eprintln!("  --selftest-decl  one JSON line/file: {{\"f\":path,\"decl\":{{cont:[name,...]}}}}");
        std::process::exit(2);
    }
    let decl_mode = args[1] == "--selftest-decl";
    let root = PathBuf::from(&args[2]);
    let mut files = Vec::new();
    walk(&root, &mut files);
    files.sort();

    let stdout = io::stdout();
    let mut w = BufWriter::with_capacity(1 << 20, stdout.lock());
    let mut buf = String::with_capacity(1 << 16);
    let mut toks: Vec<String> = Vec::with_capacity(64);
    for f in &files {
        let raw = match fs::read(f) {
            Ok(b) => b,
            Err(_) => continue,
        };
        // errors="replace" on the Python side; from_utf8_lossy is the same rule.
        let src = String::from_utf8_lossy(&raw);
        buf.clear();
        if decl_mode {
            // The parser sees the ORIGINAL source. `_strip` is for the token
            // stream; a docstring blanked to newlines still parses, but there
            // is no reason to hand the parser anything but what CPython sees.
            let d = decl::declared_in(&src);
            buf.push_str("{\"f\":");
            json_escape(&f.to_string_lossy().replace('\\', "/"), &mut buf);
            buf.push_str(",\"decl\":{");
            let mut first = true;
            for (cont, names) in &d {
                if !first { buf.push(','); }
                first = false;
                json_escape(cont, &mut buf);
                buf.push_str(":[");
                for (k, nm) in names.iter().enumerate() {
                    if k > 0 { buf.push(','); }
                    json_escape(nm, &mut buf);
                }
                buf.push(']');
            }
            buf.push_str("}}\n");
            let _ = w.write_all(buf.as_bytes());
            continue;
        }
        let stripped = tok::strip(&src);
        buf.push_str("{\"f\":");
        json_escape(&f.to_string_lossy().replace('\\', "/"), &mut buf);
        buf.push_str(",\"lines\":[");
        let mut first = true;
        for line in stripped.split('\n') {
            toks.clear();
            tok::line_tokens(line, &mut toks);
            if !first {
                buf.push(',');
            }
            first = false;
            buf.push('[');
            for (k, t) in toks.iter().enumerate() {
                if k > 0 {
                    buf.push(',');
                }
                json_escape(t, &mut buf);
            }
            buf.push(']');
        }
        buf.push_str("]}\n");
        let _ = w.write_all(buf.as_bytes());
    }
    let _ = w.flush();
    eprintln!("c2e_build: {} files tokenised", files.len());
}
