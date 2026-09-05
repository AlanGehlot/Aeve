"""Live web tools — search_web and read_url.

Aeve's local stack (grep, find_symbol, the AST graph, semantic search) answers
everything that lives IN the repo. These two tools are the only way OUT to the
open web: what a library's current API is, whether a version has a known bug,
what an error means when the codebase itself is silent, what a migration guide
says. They are the Tier-4 escalation in the navigation ladder — reached when
local search and the runtime have not settled the question, not before.

search_web uses Google Programmable Search (the official Custom Search JSON API)
when GOOGLE_API_KEY + GOOGLE_CSE_ID are set — free tier, 100 queries/day. With no
key it falls back to DuckDuckGo's keyless HTML endpoint, so the tool works out of
the box (thinner results) and gets better the moment a free Google key is added
to settings.json. read_url fetches a page and returns its readable text with
markup stripped, never raw HTML.

Everything here is best-effort: a network failure comes back as a plain
"Error: ..." string the model can read and react to, never an exception that
would crash the turn. No key is ever logged.
"""
from __future__ import annotations

import os
import re
import html as _html
import ipaddress
from urllib.parse import urlparse, unquote

try:
    import httpx
except Exception:                                    # pragma: no cover
    httpx = None

try:
    from memory.logger import get_logger
    logger = get_logger(__name__)
except Exception:                                    # pragma: no cover
    import logging
    logger = logging.getLogger(__name__)

_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
_TIMEOUT = 20.0


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #
def _google_creds():
    """The free Google Programmable Search credentials, if configured. Read from
    the environment, where config.load_settings puts everything under
    settings.json's api_keys. Accepts a couple of common aliases so the user does
    not have to guess the exact name."""
    key = (os.environ.get("GOOGLE_API_KEY")
           or os.environ.get("GOOGLE_SEARCH_API_KEY")
           or os.environ.get("GOOGLE_CSE_KEY"))
    cx = (os.environ.get("GOOGLE_CSE_ID")
          or os.environ.get("GOOGLE_CX")
          or os.environ.get("GOOGLE_SEARCH_CX"))
    return (key, cx) if (key and cx) else (None, None)


def _strip_tags(s: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


async def _search_google(query: str, num: int, client) -> list:
    key, cx = _google_creds()
    r = await client.get("https://www.googleapis.com/customsearch/v1", params={
        "key": key, "cx": cx, "q": query, "num": max(1, min(num, 10)),
    })
    r.raise_for_status()
    data = r.json()
    out = []
    for it in (data.get("items") or [])[:num]:
        out.append((it.get("title", ""), it.get("link", ""), it.get("snippet", "")))
    return out


async def _search_ddg(query: str, num: int, client) -> list:
    """Keyless fallback. DuckDuckGo's HTML endpoint returns result anchors we can
    parse without an API key — lower quality than Google, but no setup at all."""
    r = await client.post("https://html.duckduckgo.com/html/",
                          data={"q": query}, headers={"User-Agent": _UA})
    r.raise_for_status()
    out = []
    for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                         r.text, re.S):
        url = _html.unescape(m.group(1))
        rd = re.search(r'uddg=([^&]+)', url)          # DDG wraps target in a redirect
        if rd:
            url = unquote(rd.group(1))
        if url.startswith("//"):
            url = "https:" + url
        out.append((_strip_tags(m.group(2)), url, ""))
        if len(out) >= num:
            break
    return out


async def search_web(query: str, num: int = 5) -> str:
    query = (query or "").strip()
    if not query:
        return "Error: search_web requires a non-empty 'query'."
    if httpx is None:
        return "Error: the 'httpx' package is not installed; run `pip install httpx`."
    num = max(1, min(int(num or 5), 10))
    key, cx = _google_creds()
    provider = None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True,
                                     headers={"User-Agent": _UA}) as client:
            if key and cx:
                try:
                    results, provider = await _search_google(query, num, client), "google"
                except Exception as e:
                    logger.warning(f"Google search failed ({e}); falling back to DuckDuckGo.")
                    results, provider = await _search_ddg(query, num, client), "duckduckgo"
            else:
                results, provider = await _search_ddg(query, num, client), "duckduckgo"
    except Exception as e:
        return f"Error: web search failed ({e})."
    if not results:
        hint = "" if (key and cx) else (
            "  (No GOOGLE_API_KEY / GOOGLE_CSE_ID configured, so this used keyless "
            "DuckDuckGo. Add a free Google key in settings.json for better results.)")
        return f"No web results for '{query}'.{hint}"
    lines = [f"=== {len(results)} web result(s) for '{query}' (via {provider}) ==="]
    for i, (title, url, snip) in enumerate(results, 1):
        block = f"{i}. {title}\n   {url}"
        if snip:
            block += f"\n   {_strip_tags(snip)}"
        lines.append(block)
    lines.append("")
    lines.append("Open one with read_url(url=...) to read its full text.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #
def _url_ok(url: str):
    """Guard against being steered at internal services (SSRF): http/https only,
    and no localhost / private / link-local literal address. Hostnames that would
    resolve to a private IP are not caught here — this is a cheap guard for a
    local dev tool, not a hardened proxy."""
    try:
        p = urlparse(url)
    except Exception:
        return False, "unparseable URL"
    if p.scheme not in ("http", "https"):
        return False, f"scheme '{p.scheme}' is not allowed (http/https only)"
    host = (p.hostname or "").lower()
    if not host:
        return False, "no host in URL"
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return False, "refusing to fetch a local/internal host"
    try:
        ip = ipaddress.ip_address(host)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            return False, "refusing to fetch a private/loopback/link-local address"
    except ValueError:
        pass                                          # a hostname, not a literal IP
    return True, ""


def _readable_text(html_str: str) -> str:
    """Turn an HTML page into plain prose: drop script/style/nav-like blocks and
    comments, convert block-enders to newlines so structure survives, strip the
    rest of the tags, unescape entities, collapse runaway whitespace. Not a full
    reader implementation, but enough to make a docs page usable."""
    html_str = re.sub(r"(?is)<(script|style|noscript|template|svg|head|nav|footer|form)[^>]*>.*?</\1>",
                      " ", html_str)
    html_str = re.sub(r"(?is)<!--.*?-->", " ", html_str)
    html_str = re.sub(r"(?i)<br\s*/?>", "\n", html_str)
    html_str = re.sub(r"(?i)</(p|div|section|article|li|ul|ol|h[1-6]|tr|pre|blockquote|table)>",
                      "\n", html_str)
    text = re.sub(r"<[^>]+>", " ", html_str)
    text = _html.unescape(text)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = [ln.rstrip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln.strip())


async def read_url(url: str, max_chars: int = 12000) -> str:
    url = (url or "").strip()
    if not url:
        return "Error: read_url requires a 'url'."
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    ok, why = _url_ok(url)
    if not ok:
        return f"Error: {why}."
    if httpx is None:
        return "Error: the 'httpx' package is not installed; run `pip install httpx`."
    try:
        max_chars = max(500, min(int(max_chars or 12000), 100000))
    except (TypeError, ValueError):
        max_chars = 12000
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True,
                                     headers={"User-Agent": _UA}) as client:
            r = await client.get(url)
            r.raise_for_status()
            ctype = (r.headers.get("content-type") or "").lower()
            body = r.text
    except Exception as e:
        return f"Error: could not fetch {url} ({e})."
    if "html" in ctype or body.lstrip()[:1] == "<":
        body = _readable_text(body)
    body = body.strip()
    if not body:
        return f"(Fetched {url} but found no readable text.)"
    if len(body) > max_chars:
        body = (body[:max_chars]
                + f"\n\n… (truncated at {max_chars} chars — call read_url again "
                  f"with a larger max_chars if you need the rest.)")
    return f"# {url}\n\n{body}"
