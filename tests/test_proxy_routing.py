"""统一代理解析回归：显式代理优先、标准变量回退、NO_PROXY 直连。"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import smart3w_core as core  # noqa: E402
import smart3w_fetch_utils as fetch_utils  # noqa: E402
import smart3w_search_providers as sp  # noqa: E402
import smart3w_url_utils as url_utils  # noqa: E402

_PROXY_ENV = (
    "SMART3W_PROXY_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


@pytest.fixture(autouse=True)
def _clean_proxy_environment(monkeypatch):
    """隔离运行测试的宿主代理变量（例如带方括号 IPv6 的 NO_PROXY）。"""
    for name in _PROXY_ENV:
        monkeypatch.delenv(name, raising=False)


def test_proxy_for_url_prefers_explicit_and_normalizes_socks(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://standard-http.test:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://standard-https.test:8080")
    assert url_utils.proxy_for_url("http://api.example.com/") == "http://standard-http.test:8080"
    assert url_utils.proxy_for_url("https://api.example.com/") == "http://standard-https.test:8080"

    monkeypatch.setenv("SMART3W_PROXY_URL", "socks5h://explicit.test:1080")
    assert url_utils.explicit_proxy_url() == "socks5://explicit.test:1080"
    assert url_utils.proxy_for_url("http://api.example.com/") == "socks5://explicit.test:1080"
    assert url_utils.proxy_for_url("https://api.example.com/") == "socks5://explicit.test:1080"


def test_proxy_for_url_falls_back_to_all_proxy(monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "socks5h://fallback.test:1080")
    assert url_utils.proxy_for_url("https://api.example.com/") == "socks5://fallback.test:1080"
    assert url_utils.proxy_for_url("http://api.example.com/") == "socks5://fallback.test:1080"


def test_proxy_for_url_no_proxy_bypasses_explicit_proxy(monkeypatch):
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://explicit.test:8080")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1],api.example.com,.internal.test")
    assert url_utils.proxy_for_url("https://api.example.com/") is None
    assert url_utils.proxy_for_url("http://[::1]:8080/") is None
    assert url_utils.proxy_for_url("https://svc.internal.test/") is None
    assert url_utils.proxy_for_url("https://github.com/") == "http://explicit.test:8080"


def test_explicit_urllib_proxy_handler_only_installed_when_configured(monkeypatch):
    assert url_utils.urllib_explicit_proxy_handler() is None
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://explicit.test:8080")
    handler = url_utils.urllib_explicit_proxy_handler()
    assert isinstance(handler, urllib.request.ProxyHandler)
    assert handler.proxies == {
        "http": "http://explicit.test:8080",
        "https": "http://explicit.test:8080",
    }


class _Response:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def iter_bytes(self):
        yield self._payload


class _Stream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, *exc_info):
        return False


def _capture_request_client(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, *args, **kwargs):
            return _Stream(_Response(200, json.dumps({"results": []}).encode()))

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)
    return captured


def test_request_json_uses_explicit_proxy_without_httpx_env_parsing(monkeypatch):
    captured = _capture_request_client(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://standard.test:8080")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    monkeypatch.setenv("SMART3W_PROXY_URL", "socks5h://explicit.test:1080")
    status, payload = sp._request_json("GET", "https://api.example.com/search")
    assert (status, payload) == (200, {"results": []})
    assert captured["proxy"] == "socks5://explicit.test:1080"
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False


def test_request_json_uses_standard_proxy_when_explicit_missing(monkeypatch):
    captured = _capture_request_client(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://standard.test:8080")
    assert sp._request_json("GET", "https://api.example.com/search")[0] == 200
    assert captured["proxy"] == "http://standard.test:8080"
    assert captured["trust_env"] is False


def test_request_json_bypasses_proxy_for_no_proxy_host(monkeypatch):
    captured = _capture_request_client(monkeypatch)
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://explicit.test:8080")
    monkeypatch.setenv("NO_PROXY", "api.example.com")
    assert sp._request_json("GET", "https://api.example.com/search")[0] == 200
    assert captured["proxy"] is None
    assert captured["trust_env"] is False


def test_request_json_direct_when_no_proxy_configured(monkeypatch):
    captured = _capture_request_client(monkeypatch)
    assert sp._request_json("GET", "https://api.example.com/search")[0] == 200
    assert captured["proxy"] is None
    assert captured["trust_env"] is False


def test_core_sitemap_opener_installs_explicit_proxy_handler(monkeypatch):
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://explicit.test:8080")
    captured = {}
    sentinel = object()

    class FakeOpener:
        def open(self, req, timeout=None):
            captured["timeout"] = timeout
            return sentinel

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return FakeOpener()

    monkeypatch.setattr(core.urllib.request, "build_opener", fake_build_opener)
    req = urllib.request.Request("https://searx.example.com/search?q=test")
    result = core._open_sitemap(req)
    assert result is sentinel
    proxy_handlers = [h for h in captured["handlers"] if isinstance(h, urllib.request.ProxyHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {
        "http": "http://explicit.test:8080",
        "https": "http://explicit.test:8080",
    }


def test_core_search_opener_uses_httpx_proxy_without_env_parsing(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}
        url = "https://searx.example.com/search?q=test"

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b'{"results": []}'

    class FakeStream:
        def __enter__(self):
            return FakeResponse()

        def __exit__(self, *exc):
            return False

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            return FakeStream()

    monkeypatch.setenv("SMART3W_PROXY_URL", "socks5h://explicit.test:1080")
    monkeypatch.setenv("HTTPS_PROXY", "http://standard.test:8080")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    monkeypatch.setattr(core.httpx, "Client", FakeClient)
    monkeypatch.setattr(core, "_searxng_policy", lambda url: SimpleNamespace(error=None))
    req = urllib.request.Request("https://searx.example.com/search?q=test")
    with core._open_search(req, timeout=5) as response:
        assert response.read() == b'{"results": []}'
    assert captured["proxy"] == "socks5://explicit.test:1080"
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False
    assert "transport" not in captured


def test_robots_checker_installs_explicit_proxy_handler(monkeypatch):
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://explicit.test:8080")
    checker = fetch_utils.RobotsChecker()
    proxy_handlers = [h for h in checker._opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {
        "http": "http://explicit.test:8080",
        "https": "http://explicit.test:8080",
    }
