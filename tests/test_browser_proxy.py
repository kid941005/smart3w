"""回归测试：浏览器出站策略代理（DNS 固定、私网拦截、CONNECT/HTTP 转发）。"""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import smart3w_browser_proxy as bp
import smart3w_url_utils as url_utils
from smart3w_browser_proxy import BrowserPolicyProxy


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.server.hits.append((self.path, dict(self.headers)))
        body = b"<!doctype html><html><head><title>Rebind</title></head><body>PINNED-OK</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


@pytest.fixture()
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.hits = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _proxy_addr(proxy: BrowserPolicyProxy) -> tuple[str, int]:
    assert proxy.url.startswith("http://127.0.0.1:")
    return "127.0.0.1", int(proxy.url.rsplit(":", 1)[1])


def _read_all(sock: socket.socket) -> bytes:
    chunks = []
    sock.settimeout(5)
    while True:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _send_via_proxy(proxy: BrowserPolicyProxy, request: bytes, follow_up: bytes = b"") -> bytes:
    sock = socket.create_connection(_proxy_addr(proxy), timeout=5)
    try:
        sock.sendall(request)
        if follow_up:
            time.sleep(0.05)
            sock.sendall(follow_up)
        return _read_all(sock)
    finally:
        sock.close()


def _clean_env(monkeypatch):
    for name in (
        "SMART3W_ALLOW_PRIVATE_IPS",
        "SMART3W_ALLOWED_HOSTS",
        "SMART3W_ALLOW_UNRESOLVED",
        "SMART3W_TRUST_PROXY_DNS",
    ):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


def test_http_proxy_blocks_private_target_by_default(local_server, monkeypatch):
    _clean_env(monkeypatch)
    port = local_server.server_address[1]
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy,
            f"GET http://127.0.0.1:{port}/secret HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode(),
        )
        assert response.startswith(b"HTTP/1.1 403 Forbidden")
        assert proxy.denied
    assert local_server.hits == []


def test_connect_proxy_blocks_private_target_by_default(local_server, monkeypatch):
    _clean_env(monkeypatch)
    port = local_server.server_address[1]
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
        )
        assert response.startswith(b"HTTP/1.1 403 Forbidden")
        assert proxy.denied
    assert local_server.hits == []


def test_http_proxy_forwards_when_private_targets_explicitly_allowed(local_server, monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    port = local_server.server_address[1]
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy,
            (
                f"GET http://127.0.0.1:{port}/hello?x=1 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\nProxy-Connection: keep-alive\r\n\r\n"
            ).encode(),
        )
        assert b"200 OK" in response.split(b"\r\n", 1)[0]
        assert b"PINNED-OK" in response
    assert len(local_server.hits) == 1
    path, headers = local_server.hits[0]
    assert path == "/hello?x=1"
    lower = {k.lower(): v for k, v in headers.items()}
    assert "proxy-connection" not in lower
    assert lower.get("connection", "").lower() == "close"


def test_connect_tunnel_relays_when_private_targets_explicitly_allowed(local_server, monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    port = local_server.server_address[1]
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy,
            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode(),
            follow_up=f"GET /tunnel HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode(),
        )
        assert response.startswith(b"HTTP/1.1 200 Connection Established")
        assert b"PINNED-OK" in response
    assert [hit[0] for hit in local_server.hits] == ["/tunnel"]


def test_http_proxy_connects_to_policy_resolved_ip_not_rebound_answer(local_server, monkeypatch):
    """策略解析到公网、后续 DNS 被重绑定到 127.0.0.1 时，只能连第一次解析到的公网 IP。"""
    _clean_env(monkeypatch)
    server_port = local_server.server_address[1]
    answers = ["93.184.216.34", "127.0.0.1"]
    resolve_calls = []

    def fake_resolve(host):
        resolve_calls.append(host)
        return [answers.pop(0)] if answers else ["127.0.0.1"]

    monkeypatch.setattr(url_utils, "resolve_target_ips", fake_resolve)
    real_create = socket.create_connection
    target_addresses = []

    def fake_create(address, timeout=None, source_address=None):
        if address[0] == "93.184.216.34":
            target_addresses.append(address)
            return real_create(("127.0.0.1", server_port), timeout=timeout)
        return real_create(address, timeout=timeout, source_address=source_address)

    monkeypatch.setattr(bp.socket, "create_connection", fake_create)
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy,
            f"GET http://rebind.test:{server_port}/secret HTTP/1.1\r\nHost: rebind.test:{server_port}\r\n\r\n".encode(),
        )
        assert b"200 OK" in response.split(b"\r\n", 1)[0], response[:200]
        assert b"PINNED-OK" in response
        assert not proxy.denied
    assert resolve_calls == ["rebind.test"]
    assert target_addresses == [("93.184.216.34", server_port)]
    assert [hit[0] for hit in local_server.hits] == ["/secret"]


def test_http_proxy_fails_closed_when_policy_has_no_pinned_ip(monkeypatch):
    _clean_env(monkeypatch)
    from smart3w_url_utils import UrlPolicyResult

    monkeypatch.setattr(bp, "url_policy_result", lambda url: UrlPolicyResult(None, "example.com", ()))
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(proxy, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        assert response.startswith(b"HTTP/1.1 403 Forbidden")
        assert proxy.denied


def test_proxy_handles_ws_upgrade_as_http_policy_target(local_server, monkeypatch):
    _clean_env(monkeypatch)
    port = local_server.server_address[1]
    checked = []

    def fake_policy(url):
        checked.append(url)
        return url_utils.url_policy_result(url)

    monkeypatch.setattr(bp, "url_policy_result", fake_policy)
    with BrowserPolicyProxy(upstream_proxy="") as proxy:
        response = _send_via_proxy(
            proxy,
            (
                f"GET ws://127.0.0.1:{port}/socket HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
            ).encode(),
        )
        assert checked == [f"http://127.0.0.1:{port}/socket"]
        assert response.startswith(b"HTTP/1.1 403 Forbidden")
    assert local_server.hits == []


def test_parse_upstream_unquotes_credentials_and_defaults_port():
    scheme, host, port, username, secret = bp._parse_upstream("http://user%40corp:p%3Ass%2Fword@proxy.local")
    assert (scheme, host, port, username, secret) == ("http", "proxy.local", 8080, "user@corp", "p:ss/word")


def test_upstream_http_proxy_connect_uses_pinned_ip_and_basic_auth(monkeypatch):
    """上游 HTTP 代理：CONNECT 目标是策略固定 IP（而非域名重解析），并携带解码后的 Basic 认证。"""
    _clean_env(monkeypatch)
    from smart3w_url_utils import UrlPolicyResult

    monkeypatch.setattr(
        bp,
        "url_policy_result",
        lambda url: UrlPolicyResult(None, "rebind.test", ("93.184.216.34",)),
    )
    captured: list[bytes] = []
    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(1)
    upstream_port = upstream.getsockname()[1]

    def fake_upstream():
        conn, _addr = upstream.accept()
        conn.settimeout(5)
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            captured.append(data)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            forwarded = b""
            while b"\r\n\r\n" not in forwarded:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                forwarded += chunk
            captured.append(forwarded)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        finally:
            conn.close()

    worker = threading.Thread(target=fake_upstream, daemon=True)
    worker.start()
    try:
        with BrowserPolicyProxy(upstream_proxy=f"http://user%40corp:p%3Ass%2Fword@127.0.0.1:{upstream_port}") as proxy:
            response = _send_via_proxy(
                proxy,
                b"CONNECT rebind.test:8080 HTTP/1.1\r\nHost: rebind.test:8080\r\n\r\n",
                follow_up=b"GET /path HTTP/1.1\r\nHost: rebind.test:8080\r\n\r\n",
            )
        worker.join(timeout=5)
        assert not proxy.denied
    finally:
        upstream.close()

    assert response.startswith(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    assert response.endswith(b"OK")
    assert len(captured) == 2
    connect_lines = captured[0].decode("latin-1").split("\r\n")
    assert connect_lines[0] == "CONNECT 93.184.216.34:8080 HTTP/1.1"
    expected = "Basic " + __import__("base64").b64encode(b"user@corp:p:ss/word").decode("ascii")
    assert f"Proxy-Authorization: {expected}" in connect_lines
    forwarded_lines = captured[1].decode("latin-1").split("\r\n")
    assert forwarded_lines[0] == "GET /path HTTP/1.1"
    assert "Proxy-Authorization" not in captured[1].decode("latin-1")


def test_upstream_http_proxy_forwards_plain_http_in_absolute_form(monkeypatch):
    """明文 HTTP 经 HTTP 上游代理使用绝对形式转发，固定 IP 作为目标、保留 Host、附带认证。"""
    _clean_env(monkeypatch)
    from smart3w_url_utils import UrlPolicyResult

    monkeypatch.setattr(
        bp,
        "url_policy_result",
        lambda url: UrlPolicyResult(None, "rebind.test", ("93.184.216.34",)),
    )
    captured: list[bytes] = []
    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(1)
    upstream_port = upstream.getsockname()[1]

    def fake_upstream():
        conn, _addr = upstream.accept()
        conn.settimeout(5)
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            captured.append(data)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        finally:
            conn.close()

    worker = threading.Thread(target=fake_upstream, daemon=True)
    worker.start()
    try:
        with BrowserPolicyProxy(upstream_proxy=f"http://user%40corp:p%3Ass%2Fword@127.0.0.1:{upstream_port}") as proxy:
            response = _send_via_proxy(
                proxy,
                b"GET http://rebind.test:8080/path?q=1 HTTP/1.1\r\nHost: rebind.test:8080\r\n\r\n",
            )
        worker.join(timeout=5)
        assert not proxy.denied
    finally:
        upstream.close()

    assert b"200 OK" in response.split(b"\r\n", 1)[0]
    assert response.endswith(b"OK")
    assert len(captured) == 1
    text = captured[0].decode("latin-1")
    lines = text.split("\r\n")
    assert lines[0] == "GET http://93.184.216.34:8080/path?q=1 HTTP/1.1"
    assert not lines[0].startswith("CONNECT")
    assert "Host: rebind.test:8080" in lines
    expected = "Basic " + __import__("base64").b64encode(b"user@corp:p:ss/word").decode("ascii")
    assert f"Proxy-Authorization: {expected}" in lines
    assert "Connection: close" in lines
