"""P4 直连 DNS 固定测试：全部离线，只访问本机回环 HTTP/HTTPS 服务。

覆盖：策略结果与校验共用同一次解析、直连只连接已校验 IP（含 IPv6 与已校验
IP 集内回退）、无法固定时 fail-closed、重定向逐跳重新校验/固定、保留 Host
与 TLS SNI/证书主机名校验、SSL_VERIFY=0 仍生效、代理路径不做直连固定。
"""

from __future__ import annotations

import socket
import ssl
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from httpcore._backends.sync import SyncBackend
from httpcore._exceptions import ConnectError, ConnectTimeout

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import smart3w_http  # noqa: E402

from smart3w_url_utils import (  # noqa: E402
    ssrf_blocked,
    url_policy_error,
    url_policy_result,
)

_PROXY_ENV_KEYS = (
    "SMART3W_PROXY_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


@pytest.fixture()
def outbound_env(monkeypatch):
    """隔离宿主机代理与策略开关；默认直连固定开启（SMART3W_DNS_PIN 未设置）。"""
    for key in _PROXY_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key in (
        "SMART3W_TRUST_PROXY_DNS",
        "SMART3W_ALLOWED_HOSTS",
        "SMART3W_ALLOW_UNRESOLVED",
        "SMART3W_SSL_VERIFY",
        "SMART3W_RESPECT_ROBOTS",
        "SMART3W_DNS_PIN",
        "SMART3W_MAX_DOWNLOAD_BYTES",
        "SMART3W_ACCEPT_HTML",
        "SMART3W_DNS_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,127.0.0.2,::1,localhost")
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    return monkeypatch


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        # 记录服务端实际收到的请求行与 Host 头（Host 应始终是原 URL 主机名）。
        self.server.requests.append({"path": self.path, "host": self.headers.get("Host")})
        route = self.server.routes.get(self.path, self.server.default)
        if route is None:
            status, headers, body = 404, {"Content-Length": "0"}, b""
        elif callable(route):
            status, headers, body = route(self)
        else:
            status, headers, body = route
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if not any(key.lower() == "content-length" for key in headers) and "Transfer-Encoding" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass


class _TestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, *, routes=None, default=None, family=socket.AF_INET):
        self.address_family = family
        self.routes = routes or {}
        self.default = default
        self.requests = []
        super().__init__(server_address, _Handler)

    def handle_error(self, request, client_address):
        # TLS 主机名不匹配的负向测试会让服务端握手失败，这里不打印噪音。
        pass


@contextmanager
def _serve(*, routes=None, default=None, host="127.0.0.1", family=socket.AF_INET):
    httpd = _TestHTTPServer((host, 0), routes=routes, default=default, family=family)
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@contextmanager
def _serve_tls(*, certfile, keyfile, sni_seen, routes=None, default=None):
    httpd = _TestHTTPServer(("127.0.0.1", 0), routes=routes, default=default)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(certfile), keyfile=str(keyfile))

    def _record_sni(_sock, server_name, _context):
        sni_seen.append(server_name)
        return None

    context.sni_callback = _record_sni
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


class _DNSSequence:
    """第一次解析与后续解析返回不同答案，模拟 TTL 过期后的 DNS rebinding。"""

    def __init__(self, values):
        self._values = list(values)
        self._index = 0

    def next(self, attempt):
        value = self._values[min(attempt - 1, len(self._values) - 1)]
        if isinstance(value, BaseException):
            raise value
        return value


def _install_dns(monkeypatch, answers):
    """mock socket.getaddrinfo：仅拦截 answers 中的主机名并计数。

    固定连接传给 socket.create_connection 的是 IP 字面量，它会再次调用
    getaddrinfo 做数字地址转换，因此其它主机名（含 IP 字面量）一律透传真实实现。
    """
    calls: list[str] = []
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, family=0, socktype=0, proto=0, flags=0):
        raw_name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
        name = raw_name.lower().rstrip(".")
        if name not in answers:
            return real_getaddrinfo(host, port, family, socktype, proto, flags)
        calls.append(name)
        answer = answers[name]
        if isinstance(answer, _DNSSequence):
            answer = answer.next(calls.count(name))
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, str):
            answer = [answer]
        if not answer:
            return []
        infos = []
        for ip in answer:
            if ":" in ip:
                sockaddr = (ip, port or 0, 0, 0)
                infos.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
            else:
                sockaddr = (ip, port or 0)
                infos.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
        return infos

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return calls


def _make_ca_and_leaf(directory: Path, hostname: str) -> tuple[Path, Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Smart3W Test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_pem = directory / "ca.pem"
    cert_pem = directory / "server.pem"
    key_pem = directory / "server.key"
    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_pem.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    key_pem.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return ca_pem, cert_pem, key_pem


@pytest.fixture(scope="module")
def tls_material(tmp_path_factory):
    return _make_ca_and_leaf(tmp_path_factory.mktemp("tls"), "tls.test")


def _trust_test_ca(monkeypatch, ca_pem: Path) -> ssl.SSLContext:
    """仅测试用：verify=True 时把系统 CA 换成测试 CA，其余仍是真实 TLS 校验。"""
    ca_context = ssl.create_default_context(cafile=str(ca_pem))
    assert ca_context.verify_mode == ssl.CERT_REQUIRED
    assert ca_context.check_hostname is True
    real_transport = httpx.HTTPTransport

    def transport_factory(*args, **kwargs):
        if kwargs.get("verify") is True:
            kwargs["verify"] = ca_context
        return real_transport(*args, **kwargs)

    monkeypatch.setattr(smart3w_http.httpx, "HTTPTransport", transport_factory)
    return ca_context


# ---------------------------------------------------------------------------
# 策略结果接口：同一次解析，原 API 行为不变
# ---------------------------------------------------------------------------


def test_policy_result_uses_the_same_resolution_as_policy_check(outbound_env):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    calls = _install_dns(
        outbound_env, {"rebind.test": _DNSSequence(["93.184.216.34", "127.0.0.1"])}
    )

    result = url_policy_result("https://rebind.test/path?q=1")

    assert result.error is None
    assert result.host == "rebind.test"
    assert result.resolved_ips == ("93.184.216.34",)
    assert calls == ["rebind.test"]


def test_policy_result_reports_same_blocks_as_legacy_policy_apis(outbound_env):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    _install_dns(outbound_env, {"mixed.test": ["10.0.0.1", "93.184.216.34"]})
    expected = "目标主机解析到内网/保留地址，已拦截: 10.0.0.1"

    assert ssrf_blocked("https://mixed.test/") == expected
    assert url_policy_error("https://mixed.test/") == expected
    result = url_policy_result("https://mixed.test/")
    assert result.error == expected
    assert result.resolved_ips == ()


def test_policy_result_returns_shape_error_before_any_dns(outbound_env):
    calls = _install_dns(outbound_env, {})

    result = url_policy_result("ftp://example.com/")

    assert result.error == "仅支持 http/https URL"
    assert result.host == ""
    assert result.resolved_ips == ()
    assert calls == []


def test_policy_result_collects_private_allowed_targets_and_ip_literals(outbound_env):
    calls = _install_dns(
        outbound_env, {"local.test": _DNSSequence(["127.0.0.1", "10.0.0.9"])}
    )

    by_name = url_policy_result("http://local.test:8080/")
    assert by_name.error is None
    assert by_name.host == "local.test"
    assert by_name.resolved_ips == ("127.0.0.1",)

    literal = url_policy_result("http://[::1]:8080/")
    assert literal.error is None
    assert literal.host == "::1"
    assert literal.resolved_ips == ("::1",)
    assert calls == ["local.test"]


def test_policy_result_allowed_but_unresolved_carries_no_ip(outbound_env):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    outbound_env.setenv("SMART3W_ALLOW_UNRESOLVED", "1")
    unresolved = socket.gaierror(-2, "not known")
    calls = _install_dns(outbound_env, {"unresolved.test": unresolved})

    result = url_policy_result("https://unresolved.test/")

    assert result.error is None
    assert result.host == "unresolved.test"
    assert result.resolved_ips == ()
    assert calls == ["unresolved.test"]


# ---------------------------------------------------------------------------
# httpcore 固定后端与 transport 构造
# ---------------------------------------------------------------------------


def test_pinned_backend_maps_original_host_to_validated_ip(outbound_env):
    attempts = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        attempts.append({"host": host, "port": port, "timeout": timeout})
        return "stream"

    outbound_env.setattr(SyncBackend, "connect_tcp", fake_connect)
    backend = smart3w_http._PinnedBackend(
        {
            "Bücher.Example.": ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"),
            "[2606:4700:0:0::1111]": "2606:4700::1111",
        }
    )

    assert backend.connect_tcp("xn--bcher-kva.example", 443, timeout=5) == "stream"
    assert attempts[0]["host"] == "93.184.216.34"
    assert attempts[0]["port"] == 443
    assert 0 < attempts[0]["timeout"] <= 5

    assert backend.connect_tcp("2606:4700::1111", 8443, timeout=None) == "stream"
    assert attempts[1]["host"] == "2606:4700::1111"
    assert attempts[1]["timeout"] is None


def test_pinned_backend_falls_back_only_within_validated_ips(outbound_env):
    attempts = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        attempts.append((host, port))
        if host == "93.184.216.34":
            raise ConnectError("first validated ip refused")
        return "stream"

    outbound_env.setattr(SyncBackend, "connect_tcp", fake_connect)
    backend = smart3w_http._PinnedBackend(
        {"pin.test": ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]}
    )

    assert backend.connect_tcp("pin.test", 80, timeout=5) == "stream"
    assert attempts == [
        ("93.184.216.34", 80),
        ("2606:2800:220:1:248:1893:25c8:1946", 80),
    ]


def test_pinned_backend_raises_last_error_when_all_validated_ips_fail(outbound_env):
    attempts = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        attempts.append(host)
        raise ConnectTimeout("timed out")

    outbound_env.setattr(SyncBackend, "connect_tcp", fake_connect)
    backend = smart3w_http._PinnedBackend(
        {"pin.test": ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]}
    )

    with pytest.raises(ConnectTimeout):
        backend.connect_tcp("pin.test", 443, timeout=2.0)
    assert attempts == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]


def test_pinned_backend_rejects_unmapped_host_and_non_ip_targets(outbound_env):
    called = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        called.append(host)
        return "stream"

    outbound_env.setattr(SyncBackend, "connect_tcp", fake_connect)
    for targets in (
        {},
        {"pin.test": []},
        {"pin.test": ["evil.test"]},
        {"": ["93.184.216.34"]},
    ):
        with pytest.raises(smart3w_http.OutboundPinningError):
            smart3w_http._PinnedBackend(targets)

    backend = smart3w_http._PinnedBackend({"pin.test": ["93.184.216.34"]})
    with pytest.raises(smart3w_http.OutboundPinningError, match="没有本轮校验的固定 IP"):
        backend.connect_tcp("unexpected.test", 443, timeout=2)
    assert called == []


def test_pinned_backend_refuses_unix_socket():
    backend = smart3w_http._PinnedBackend({"pin.test": ["93.184.216.34"]})

    with pytest.raises(smart3w_http.OutboundPinningError, match="Unix socket"):
        backend.connect_unix_socket("/tmp/smart3w.sock", timeout=1)


def test_build_pinned_transport_injects_backend_and_keeps_ssl_verify(outbound_env):
    transport = smart3w_http._build_pinned_transport(
        "pin.test", ("93.184.216.34",), verify=True
    )
    try:
        assert isinstance(transport._pool._network_backend, smart3w_http._PinnedBackend)
        context = transport._pool._ssl_context
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
    finally:
        transport.close()

    insecure = smart3w_http._build_pinned_transport(
        "pin.test", ("93.184.216.34",), verify=False
    )
    try:
        assert insecure._pool._ssl_context.verify_mode == ssl.CERT_NONE
        assert insecure._pool._ssl_context.check_hostname is False
    finally:
        insecure.close()


def test_build_pinned_transport_fails_closed_if_backend_cannot_be_injected(outbound_env):
    real_transport = httpx.HTTPTransport
    closed = []

    class BrokenTransport(real_transport):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._real_pool = self._pool
            self._pool = object()

        def close(self):
            closed.append(True)
            self._real_pool.close()

    outbound_env.setattr(smart3w_http.httpx, "HTTPTransport", BrokenTransport)

    with pytest.raises(smart3w_http.OutboundPinningError, match="不支持固定直连地址"):
        smart3w_http._build_pinned_transport("pin.test", ("93.184.216.34",), verify=True)
    assert closed == [True]


# ---------------------------------------------------------------------------
# 直连端到端：DNS 翻转、fail-closed、opt-out、IPv6、多 IP 回退、重定向
# ---------------------------------------------------------------------------


def test_direct_fetch_uses_validated_ip_after_dns_rebinds(outbound_env, tmp_path):
    calls = _install_dns(
        outbound_env,
        {"pin.test": _DNSSequence(["127.0.0.1", "127.0.0.2", "127.0.0.2"])},
    )
    with _serve(
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"pinned-ok")
    ) as server:
        port = server.server_port
        url = f"http://pin.test:{port}/final"
        output = tmp_path / "page.txt"
        effective = tmp_path / "page.effective"
        content_type = smart3w_http.fetch_url(
            url, str(output), timeout=5, effective_url_path=str(effective)
        )

        assert content_type.startswith("text/plain")
        assert output.read_text(encoding="utf-8") == "pinned-ok"
        assert effective.read_text(encoding="utf-8").strip() == url
        assert [request["host"] for request in server.requests] == [f"pin.test:{port}"]
    assert calls == ["pin.test"]


def test_direct_public_host_never_connects_to_rebound_private_ip(outbound_env, tmp_path):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    calls = _install_dns(
        outbound_env, {"rebind.test": _DNSSequence(["93.184.216.34", "127.0.0.1"])}
    )
    attempts = []

    def refuse_public(self, host, port, timeout=None, local_address=None, socket_options=None):
        attempts.append((host, port))
        raise ConnectError("offline test refuses public addresses")

    outbound_env.setattr(SyncBackend, "connect_tcp", refuse_public)
    output = tmp_path / "page.txt"

    with pytest.raises(httpx.ConnectError):
        smart3w_http.fetch_url("https://rebind.test/final", str(output), timeout=5)

    assert attempts == [("93.184.216.34", 443)]
    assert calls == ["rebind.test"]
    assert not output.exists()


def test_direct_fetch_fails_closed_when_policy_allows_without_pinned_ip(outbound_env, tmp_path):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    outbound_env.setenv("SMART3W_ALLOW_UNRESOLVED", "1")
    calls = _install_dns(
        outbound_env, {"unresolved.test": socket.gaierror(-2, "not known")}
    )
    attempts = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        attempts.append(host)
        return "stream"

    outbound_env.setattr(SyncBackend, "connect_tcp", fake_connect)
    output = tmp_path / "page.txt"

    with pytest.raises(smart3w_http.OutboundPinningError, match="未解析出可固定的 IP"):
        smart3w_http.fetch_url("https://unresolved.test/final", str(output), timeout=5)

    assert calls == ["unresolved.test"]
    assert attempts == []
    assert not output.exists()


def test_dns_pin_opt_out_keeps_unpinned_legacy_direct_connection(outbound_env, tmp_path):
    outbound_env.setenv("SMART3W_DNS_PIN", "0")

    def forbidden_builder(*args, **kwargs):
        raise AssertionError("SMART3W_DNS_PIN=0 must not build a pinned transport")

    outbound_env.setattr(smart3w_http, "_build_pinned_transport", forbidden_builder)
    with _serve(
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"legacy-ok")
    ) as server:
        output = tmp_path / "page.txt"
        content_type = smart3w_http.fetch_url(
            f"http://127.0.0.1:{server.server_port}/final", str(output), timeout=5
        )
        assert content_type.startswith("text/plain")
        assert output.read_text(encoding="utf-8") == "legacy-ok"


def test_direct_fetch_pins_ipv6_hostname_and_literal(outbound_env, tmp_path):
    try:
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            probe.bind(("::1", 0))
        finally:
            probe.close()
    except OSError:
        pytest.skip("IPv6 loopback unavailable")

    calls = _install_dns(
        outbound_env, {"v6.test": _DNSSequence(["::1", "127.0.0.2"])}
    )
    with _serve(
        host="::1",
        family=socket.AF_INET6,
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"ipv6-ok"),
    ) as server:
        port = server.server_port
        host_output = tmp_path / "host.txt"
        literal_output = tmp_path / "literal.txt"
        smart3w_http.fetch_url(f"http://v6.test:{port}/host", str(host_output), timeout=5)
        smart3w_http.fetch_url(f"http://[::1]:{port}/literal", str(literal_output), timeout=5)

        assert host_output.read_text(encoding="utf-8") == "ipv6-ok"
        assert literal_output.read_text(encoding="utf-8") == "ipv6-ok"
        assert [request["host"] for request in server.requests] == [
            f"v6.test:{port}",
            f"[::1]:{port}",
        ]
    assert calls == ["v6.test"]


def test_direct_fetch_falls_back_to_next_validated_ip(outbound_env, tmp_path):
    calls = _install_dns(
        outbound_env, {"multi.test": _DNSSequence([["127.0.0.2", "127.0.0.1"]])}
    )
    with _serve(
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"fallback-ok")
    ) as server:
        port = server.server_port
        output = tmp_path / "page.txt"
        smart3w_http.fetch_url(f"http://multi.test:{port}/final", str(output), timeout=5)

        assert output.read_text(encoding="utf-8") == "fallback-ok"
        assert [request["host"] for request in server.requests] == [f"multi.test:{port}"]
    assert calls == ["multi.test"]


def test_redirect_to_new_host_revalidates_and_repins_each_hop(outbound_env, tmp_path):
    calls = _install_dns(
        outbound_env,
        {
            # 第二跳若错误复用第一跳的固定地址会打到 127.0.0.1 的错误端口；
            # 若重新解析，则会拿到翻转后的错误地址。正确实现只连接各自首答。
            "first.test": _DNSSequence(["127.0.0.1", "127.0.0.2"]),
            "second.test": _DNSSequence(["127.0.0.2", "127.0.0.1"]),
        },
    )
    with _serve(
        host="127.0.0.2",
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"second-ok"),
    ) as second:
        target = f"http://second.test:{second.server_port}/final"
        routes = {"/start": (302, {"Location": target}, b"")}
        with _serve(
            routes=routes,
            default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"first-wrong"),
        ) as first:
            url = f"http://first.test:{first.server_port}/start"
            output = tmp_path / "page.txt"
            effective = tmp_path / "page.effective"
            content_type = smart3w_http.fetch_url(
                url, str(output), timeout=5, effective_url_path=str(effective)
            )

            assert content_type.startswith("text/plain")
            assert output.read_text(encoding="utf-8") == "second-ok"
            assert effective.read_text(encoding="utf-8").strip() == target
            assert [request["host"] for request in first.requests] == [
                f"first.test:{first.server_port}"
            ]
            assert [request["host"] for request in second.requests] == [
                f"second.test:{second.server_port}"
            ]
    assert calls == ["first.test", "second.test"]


# ---------------------------------------------------------------------------
# TLS：固定 IP 后仍按原主机名发送 Host/SNI 并校验证书；SSL_VERIFY=0 仍可用
# ---------------------------------------------------------------------------


def test_https_pinning_preserves_host_sni_and_certificate_verification(
    outbound_env, tmp_path, tls_material
):
    ca_pem, cert_pem, key_pem = tls_material
    _trust_test_ca(outbound_env, ca_pem)
    calls = _install_dns(
        outbound_env, {"tls.test": _DNSSequence(["127.0.0.1", "127.0.0.2"])}
    )
    sni_seen = []
    with _serve_tls(
        certfile=cert_pem,
        keyfile=key_pem,
        sni_seen=sni_seen,
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"secure-ok"),
    ) as server:
        port = server.server_port
        output = tmp_path / "page.txt"
        content_type = smart3w_http.fetch_url(
            f"https://tls.test:{port}/final", str(output), timeout=5
        )

        assert content_type.startswith("text/plain")
        assert output.read_text(encoding="utf-8") == "secure-ok"
        assert [request["host"] for request in server.requests] == [f"tls.test:{port}"]
    assert calls == ["tls.test"]
    assert sni_seen == ["tls.test"]


def test_https_certificate_hostname_is_still_verified_against_original_host(
    outbound_env, tmp_path, tls_material
):
    ca_pem, cert_pem, key_pem = tls_material
    _trust_test_ca(outbound_env, ca_pem)
    calls = _install_dns(outbound_env, {"wrong.test": "127.0.0.1"})
    sni_seen = []
    with _serve_tls(
        certfile=cert_pem,
        keyfile=key_pem,
        sni_seen=sni_seen,
        default=(200, {"Content-Type": "text/plain"}, b"must-not-succeed"),
    ) as server:
        output = tmp_path / "page.txt"
        with pytest.raises(httpx.ConnectError):
            smart3w_http.fetch_url(
                f"https://wrong.test:{server.server_port}/final", str(output), timeout=5
            )
        assert server.requests == []
        assert not output.exists()
    assert calls == ["wrong.test"]
    assert sni_seen == ["wrong.test"]


def test_https_verify_off_still_pins_and_sends_original_sni(
    outbound_env, tmp_path, tls_material
):
    _ca_pem, cert_pem, key_pem = tls_material
    outbound_env.setenv("SMART3W_SSL_VERIFY", "0")
    calls = _install_dns(
        outbound_env, {"tls.test": _DNSSequence(["127.0.0.1", "127.0.0.2"])}
    )
    sni_seen = []
    with _serve_tls(
        certfile=cert_pem,
        keyfile=key_pem,
        sni_seen=sni_seen,
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"insecure-ok"),
    ) as server:
        port = server.server_port
        output = tmp_path / "page.txt"
        content_type = smart3w_http.fetch_url(
            f"https://tls.test:{port}/final", str(output), timeout=5
        )

        assert content_type.startswith("text/plain")
        assert output.read_text(encoding="utf-8") == "insecure-ok"
        assert [request["host"] for request in server.requests] == [f"tls.test:{port}"]
    assert calls == ["tls.test"]
    assert sni_seen == ["tls.test"]


# ---------------------------------------------------------------------------
# 代理路径：仍由代理转发，不做本地直连固定
# ---------------------------------------------------------------------------


def test_proxy_path_is_proxy_routed_and_never_direct_pinned(outbound_env, tmp_path):
    outbound_env.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    calls = _install_dns(
        outbound_env, {"proxied.test": socket.gaierror(-2, "proxy must resolve target")}
    )

    def forbidden_builder(*args, **kwargs):
        raise AssertionError("proxy requests must not build a direct pinned transport")

    outbound_env.setattr(smart3w_http, "_build_pinned_transport", forbidden_builder)
    with _serve(
        default=(200, {"Content-Type": "text/plain; charset=utf-8"}, b"via-proxy")
    ) as proxy:
        outbound_env.setenv("SMART3W_PROXY_URL", f"http://127.0.0.1:{proxy.server_port}")
        outbound_env.setenv("SMART3W_TRUST_PROXY_DNS", "1")
        output = tmp_path / "page.txt"
        content_type = smart3w_http.fetch_url(
            "http://proxied.test:8081/final", str(output), timeout=5
        )

        assert content_type.startswith("text/plain")
        assert output.read_text(encoding="utf-8") == "via-proxy"
        assert [request["path"] for request in proxy.requests] == [
            "http://proxied.test:8081/final"
        ]
        assert [request["host"] for request in proxy.requests] == ["proxied.test:8081"]
    assert calls == []
