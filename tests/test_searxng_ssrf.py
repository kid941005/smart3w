"""SearXNG 出站 SSRF 回归：默认拒绝私网、独立放行开关、逐跳重定向与直连固定。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import smart3w_core as core
import smart3w_url_utils as url_utils
from smart3w_pinned_transport import OutboundPinningError


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "SMART3W_PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SMART3W_ALLOW_PRIVATE_IPS",
        "SMART3W_ALLOW_PRIVATE_SEARXNG",
        "SMART3W_DNS_PIN",
        "SMART3W_ALLOWED_HOSTS",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def local_searx():
    requests_seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests_seen.append(self.path)
            body = json.dumps({"results": [{"title": "LOCAL-OK", "url": "https://example.com/"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", requests_seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_searxng_policy_blocks_private_by_default_and_supports_dedicated_opt_in(monkeypatch):
    assert core._searxng_policy("http://127.0.0.1:49338/search?q=x").error
    assert url_utils.url_policy_error("http://127.0.0.1:49338/search?q=x")
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_SEARXNG", "1")
    assert core._searxng_policy("http://127.0.0.1:49338/search?q=x").error is None
    # 独立开关只影响 SearXNG 搜索通道，不放开通用抓取策略。
    assert url_utils.url_policy_error("http://127.0.0.1:49338/search?q=x")
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_SEARXNG")
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    assert core._searxng_policy("http://127.0.0.1:49338/search?q=x").error is None


def test_open_search_blocks_loopback_before_any_request(local_searx, monkeypatch):
    base, seen = local_searx
    monkeypatch.setattr(
        core.httpx,
        "Client",
        lambda **kwargs: pytest.fail("被策略拒绝的目标不应建立 HTTP 客户端"),
    )
    req = urllib.request.Request(f"{base}/search?q=audit-query&format=json")
    with pytest.raises(ValueError, match="搜索目标被拒绝"):
        core._open_search(req, timeout=5)
    assert seen == []


def test_open_search_blocks_metadata_address(local_searx, monkeypatch):
    monkeypatch.setattr(
        core.httpx,
        "Client",
        lambda **kwargs: pytest.fail("云元数据地址不应建立 HTTP 客户端"),
    )
    req = urllib.request.Request("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError, match="搜索目标被拒绝"):
        core._open_search(req, timeout=5)


def test_open_search_dedicated_flag_allows_local_searxng(local_searx, monkeypatch):
    base, seen = local_searx
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_SEARXNG", "1")
    req = urllib.request.Request(f"{base}/search?q=audit-query&format=json")
    with core._open_search(req, timeout=5) as response:
        assert response.status_code == 200
        assert json.loads(response.read())["results"][0]["title"] == "LOCAL-OK"
    assert seen == ["/search?q=audit-query&format=json"]


def test_open_search_redirect_to_private_is_blocked_before_second_request(monkeypatch):
    urls_requested: list[str] = []
    monkeypatch.setenv("SMART3W_DNS_PIN", "0")

    class FakeResponse:
        status_code = 302
        headers = {"location": "http://127.0.0.1:49338/internal"}
        url = "https://public.example/search?q=x"

        def raise_for_status(self):
            raise AssertionError("3xx 不应调用 raise_for_status")

    class FakeStream:
        def __enter__(self):
            return FakeResponse()

        def __exit__(self, *exc):
            return False

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, **kwargs):
            urls_requested.append(url)
            return FakeStream()

    def fake_policy(url):
        if "127.0.0.1" in url:
            return SimpleNamespace(error="禁止访问私网地址", host="", resolved_ips=())
        return SimpleNamespace(error=None, host="public.example", resolved_ips=("93.184.216.34",))

    monkeypatch.setattr(core, "_searxng_policy", fake_policy)
    monkeypatch.setattr(core.httpx, "Client", FakeClient)
    req = urllib.request.Request("https://public.example/search?q=x")
    with pytest.raises(ValueError, match="搜索目标被拒绝"):
        core._open_search(req, timeout=5)
    assert urls_requested == ["https://public.example/search?q=x"]


def test_open_search_direct_connection_pins_ips_from_policy(monkeypatch):
    captured: dict = {}
    built: dict = {}
    sentinel_transport = object()

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}
        url = "https://searx.example/search?q=x"

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b"{}"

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
            return FakeStream()

    def fake_build(host, ips, *, verify):
        built.update(host=host, ips=tuple(ips), verify=verify)
        return sentinel_transport

    monkeypatch.setattr(
        core,
        "_searxng_policy",
        lambda url: SimpleNamespace(error=None, host="searx.example", resolved_ips=("93.184.216.34",)),
    )
    monkeypatch.setattr(core, "_build_pinned_transport", fake_build)
    monkeypatch.setattr(core.httpx, "Client", FakeClient)
    req = urllib.request.Request("https://searx.example/search?q=x")
    with core._open_search(req, timeout=5) as response:
        assert response.read() == b"{}"
    assert built == {"host": "searx.example", "ips": ("93.184.216.34",), "verify": True}
    assert captured["transport"] is sentinel_transport
    assert "proxy" not in captured
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False


def test_open_search_fails_closed_when_pinned_direct_has_no_resolved_ip(monkeypatch):
    monkeypatch.setattr(
        core,
        "_searxng_policy",
        lambda url: SimpleNamespace(error=None, host="searx.example", resolved_ips=()),
    )
    monkeypatch.setattr(
        core.httpx,
        "Client",
        lambda **kwargs: pytest.fail("无可固定 IP 时不应建立 HTTP 客户端"),
    )
    req = urllib.request.Request("https://searx.example/search?q=x")
    with pytest.raises(OutboundPinningError):
        core._open_search(req, timeout=5)


def test_search_redirect_handler_rechecks_private_target_with_dedicated_flag(monkeypatch):
    handler = core._SearchRedirectHandler()
    req = urllib.request.Request("https://public.example/search")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:49338/internal")
    assert exc_info.value.code == 403
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_SEARXNG", "1")
    redirected = handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:49338/internal")
    assert redirected.full_url == "http://127.0.0.1:49338/internal"
