"""
Offline programming thesaurus: concept -> likely code identifiers.

find_symbol matches names/signatures lexically, so a *concept* query ("integrity")
never reaches its *identifier* ("checksum"). This widens a thin query with the code
vocabulary a concept usually maps to. Fully offline, air-gap safe, no model. It is a
COVERAGE-limited stopgap: a code embedder (semantic search) is the unbounded version;
this is the zero-dependency floor that ships in any installer.
"""
from __future__ import annotations

# head concept -> identifier fragments people actually name things
THESAURUS = {
    "integrity": ["checksum", "hash", "digest", "verify", "validate", "sign", "hmac", "crc"],
    "corruption": ["checksum", "hash", "verify", "validate", "integrity"],
    "signature": ["sign", "signature", "checksum", "hmac", "token", "hash"],
    "hash": ["hash", "digest", "checksum", "sha", "md5", "fingerprint"],
    "authenticate": ["auth", "login", "sign", "token", "verify", "session", "credential", "password"],
    "authorize": ["auth", "permission", "role", "grant", "allow", "acl"],
    "encrypt": ["encrypt", "cipher", "aes", "seal", "encode"],
    "decrypt": ["decrypt", "decipher", "unseal", "decode"],
    "save": ["save", "store", "persist", "put", "write", "dump", "commit", "flush", "insert"],
    "persist": ["save", "store", "persist", "write", "dump", "commit"],
    "store": ["store", "save", "put", "cache", "persist", "write"],
    "load": ["load", "read", "restore", "get", "fetch", "open", "parse", "retrieve"],
    "restore": ["restore", "load", "recover", "get", "read", "revert"],
    "retrieve": ["get", "fetch", "load", "read", "query", "lookup"],
    "encode": ["encode", "serialize", "marshal", "dump", "pack", "stringify", "tobytes"],
    "decode": ["decode", "deserialize", "unmarshal", "load", "parse", "unpack"],
    "serialize": ["serialize", "encode", "marshal", "dump", "tojson", "asdict"],
    "parse": ["parse", "decode", "load", "read", "tokenize", "lex"],
    "delete": ["delete", "remove", "drop", "destroy", "purge", "clear", "unlink", "evict"],
    "create": ["create", "new", "make", "build", "init", "alloc", "construct", "spawn"],
    "update": ["update", "set", "modify", "patch", "edit", "change", "mutate"],
    "send": ["send", "post", "emit", "dispatch", "publish", "write", "push"],
    "receive": ["receive", "recv", "read", "consume", "handle", "on", "subscribe", "poll"],
    "request": ["request", "call", "fetch", "get", "post", "send", "http"],
    "response": ["response", "reply", "result", "answer", "resp"],
    "connect": ["connect", "open", "dial", "attach", "bind", "session"],
    "disconnect": ["disconnect", "close", "shutdown", "detach", "release"],
    "retry": ["retry", "backoff", "reattempt", "resend"],
    "throttle": ["throttle", "ratelimit", "limit", "debounce", "acquire"],
    "cache": ["cache", "memo", "store", "buffer", "lru"],
    "validate": ["validate", "verify", "check", "assert", "sanitize", "ensure", "isvalid"],
    "sanitize": ["sanitize", "clean", "escape", "strip", "normalize", "redact"],
    "log": ["log", "record", "trace", "audit", "debug", "warn"],
    "error": ["error", "exception", "fail", "raise", "throw", "err"],
    "handle": ["handle", "process", "dispatch", "on", "callback"],
    "session": ["session", "token", "cookie", "login", "auth", "context"],
    "config": ["config", "settings", "options", "env", "params", "conf"],
    "convert": ["convert", "cast", "to", "as", "transform", "coerce"],
    "compare": ["compare", "diff", "equal", "match", "cmp"],
    "merge": ["merge", "combine", "join", "union", "concat", "extend"],
    "split": ["split", "partition", "chunk", "slice", "tokenize"],
    "compute": ["compute", "calc", "calculate", "eval", "derive"],
    "count": ["count", "len", "size", "total", "tally"],
    "sort": ["sort", "order", "rank", "arrange"],
    "search": ["search", "find", "lookup", "query", "match", "locate"],
    "render": ["render", "draw", "paint", "display", "show", "format"],
    "resolve": ["resolve", "lookup", "find", "match", "dereference"],
    "compress": ["compress", "zip", "deflate", "pack", "gzip"],
    "schedule": ["schedule", "cron", "timer", "defer", "delay", "queue"],
    "lock": ["lock", "mutex", "acquire", "synchronize", "guard"],
}


def expand(query: str, max_terms: int = 14) -> list[str]:
    """Return identifier fragments a concept query likely maps to (excl. the raw query)."""
    q = (query or "").lower().strip()
    out: list[str] = []
    seen = set()
    for w in [q] + q.split():
        for term in THESAURUS.get(w, []):
            if term not in seen and term != q:
                seen.add(term)
                out.append(term)
                if len(out) >= max_terms:
                    return out
    return out
