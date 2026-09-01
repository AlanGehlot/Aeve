"""search_web / read_url — parsing, provider selection, and the SSRF guard,
all with httpx mocked so nothing here touches the network.

Live results obviously need a real run; what these lock down is the logic that
turns a provider response into text the model can use, that Google is preferred
only when both credentials are present, and that read_url refuses local/private
targets. The tests drive the coroutines with asyncio.run() so they need no
pytest-asyncio plugin — they run under a bare pytest.
"""
import asyncio
import pytest

pytest.importorskip("httpx")
web = pytest.importorskip("thinking.web_tools")


class _Resp:
    def __init__(self, *, json_data=None, text="", headers=None, status=200):
        self._json, self.text = json_data, text
        self.headers, self._status = headers or {}, status

    def raise_for_status(self):
        if self._status >= 400:
            raise RuntimeError(f"HTTP {self._status}")

    def json(self):
        return self._json


class _Client:
    """Stands in for httpx.AsyncClient. `handler(method, url, params, data)`
    returns a _Resp."""
    def __init__(self, handler, **kw):
        self._h = handler

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, **k):
        return self._h("GET", url, params, None)

    async def post(self, url, data=None, headers=None, **k):
        return self._h("POST", url, None, data)


def _install(monkeypatch, handler):
    class _HX:
        @staticmethod
        def AsyncClient(**kw):
            return _Client(handler, **kw)
    monkeypatch.setattr(web, "httpx", _HX)


def test_google_used_when_both_creds_present(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_CSE_ID", "cx")

    def handler(method, url, params, data):
        assert "customsearch" in url, "should hit the Google Custom Search API"
        return _Resp(json_data={"items": [
            {"title": "Pygame docs", "link": "https://pygame.org/docs", "snippet": "the docs"},
            {"title": "Issue 42", "link": "https://github.com/x/y/issues/42", "snippet": "a bug"},
        ]})

    _install(monkeypatch, handler)
    out = asyncio.run(web.search_web("pygame mixer volume", num=5))
    assert "via google" in out
    assert "https://pygame.org/docs" in out and "Issue 42" in out
    assert "read_url" in out


def test_falls_back_to_ddg_without_creds(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CSE_ID", raising=False)
    ddg_html = (
        '<a rel="nofollow" class="result__a" '
        'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2F">'
        'Python <b>docs</b></a>'
    )

    def handler(method, url, params, data):
        assert "duckduckgo" in url
        return _Resp(text=ddg_html)

    _install(monkeypatch, handler)
    out = asyncio.run(web.search_web("python docs", num=3))
    assert "via duckduckgo" in out
    assert "https://docs.python.org/3/" in out       # redirect unwrapped + unescaped
    assert "Python docs" in out                       # tags stripped from title


def test_read_url_extracts_readable_text(monkeypatch):
    page = (
        "<html><head><title>t</title><style>.x{color:red}</style></head>"
        "<body><nav>menu menu</nav>"
        "<h1>Install</h1><p>Run pip install pygame-ce for Python 3.14.</p>"
        "<script>tracker()</script>"
        "<p>Then import pygame.</p></body></html>"
    )

    def handler(method, url, params, data):
        return _Resp(text=page, headers={"content-type": "text/html; charset=utf-8"})

    _install(monkeypatch, handler)
    out = asyncio.run(web.read_url("https://example.com/guide"))
    assert "pip install pygame-ce for Python 3.14" in out
    assert "Then import pygame" in out
    assert "tracker()" not in out and "<script" not in out    # script dropped
    assert "color:red" not in out                              # style dropped
    assert out.startswith("# https://example.com/guide")


def test_read_url_refuses_local_and_bad_scheme():
    for bad in ("http://127.0.0.1/admin", "http://localhost:8080",
                "http://169.254.169.254/latest/meta-data", "file:///etc/passwd"):
        out = asyncio.run(web.read_url(bad))
        assert out.startswith("Error:"), f"{bad} should be refused, got: {out[:60]}"


def test_search_web_empty_query():
    assert asyncio.run(web.search_web("   ")).startswith("Error:")


if __name__ == "__main__":
    class _MP:
        import os as _os
        def setenv(self, k, v): self._os.environ[k] = v
        def delenv(self, k, raising=False): self._os.environ.pop(k, None)
        def setattr(self, o, n, v): setattr(o, n, v)
    test_google_used_when_both_creds_present(_MP())
    test_falls_back_to_ddg_without_creds(_MP())
    test_read_url_extracts_readable_text(_MP())
    test_read_url_refuses_local_and_bad_scheme()
    test_search_web_empty_query()
    print("OK: web tools behave.")
