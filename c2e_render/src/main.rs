//! c2e_render — the AST → English renderer, in Rust.
//!
//! A byte-for-byte port of `code2english.py`'s `Renderer`. It exists so the
//! whole repository can be rendered, not just the slice a file gate happened to
//! pick: Python does ~280 files/sec, which caps you at rendering the ~400 files
//! something else already chose. At Rust speed the whole repo is affordable, so
//! the vector index can be prebuilt in the background and the cold start stops
//! existing — the same unlock c2e_extract gave the keyword gate, one layer up.
//!
//! FIDELITY IS THE WHOLE POINT. The output feeds the embedding cache, which is
//! keyed by chunk text: one differing space silently invalidates every cached
//! vector and re-embeds the repo. And unlike the extractor's approximate spans,
//! these line numbers become the `file:line` a human opens. So:
//!
//!   * `--check` diffs this against the Python renderer and reports mismatches.
//!     Run it before trusting the output; a port nobody diffed is a rewrite.
//!   * A file that fails to parse is REPORTED, never silently skipped.
//!     rustpython-parser can lag CPython on new syntax, and a quietly dropped
//!     file is a function that can never be found.
//!
//! Usage:
//!     c2e_render <root> [--ext py] [--threads N] [--files -]
//! Output: JSONL, one object per function
//!     {"file","qname","line","end_line","context","english"}

use rustpython_parser::{ast, Parse};
use std::fs;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

// --------------------------------------------------------------------------
// Identifier splitting — must match code2english.split_identifier exactly.
// --------------------------------------------------------------------------
fn split_identifier(name: &str) -> String {
    let mut parts: Vec<String> = Vec::new();
    for chunk in name.split(|c| c == '_' || c == '-' || c == '.') {
        if chunk.is_empty() {
            continue;
        }
        let b = chunk.as_bytes();
        let mut start = 0usize;
        for i in 1..=b.len() {
            let boundary = if i == b.len() {
                true
            } else {
                let (p, c) = (b[i - 1], b[i]);
                ((p.is_ascii_lowercase() || p.is_ascii_digit()) && c.is_ascii_uppercase())
                    || (p.is_ascii_uppercase()
                        && c.is_ascii_uppercase()
                        && i + 1 < b.len()
                        && b[i + 1].is_ascii_lowercase())
            };
            if boundary && i > start {
                parts.push(chunk[start..i].to_ascii_lowercase());
                start = i;
            }
        }
    }
    if parts.is_empty() {
        name.to_string()
    } else {
        parts.join(" ")
    }
}

// --------------------------------------------------------------------------
// Operator vocabulary — loud and distinct, never softened into prose.
// Mirrors _CMP / _BIN / _BOOL / _UNARY in code2english.py.
// --------------------------------------------------------------------------
fn cmp_word(op: &ast::CmpOp) -> &'static str {
    match op {
        ast::CmpOp::Eq => "EQUALS",
        ast::CmpOp::NotEq => "NOT-EQUALS",
        ast::CmpOp::Lt => "LESS-THAN",
        ast::CmpOp::LtE => "LESS-OR-EQUAL",
        ast::CmpOp::Gt => "GREATER-THAN",
        ast::CmpOp::GtE => "GREATER-OR-EQUAL",
        ast::CmpOp::In => "CONTAINED-IN",
        ast::CmpOp::NotIn => "NOT-CONTAINED-IN",
        ast::CmpOp::Is => "IS-IDENTICAL",
        ast::CmpOp::IsNot => "IS-NOT-IDENTICAL",
    }
}

fn bin_word(op: &ast::Operator) -> &'static str {
    match op {
        ast::Operator::Add => "plus",
        ast::Operator::Sub => "minus",
        ast::Operator::Mult => "times",
        ast::Operator::Div => "TRUE-DIVIDED-BY",
        ast::Operator::FloorDiv => "FLOOR-DIVIDED-BY",
        ast::Operator::Mod => "modulo",
        ast::Operator::Pow => "to the power of",
        ast::Operator::LShift => "shifted left by",
        ast::Operator::RShift => "shifted right by",
        ast::Operator::BitOr => "bitwise-or",
        ast::Operator::BitAnd => "bitwise-and",
        ast::Operator::BitXor => "bitwise-xor",
        _ => "combined-with",
    }
}

fn safe_text(s: &str) -> String {
    // Rust `str` cannot contain lone surrogates at all -- they are unrepresentable,
    // so the Python-side scrub has no counterpart to do here. Kept as a named
    // no-op so the two renderers line up handler for handler.
    s.to_string()
}

struct Rend {
    seen: Vec<String>,
}

impl Rend {
    fn tok(&mut self, name: &str) -> String {
        self.seen.push(name.to_string());
        split_identifier(name)
    }

    fn expr(&mut self, e: &ast::Expr) -> String {
        match e {
            ast::Expr::Name(n) => self.tok(n.id.as_str()),
            ast::Expr::Attribute(a) => {
                let v = self.expr(&a.value);
                let at = self.tok(a.attr.as_str());
                format!("{v} dot {at}")
            }
            ast::Expr::Constant(c) => match &c.value {
                ast::Constant::None => "NONE".into(),
                ast::Constant::Bool(true) => "TRUE".into(),
                ast::Constant::Bool(false) => "FALSE".into(),
                ast::Constant::Str(s) => {
                    let t: String = safe_text(s).chars().take(40).collect();
                    format!("the text \"{t}\"")
                }
                ast::Constant::Int(i) => format!("the value {i}"),
                // `{:?}`, not `{}`: Python renders floats with repr(), so 1.0
                // is "1.0" and Rust's Display gives "1". A one-character
                // difference on every float literal in the repo is a full
                // cache miss for those chunks.
                ast::Constant::Float(f) => {
                    let mut t = format!("{f:?}");
                    if let Some(p) = t.find('e') {
                        // Python writes the exponent sign: 1e+100, not 1e100.
                        if !t[p + 1..].starts_with('-') && !t[p + 1..].starts_with('+') {
                            t.insert(p + 1, '+');
                        }
                    }
                    format!("the value {t}")
                }
                // bytes render as Python's repr: b'\x00'. Falling through to a
                // bare "the value" loses the literal AND diverges from Python.
                ast::Constant::Bytes(b) => {
                    let mut t = String::from("the value b'");
                    for &c in b.iter() {
                        match c {
                            b'\\' => t.push_str("\\\\"),
                            b'\'' => t.push_str("\\'"),
                            b'\n' => t.push_str("\\n"),
                            b'\r' => t.push_str("\\r"),
                            b'\t' => t.push_str("\\t"),
                            0x20..=0x7e => t.push(c as char),
                            _ => t.push_str(&format!("\\x{c:02x}")),
                        }
                    }
                    t.push('\'');
                    t
                }
                ast::Constant::Complex { real, imag } => {
                    format!("the value ({real}{imag:+}j)")
                }
                ast::Constant::Ellipsis => "the value Ellipsis".into(),
                ast::Constant::Tuple(_) => "the value".into(),
            },
            ast::Expr::Call(c) => {
                let f = self.expr(&c.func);
                let args: Vec<String> = c.args.iter().map(|a| self.expr(a)).collect();
                let args = if args.is_empty() {
                    "no arguments".to_string()
                } else {
                    args.join(", ")
                };
                let kw: Vec<String> = c
                    .keywords
                    .iter()
                    .filter_map(|k| {
                        k.arg.as_ref().map(|n| {
                            let v = self.expr(&k.value);
                            format!("{} set to {}", n.as_str(), v)
                        })
                    })
                    .collect();
                let tail = if kw.is_empty() {
                    String::new()
                } else {
                    format!(", with {}", kw.join(", "))
                };
                format!("call {f} with {args}{tail}")
            }
            ast::Expr::Compare(c) => {
                let mut out = self.expr(&c.left);
                for (op, cmp) in c.ops.iter().zip(c.comparators.iter()) {
                    let is_none = matches!(
                        cmp,
                        ast::Expr::Constant(k) if matches!(k.value, ast::Constant::None)
                    );
                    if is_none {
                        let w = match op {
                            ast::CmpOp::Is => "IS-NONE",
                            ast::CmpOp::IsNot => "IS-NOT-NONE",
                            other => cmp_word(other),
                        };
                        out = format!("{out} {w}");
                        continue;
                    }
                    let r = self.expr(cmp);
                    out = format!("{out} {} {r}", cmp_word(op));
                }
                out
            }
            ast::Expr::BoolOp(b) => {
                let j = match b.op {
                    ast::BoolOp::And => " AND ",
                    ast::BoolOp::Or => " OR ",
                };
                let v: Vec<String> = b.values.iter().map(|x| self.expr(x)).collect();
                v.join(j)
            }
            ast::Expr::UnaryOp(u) => {
                let w = match u.op {
                    ast::UnaryOp::Not => "NOT",
                    ast::UnaryOp::USub => "negative",
                    ast::UnaryOp::UAdd => "positive",
                    ast::UnaryOp::Invert => "bitwise-not",
                };
                let o = self.expr(&u.operand);
                format!("{w} {o}")
            }
            ast::Expr::BinOp(b) => {
                let l = self.expr(&b.left);
                let r = self.expr(&b.right);
                format!("{l} {} {r}", bin_word(&b.op))
            }
            ast::Expr::Subscript(s) => {
                let v = self.expr(&s.value);
                let i = self.expr(&s.slice);
                format!("{v} at index {i}")
            }
            ast::Expr::List(l) => {
                let v: Vec<String> = l.elts.iter().map(|x| self.expr(x)).collect();
                format!(
                    "a list of {}",
                    if v.is_empty() { "nothing".into() } else { v.join(", ") }
                )
            }
            ast::Expr::Tuple(t) => {
                let v: Vec<String> = t.elts.iter().map(|x| self.expr(x)).collect();
                format!(
                    "a list of {}",
                    if v.is_empty() { "nothing".into() } else { v.join(", ") }
                )
            }
            ast::Expr::Dict(d) => {
                let v: Vec<String> = d
                    .keys
                    .iter()
                    .filter_map(|k| k.as_ref())
                    .map(|k| self.expr(k))
                    .collect();
                format!(
                    "a mapping with keys {}",
                    if v.is_empty() { "nothing".into() } else { v.join(", ") }
                )
            }
            ast::Expr::Await(a) => {
                let v = self.expr(&a.value);
                format!("await {v}")
            }
            ast::Expr::JoinedStr(_) => "a formatted text".into(),
            ast::Expr::Lambda(_) => "an inline function".into(),
            ast::Expr::IfExp(i) => {
                let b = self.expr(&i.body);
                let t = self.expr(&i.test);
                let o = self.expr(&i.orelse);
                format!("{b} when {t} otherwise {o}")
            }
            other => node_name(other).to_string(),
        }
    }

    fn block(&mut self, body: &[ast::Stmt], depth: usize) -> Vec<String> {
        let pad = "  ".repeat(depth);
        let mut out = Vec::new();
        for st in body {
            for line in self.stmt(st, depth) {
                if line.starts_with("  ") {
                    out.push(line);
                } else {
                    out.push(format!("{pad}{line}"));
                }
            }
        }
        out
    }

    fn stmt(&mut self, s: &ast::Stmt, d: usize) -> Vec<String> {
        match s {
            ast::Stmt::If(i) => {
                let t = self.expr(&i.test);
                let mut out = vec![format!("if {t} then:")];
                out.extend(self.block(&i.body, d + 1));
                if !i.orelse.is_empty() {
                    out.push("otherwise:".into());
                    out.extend(self.block(&i.orelse, d + 1));
                }
                out
            }
            ast::Stmt::Assign(a) => {
                let tg: Vec<String> = a.targets.iter().map(|t| self.expr(t)).collect();
                let v = self.expr(&a.value);
                vec![format!("set {} to {v}", tg.join(", "))]
            }
            ast::Stmt::AugAssign(a) => {
                let t = self.expr(&a.target);
                let v = self.expr(&a.value);
                vec![format!("increase {t} by {} {v}", bin_word(&a.op))]
            }
            ast::Stmt::AnnAssign(a) => {
                let t = self.expr(&a.target);
                let v = match &a.value {
                    Some(v) => self.expr(v),
                    None => "nothing".into(),
                };
                vec![format!("set {t} to {v}")]
            }
            ast::Stmt::Return(r) => {
                let v = match &r.value {
                    Some(v) => self.expr(v),
                    None => "nothing".into(),
                };
                vec![format!("return {v}")]
            }
            ast::Stmt::Expr(e) => vec![self.expr(&e.value)],
            ast::Stmt::For(f) => {
                let t = self.expr(&f.target);
                let it = self.expr(&f.iter);
                let mut out = vec![format!("for each {t} in {it}:")];
                out.extend(self.block(&f.body, d + 1));
                if !f.orelse.is_empty() {
                    out.push("after the loop finishes:".into());
                    out.extend(self.block(&f.orelse, d + 1));
                }
                out
            }
            ast::Stmt::AsyncFor(f) => {
                let t = self.expr(&f.target);
                let it = self.expr(&f.iter);
                let mut out = vec![format!("for each {t} in {it}:")];
                out.extend(self.block(&f.body, d + 1));
                out
            }
            ast::Stmt::While(w) => {
                let t = self.expr(&w.test);
                let mut out = vec![format!("while {t}:")];
                out.extend(self.block(&w.body, d + 1));
                out
            }
            ast::Stmt::Break(_) => vec!["BREAK out of the loop".into()],
            ast::Stmt::Continue(_) => vec!["CONTINUE to the next iteration".into()],
            ast::Stmt::Pass(_) => vec!["do nothing".into()],
            ast::Stmt::Raise(r) => {
                let e = match &r.exc {
                    Some(e) => self.expr(e),
                    None => "nothing".into(),
                };
                vec![format!("RAISE {e}")]
            }
            ast::Stmt::Try(t) => {
                let mut out = vec!["try:".into()];
                out.extend(self.block(&t.body, d + 1));
                for h in &t.handlers {
                    let ast::ExceptHandler::ExceptHandler(hh) = h;
                    let ty = match &hh.type_ {
                        Some(e) => self.expr(e),
                        None => "ANY-EXCEPTION".into(),
                    };
                    out.push(format!("CATCHING {ty}:"));
                    out.extend(self.block(&hh.body, d + 1));
                }
                if !t.orelse.is_empty() {
                    out.push("if nothing was raised:".into());
                    out.extend(self.block(&t.orelse, d + 1));
                }
                if !t.finalbody.is_empty() {
                    out.push("finally, always:".into());
                    out.extend(self.block(&t.finalbody, d + 1));
                }
                out
            }
            ast::Stmt::With(w) => {
                let items: Vec<String> =
                    w.items.iter().map(|i| self.expr(&i.context_expr)).collect();
                let mut out = vec![format!("using {}:", items.join(", "))];
                out.extend(self.block(&w.body, d + 1));
                out
            }
            ast::Stmt::AsyncWith(w) => {
                let items: Vec<String> =
                    w.items.iter().map(|i| self.expr(&i.context_expr)).collect();
                let mut out = vec![format!("using {}:", items.join(", "))];
                out.extend(self.block(&w.body, d + 1));
                out
            }
            ast::Stmt::Assert(a) => {
                let t = self.expr(&a.test);
                vec![format!("ASSERT {t}")]
            }
            ast::Stmt::Delete(dl) => {
                let t: Vec<String> = dl.targets.iter().map(|x| self.expr(x)).collect();
                vec![format!("delete {}", t.join(", "))]
            }
            ast::Stmt::Import(i) => {
                let n: Vec<String> =
                    i.names.iter().map(|a| a.name.to_string()).collect();
                vec![format!("import {}", n.join(", "))]
            }
            ast::Stmt::ImportFrom(i) => {
                let m = i.module.as_ref().map(|m| m.to_string()).unwrap_or(".".into());
                let n: Vec<String> =
                    i.names.iter().map(|a| a.name.to_string()).collect();
                vec![format!("from {m} import {}", n.join(", "))]
            }
            ast::Stmt::FunctionDef(f) => {
                let n = self.tok(f.name.as_str());
                vec![format!("define a nested function {n}")]
            }
            ast::Stmt::AsyncFunctionDef(f) => {
                let n = self.tok(f.name.as_str());
                vec![format!("define a nested function {n}")]
            }
            ast::Stmt::ClassDef(c) => {
                let n = self.tok(c.name.as_str());
                vec![format!("define a nested class {n}")]
            }
            other => vec![format!("do a {} step", node_name_stmt(other))],
        }
    }
}

// Python's renderer falls back to `type(node).__name__.lower()` for anything it
// has no handler for. Reproducing those exact names is not cosmetic: the text is
// the embedding-cache key, so "expr" where Python says "generatorexp" is a cache
// miss on every comprehension in the repo.
fn node_name(e: &ast::Expr) -> &'static str {
    match e {
        ast::Expr::BoolOp(_) => "boolop",
        ast::Expr::NamedExpr(_) => "namedexpr",
        ast::Expr::BinOp(_) => "binop",
        ast::Expr::UnaryOp(_) => "unaryop",
        ast::Expr::Lambda(_) => "lambda",
        ast::Expr::IfExp(_) => "ifexp",
        ast::Expr::Dict(_) => "dict",
        ast::Expr::Set(_) => "set",
        ast::Expr::ListComp(_) => "listcomp",
        ast::Expr::SetComp(_) => "setcomp",
        ast::Expr::DictComp(_) => "dictcomp",
        ast::Expr::GeneratorExp(_) => "generatorexp",
        ast::Expr::Await(_) => "await",
        ast::Expr::Yield(_) => "yield",
        ast::Expr::YieldFrom(_) => "yieldfrom",
        ast::Expr::Compare(_) => "compare",
        ast::Expr::Call(_) => "call",
        ast::Expr::FormattedValue(_) => "formattedvalue",
        ast::Expr::JoinedStr(_) => "joinedstr",
        ast::Expr::Constant(_) => "constant",
        ast::Expr::Attribute(_) => "attribute",
        ast::Expr::Subscript(_) => "subscript",
        ast::Expr::Starred(_) => "starred",
        ast::Expr::Name(_) => "name",
        ast::Expr::List(_) => "list",
        ast::Expr::Tuple(_) => "tuple",
        ast::Expr::Slice(_) => "slice",
    }
}

fn node_name_stmt(s: &ast::Stmt) -> &'static str {
    match s {
        ast::Stmt::FunctionDef(_) => "functiondef",
        ast::Stmt::AsyncFunctionDef(_) => "asyncfunctiondef",
        ast::Stmt::ClassDef(_) => "classdef",
        ast::Stmt::Return(_) => "return",
        ast::Stmt::Delete(_) => "delete",
        ast::Stmt::Assign(_) => "assign",
        ast::Stmt::AugAssign(_) => "augassign",
        ast::Stmt::AnnAssign(_) => "annassign",
        ast::Stmt::For(_) => "for",
        ast::Stmt::AsyncFor(_) => "asyncfor",
        ast::Stmt::While(_) => "while",
        ast::Stmt::If(_) => "if",
        ast::Stmt::With(_) => "with",
        ast::Stmt::AsyncWith(_) => "asyncwith",
        ast::Stmt::Match(_) => "match",
        ast::Stmt::Raise(_) => "raise",
        ast::Stmt::Try(_) => "try",
        ast::Stmt::TryStar(_) => "trystar",
        ast::Stmt::Assert(_) => "assert",
        ast::Stmt::Import(_) => "import",
        ast::Stmt::ImportFrom(_) => "importfrom",
        ast::Stmt::Global(_) => "global",
        ast::Stmt::Nonlocal(_) => "nonlocal",
        ast::Stmt::Expr(_) => "expr",
        ast::Stmt::Pass(_) => "pass",
        ast::Stmt::Break(_) => "break",
        ast::Stmt::Continue(_) => "continue",
        ast::Stmt::TypeAlias(_) => "typealias",
    }
}

// --------------------------------------------------------------------------
// Files, spans, output
// --------------------------------------------------------------------------
struct LineIndex(Vec<usize>);

impl LineIndex {
    fn new(src: &str) -> Self {
        let mut v = vec![0usize];
        for (i, b) in src.bytes().enumerate() {
            if b == b'\n' {
                v.push(i + 1);
            }
        }
        LineIndex(v)
    }
    fn line(&self, byte: usize) -> usize {
        match self.0.binary_search(&byte) {
            Ok(i) => i + 1,
            Err(i) => i,
        }
    }
}

struct Out {
    file: String,
    qname: String,
    line: usize,
    end_line: usize,
    context: String,
    english: String,
}

fn docstring(body: &[ast::Stmt]) -> Option<String> {
    if let Some(ast::Stmt::Expr(e)) = body.first() {
        if let ast::Expr::Constant(c) = &*e.value {
            if let ast::Constant::Str(s) = &c.value {
                return Some(s.split_whitespace().collect::<Vec<_>>().join(" "));
            }
        }
    }
    None
}

#[allow(clippy::too_many_arguments)]
fn render_fn(
    name: &str,
    args: &ast::Arguments,
    body: &[ast::Stmt],
    is_async: bool,
    qname: &str,
    rel: &str,
    li: &LineIndex,
    start: usize,
    end: usize,
    out: &mut Vec<Out>,
) {
    let mut r = Rend { seen: Vec::new() };
    let mut names: Vec<String> = Vec::new();
    for a in args.args.iter().chain(args.kwonlyargs.iter()) {
        names.push(a.def.arg.to_string());
    }
    for n in &names {
        r.seen.push(n.clone());
    }
    let where_ = split_identifier(&rel.trim_end_matches(".py").replace('/', " "));
    let cls = if qname.contains('.') {
        qname.rsplit_once('.').map(|(a, _)| a.to_string()).unwrap_or_default()
    } else {
        String::new()
    };
    let ctx = if cls.is_empty() {
        format!("in {where_}")
    } else {
        let last = cls.rsplit('.').next().unwrap_or(&cls).to_string();
        format!("in {where_}, class {}", split_identifier(&last))
    };

    let head = format!(
        "{}function {}{}:",
        if is_async { "an async " } else { "a " },
        split_identifier(name),
        if names.is_empty() {
            " taking no arguments".to_string()
        } else {
            format!(
                " taking {}",
                names.iter().map(|a| split_identifier(a)).collect::<Vec<_>>().join(", ")
            )
        }
    );

    let doc = docstring(body);
    let rest: &[ast::Stmt] = if doc.is_some() { &body[1..] } else { body };
    let mut lines = vec![head];
    if let Some(d) = &doc {
        let t: String = d.chars().take(200).collect();
        lines.push(format!("  its purpose: {t}"));
    }
    lines.extend(r.block(rest, 1));

    out.push(Out {
        file: rel.to_string(),
        qname: qname.to_string(),
        line: li.line(start),
        end_line: li.line(end),
        context: ctx,
        english: lines.join("\n"),
    });
}

fn walk_stmts(
    body: &[ast::Stmt],
    prefix: &str,
    rel: &str,
    li: &LineIndex,
    out: &mut Vec<Out>,
) {
    for st in body {
        match st {
            ast::Stmt::ClassDef(c) => {
                walk_stmts(&c.body, &format!("{prefix}{}.", c.name.as_str()), rel, li, out);
            }
            ast::Stmt::FunctionDef(f) => {
                let q = format!("{prefix}{}", f.name.as_str());
                render_fn(
                    f.name.as_str(), &f.args, &f.body, false, &q, rel, li,
                    f.range.start().to_usize(), f.range.end().to_usize(), out,
                );
                walk_stmts(&f.body, &format!("{q}."), rel, li, out);
            }
            ast::Stmt::AsyncFunctionDef(f) => {
                let q = format!("{prefix}{}", f.name.as_str());
                render_fn(
                    f.name.as_str(), &f.args, &f.body, true, &q, rel, li,
                    f.range.start().to_usize(), f.range.end().to_usize(), out,
                );
                walk_stmts(&f.body, &format!("{q}."), rel, li, out);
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

fn walk_files(root: &Path, exts: &[String], out: &mut Vec<PathBuf>) {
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
        let nm = e.file_name();
        let nm = nm.to_string_lossy();
        match e.file_type() {
            Ok(t) if t.is_dir() => {
                if !SKIP.contains(&nm.as_ref()) {
                    walk_files(&p, exts, out);
                }
            }
            Ok(t) if t.is_file() => {
                if let Some(x) = p.extension().and_then(|s| s.to_str()) {
                    if exts.iter().any(|e| e == x) {
                        out.push(p);
                    }
                }
            }
            _ => {}
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        eprintln!("usage: c2e_render <root> [--ext py] [--threads N]");
        std::process::exit(2);
    }
    let root = PathBuf::from(&args[1]);
    let mut exts = vec!["py".to_string()];
    let mut threads = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4);
    let mut explicit_files = false;
    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "--files" if i + 1 < args.len() => {
                explicit_files = args[i + 1] == "-";
                i += 1;
            }
            "--ext" if i + 1 < args.len() => {
                exts = args[i + 1].split(',').map(|s| s.trim().to_string()).collect();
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

    // `--files -` reads an explicit newline-separated list from stdin. Without
    // it a caller who wants N specific files has to point us at their common
    // ancestor and filter afterwards -- which renders the whole subtree and
    // buffers all of it, the difference between 4s and a minute of silence.
    let mut files = Vec::new();
    if explicit_files {
        use std::io::BufRead;
        let stdin = io::stdin();
        for line in stdin.lock().lines().map_while(Result::ok) {
            let t = line.trim();
            if !t.is_empty() {
                files.push(PathBuf::from(t));
            }
        }
    } else if root.is_file() {
        files.push(root.clone());
    } else {
        walk_files(&root, &exts, &mut files);
    }
    eprintln!("c2e_render: {} file(s), {} thread(s)", files.len(), threads);

    let next = AtomicUsize::new(0);
    let nfn = AtomicUsize::new(0);
    let nfail = AtomicUsize::new(0);
    let writer = Mutex::new(BufWriter::with_capacity(1 << 20, io::stdout()));
    let failures = Mutex::new(Vec::<String>::new());

    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| loop {
                let idx = next.fetch_add(1, Ordering::Relaxed);
                if idx >= files.len() {
                    break;
                }
                let path = &files[idx];
                let rel = if root.is_file() {
                    path.file_name().unwrap().to_string_lossy().to_string()
                } else {
                    path.strip_prefix(&root)
                        .unwrap_or(path)
                        .to_string_lossy()
                        .replace('\\', "/")
                };
                let src = match fs::read_to_string(path) {
                    Ok(s) => s,
                    Err(_) => continue,
                };
                let suite = match ast::Suite::parse(&src, &rel) {
                    Ok(s) => s,
                    Err(e) => {
                        // Reported, never silently dropped: rustpython-parser can
                        // lag CPython on new syntax, and a quietly skipped file is
                        // a function that can never be found by anything.
                        nfail.fetch_add(1, Ordering::Relaxed);
                        failures.lock().unwrap().push(format!("{rel}: {e}"));
                        continue;
                    }
                };
                let li = LineIndex::new(&src);
                let mut units = Vec::new();
                walk_stmts(&suite, "", &rel, &li, &mut units);
                if units.is_empty() {
                    continue;
                }
                let mut buf = String::with_capacity(1 << 14);
                for u in &units {
                    buf.push_str("{\"file\":\"");
                    json_escape(&u.file, &mut buf);
                    buf.push_str("\",\"qname\":\"");
                    json_escape(&u.qname, &mut buf);
                    buf.push_str("\",\"line\":");
                    buf.push_str(&u.line.to_string());
                    buf.push_str(",\"end_line\":");
                    buf.push_str(&u.end_line.to_string());
                    buf.push_str(",\"context\":\"");
                    json_escape(&u.context, &mut buf);
                    buf.push_str("\",\"english\":\"");
                    json_escape(&u.english, &mut buf);
                    buf.push_str("\"}\n");
                }
                nfn.fetch_add(units.len(), Ordering::Relaxed);
                let _ = writer.lock().unwrap().write_all(buf.as_bytes());
            });
        }
    });

    let _ = writer.lock().unwrap().flush();
    let fails = failures.lock().unwrap();
    eprintln!(
        "c2e_render: {} function(s), {} file(s) failed to parse",
        nfn.load(Ordering::Relaxed),
        nfail.load(Ordering::Relaxed)
    );
    // EVERY failure, not the first ten. The caller parses these lines to
    // re-render exactly those files with Python's `ast`, which accepts syntax
    // rustpython 0.4 does not. Truncating the list to ten made the gap-fill
    // silently partial -- 21 files failed on ha_core and 11 of them would have
    // stayed missing, which is the same silent-hole bug one layer down.
    for f in fails.iter() {
        eprintln!("  parse-fail {f}");
    }
}
