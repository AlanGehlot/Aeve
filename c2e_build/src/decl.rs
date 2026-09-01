//! decl.rs -- `declared_in`, ported to rustpython-parser.
//!
//! WHY THIS NEEDED A REAL PARSER AND NOT A HEURISTIC
//!
//! `declared_in` does not find declarations, it finds BINDINGS: the methods a
//! class defines, its class-level attributes, every `self.x` assigned anywhere
//! inside it, and every parameter a function takes. That is what makes
//! `contains`/`container` true -- `SnmpData` really does contain `async_update`
//! AND `errindex` -- and the containment hop built on it is worth +7 cases.
//!
//! An indentation heuristic (what c2e_extract uses) finds `def` and `class`
//! lines and nothing else. Porting it that way would have left `contains`
//! quietly smaller, the hop quietly weaker, and no error anywhere to notice.
//! `rustpython_parser` gives the real tree, so the port can be exact -- and
//! `--selftest-decl` diffs it against CPython's `ast` to prove it.
//!
//! One difference is unavoidable and is handled here: a file CPython rejects
//! returns `{}` on the Python side, and a file rustpython rejects must do the
//! same. The two parsers do not fail on exactly the same inputs, so the
//! selftest reports parse-disagreements separately from binding-disagreements
//! -- a file only one of them can read is a known, bounded difference, while a
//! file both read and disagree about is a bug.

use rustpython_parser::ast::{self, Stmt, Expr};
use std::collections::{BTreeMap, BTreeSet};

pub type Decls = BTreeMap<String, BTreeSet<String>>;

fn bind(out: &mut Decls, container: &str, name: &str) {
    if name.len() > 1 {
        out.entry(container.to_string())
            .or_default()
            .insert(name.to_ascii_lowercase());
    }
}

/// Every name bound by a target expression, in Store context.
fn store_targets(e: &Expr, out: &mut Decls, container: &str) {
    match e {
        Expr::Name(n) => bind(out, container, n.id.as_str()),
        Expr::Attribute(a) => {
            // `self.x = ...` binds `x` to the enclosing container, which is
            // exactly how the Python version reads an Attribute in Store ctx.
            bind(out, container, a.attr.as_str());
            // The value side is a Load, not a Store; do not descend for binds.
        }
        Expr::Tuple(t) => {
            for el in &t.elts {
                store_targets(el, out, container);
            }
        }
        Expr::List(l) => {
            for el in &l.elts {
                store_targets(el, out, container);
            }
        }
        Expr::Starred(s) => store_targets(&s.value, out, container),
        _ => {}
    }
}

fn walk_expr(e: &Expr, out: &mut Decls, container: &str) {
    // MUST RECURSE EVERYWHERE. The Python version is
    // `for ch in iter_child_nodes(node)` -- a generic walk that reaches every
    // node in the tree -- so a Store hidden in an `if` test, a call argument
    // or a return value is still bound. The first port only visited the
    // obvious statement fields and lost `conf` from
    // `if (conf := config.get(DOMAIN)) is not None:`, plus `last_state`,
    // `mac_address`, `custom_name` and `humidity_key` for the same reason.
    // Under-binding shrinks `contains`, which weakens the containment hop, and
    // nothing would have raised an error.
    match e {
        Expr::NamedExpr(n) => {
            store_targets(&n.target, out, container);
            walk_expr(&n.value, out, container);
        }
        Expr::ListComp(c) => { comp(&c.generators, out, container); walk_expr(&c.elt, out, container); }
        Expr::SetComp(c) => { comp(&c.generators, out, container); walk_expr(&c.elt, out, container); }
        Expr::GeneratorExp(c) => { comp(&c.generators, out, container); walk_expr(&c.elt, out, container); }
        Expr::DictComp(c) => {
            comp(&c.generators, out, container);
            walk_expr(&c.key, out, container);
            walk_expr(&c.value, out, container);
        }
        Expr::BoolOp(b) => for v in &b.values { walk_expr(v, out, container) },
        Expr::BinOp(b) => { walk_expr(&b.left, out, container); walk_expr(&b.right, out, container); }
        Expr::UnaryOp(u) => walk_expr(&u.operand, out, container),
        Expr::Lambda(l) => walk_expr(&l.body, out, container),
        Expr::IfExp(i) => {
            walk_expr(&i.test, out, container);
            walk_expr(&i.body, out, container);
            walk_expr(&i.orelse, out, container);
        }
        Expr::Dict(d) => {
            for k in d.keys.iter().flatten() { walk_expr(k, out, container) }
            for v in &d.values { walk_expr(v, out, container) }
        }
        Expr::Set(s) => for v in &s.elts { walk_expr(v, out, container) },
        Expr::Await(a) => walk_expr(&a.value, out, container),
        Expr::Yield(y) => { if let Some(v) = &y.value { walk_expr(v, out, container) } }
        Expr::YieldFrom(y) => walk_expr(&y.value, out, container),
        Expr::Compare(c) => {
            walk_expr(&c.left, out, container);
            for v in &c.comparators { walk_expr(v, out, container) }
        }
        Expr::Call(c) => {
            walk_expr(&c.func, out, container);
            for a in &c.args { walk_expr(a, out, container) }
            for k in &c.keywords { walk_expr(&k.value, out, container) }
        }
        Expr::FormattedValue(f) => walk_expr(&f.value, out, container),
        Expr::JoinedStr(j) => for v in &j.values { walk_expr(v, out, container) },
        Expr::Attribute(a) => walk_expr(&a.value, out, container),
        Expr::Subscript(s) => { walk_expr(&s.value, out, container); walk_expr(&s.slice, out, container); }
        Expr::Starred(s) => walk_expr(&s.value, out, container),
        Expr::List(l) => for v in &l.elts { walk_expr(v, out, container) },
        Expr::Tuple(t) => for v in &t.elts { walk_expr(v, out, container) },
        Expr::Slice(s) => {
            for v in [&s.lower, &s.upper, &s.step] {
                if let Some(v) = v { walk_expr(v, out, container) }
            }
        }
        _ => {}
    }
}

fn comp(gens: &[ast::Comprehension], out: &mut Decls, container: &str) {
    for g in gens {
        store_targets(&g.target, out, container);
        walk_expr(&g.iter, out, container);
        for c in &g.ifs {
            walk_expr(c, out, container);
        }
    }
}

pub fn walk_body(body: &[Stmt], out: &mut Decls, container: &str) {
    for st in body {
        match st {
            Stmt::FunctionDef(f) => {
                bind(out, container, f.name.as_str());
                let inner = f.name.to_ascii_lowercase();
                for a in f.args.args.iter().chain(f.args.kwonlyargs.iter()) {
                    bind(out, &inner, a.def.arg.as_str());
                }
                walk_body(&f.body, out, &inner);
            }
            Stmt::AsyncFunctionDef(f) => {
                bind(out, container, f.name.as_str());
                let inner = f.name.to_ascii_lowercase();
                for a in f.args.args.iter().chain(f.args.kwonlyargs.iter()) {
                    bind(out, &inner, a.def.arg.as_str());
                }
                walk_body(&f.body, out, &inner);
            }
            Stmt::ClassDef(c) => {
                bind(out, container, c.name.as_str());
                walk_body(&c.body, out, &c.name.to_ascii_lowercase());
            }
            Stmt::Assign(a) => {
                for t in &a.targets {
                    store_targets(t, out, container);
                }
                walk_expr(&a.value, out, container);
            }
            Stmt::AnnAssign(a) => {
                store_targets(&a.target, out, container);
                if let Some(v) = &a.value { walk_expr(v, out, container) }
            }
            Stmt::AugAssign(a) => {
                store_targets(&a.target, out, container);
                walk_expr(&a.value, out, container);
            }
            Stmt::For(f) => {
                store_targets(&f.target, out, container);
                walk_expr(&f.iter, out, container);
                walk_body(&f.body, out, container);
                walk_body(&f.orelse, out, container);
            }
            Stmt::AsyncFor(f) => {
                store_targets(&f.target, out, container);
                walk_expr(&f.iter, out, container);
                walk_body(&f.body, out, container);
                walk_body(&f.orelse, out, container);
            }
            Stmt::While(w) => {
                walk_expr(&w.test, out, container);
                walk_body(&w.body, out, container);
                walk_body(&w.orelse, out, container);
            }
            Stmt::If(i) => {
                walk_expr(&i.test, out, container);
                walk_body(&i.body, out, container);
                walk_body(&i.orelse, out, container);
            }
            Stmt::With(w) => {
                for it in &w.items {
                    walk_expr(&it.context_expr, out, container);
                    if let Some(v) = &it.optional_vars {
                        store_targets(v, out, container);
                    }
                }
                walk_body(&w.body, out, container);
            }
            Stmt::AsyncWith(w) => {
                for it in &w.items {
                    if let Some(v) = &it.optional_vars {
                        store_targets(v, out, container);
                    }
                }
                walk_body(&w.body, out, container);
            }
            Stmt::Try(t) => {
                walk_body(&t.body, out, container);
                walk_body(&t.orelse, out, container);
                walk_body(&t.finalbody, out, container);
                for h in &t.handlers {
                    let ast::ExceptHandler::ExceptHandler(h) = h;
                    // NOT `h.name`. In CPython's tree `except X as err` stores
                    // `err` as a plain string field on the handler, not as a
                    // Name node in Store context -- so `iter_child_nodes` never
                    // yields it and the Python version does not bind it. Binding
                    // it here added `err` to three containers that Python leaves
                    // alone, which is a difference in the wrong direction: the
                    // port must reproduce the original, not improve on it.
                    walk_body(&h.body, out, container);
                }
            }
            // MATCH AND except* WERE MISSING ENTIRELY.
            //
            // The Python side is `for ch in iter_child_nodes(node)` -- a
            // generic walk that reaches every node whatever its kind -- so a
            // hand-written visitor is only correct if it enumerates EVERY
            // statement variant. These two were not enumerated, so every name
            // bound inside a `match` case body or an `except*` block was
            // invisible: on ha_core that was 3,532 keys missing from
            // `contains` and 4,380 from `container`, with zero extra on the
            // Rust side, and no error anywhere.
            //
            // The patterns themselves bind nothing here: `MatchAs.name` and
            // `MatchClass.kwd_attrs` are identifier STRINGS, not Name nodes in
            // Store context, so CPython's walker does not bind them either.
            // The bindings are in the case BODIES.
            Stmt::Match(m2) => {
                walk_expr(&m2.subject, out, container);
                for case in &m2.cases {
                    if let Some(g) = &case.guard {
                        walk_expr(g, out, container);
                    }
                    walk_body(&case.body, out, container);
                }
            }
            Stmt::TryStar(t) => {
                walk_body(&t.body, out, container);
                walk_body(&t.orelse, out, container);
                walk_body(&t.finalbody, out, container);
                for h in &t.handlers {
                    let ast::ExceptHandler::ExceptHandler(h) = h;
                    walk_body(&h.body, out, container);
                }
            }
            Stmt::Expr(e) => walk_expr(&e.value, out, container),
            Stmt::Return(r) => { if let Some(v) = &r.value { walk_expr(v, out, container) } }
            Stmt::Assert(a) => {
                walk_expr(&a.test, out, container);
                if let Some(m) = &a.msg { walk_expr(m, out, container) }
            }
            Stmt::Raise(r) => { if let Some(v) = &r.exc { walk_expr(v, out, container) } }
            Stmt::Delete(d) => for t in &d.targets { walk_expr(t, out, container) },
            _ => {}
        }
    }
}

/// Did the last `declared_in` call fail to PARSE, as opposed to finding nothing?
///
/// These are not the same and the difference is thousands of bindings. A file
/// rustpython cannot read returns `{}`, exactly like a file with no bindings --
/// so a parser that is behind CPython silently shrinks `contains`, weakens the
/// containment hop, and reports nothing. Measured on ha_core: `contains` was
/// short 3,532 keys and `container` 4,380, with ZERO extra on the Rust side,
/// which is the signature of parse failures rather than a walk bug.
pub static PARSE_FAILURES: std::sync::atomic::AtomicUsize =
    std::sync::atomic::AtomicUsize::new(0);

/// The parser's own message for each failure, so the cause is recoverable.
pub static BAD_FILES: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());

/// `{container: {names bound inside it}}`, or empty when the file does not parse.
pub fn declared_in(src: &str) -> Decls {
    let parsed = rustpython_parser::parse(
        src,
        rustpython_parser::Mode::Module,
        "<src>",
    );
    let module = match parsed {
        Ok(ast::Mod::Module(m)) => m,
        Err(e) => {
            PARSE_FAILURES.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            if let Ok(mut g) = BAD_FILES.lock() {
                // Keep WHY, not just how many. "3,532 bindings missing" is a
                // symptom; "these 40 files failed with this message" is a
                // cause, and the two are a rebuild apart.
                g.push(format!("{e}"));
            }
            return Decls::new();
        }
        _ => {
            PARSE_FAILURES.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            return Decls::new();
        }
    };
    let mut out = Decls::new();
    walk_body(&module.body, &mut out, "");
    out.remove("");
    out
}
