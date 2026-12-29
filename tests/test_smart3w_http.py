"""smart3w_http 轻量抓取器测试（本地 HTTP 服务，不访问外网）。"""

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import smart3w_http  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
            return
        if self.path == "/final":
            body = b"<html><body><h1>Hello</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/markdown":
            body = b"# Hello\n\nMarkdown body\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/large":
            body = b"x" * 100
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/to-private":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
            return
        if self.path == "/slow-body":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "40")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def local_server(monkeypatch):
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.delenv("SMART3W_ALLOWED_HOSTS", raising=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def test_fetch_follows_redirect_and_records_effective_url(local_server, tmp_path):
    output = tmp_path / "page.html"
    effective = tmp_path / "page.effective"
    content_type = smart3w_http.fetch_url(
        local_server + "/start",
        str(output),
        timeout=5,
        effective_url_path=str(effective),
    )

    assert output.read_text(encoding="utf-8") == "<html><body><h1>Hello</h1></body></html>"
    assert effective.read_text(encoding="utf-8").strip() == local_server + "/final"
    assert content_type.startswith("text/html")


def test_markdown_content_type_is_returned(local_server, tmp_path):
    output = tmp_path / "page.md"
    content_type = smart3w_http.fetch_url(local_server + "/markdown", str(output), timeout=5)

    assert output.read_text(encoding="utf-8") == "# Hello\n\nMarkdown body\n"
    assert content_type.startswith("text/markdown")


def test_httpx_fetch_enforces_total_deadline_on_slow_body(local_server, tmp_path):
    output = tmp_path / "slow.txt"
    started = time.monotonic()
    with pytest.raises((TimeoutError, smart3w_http.httpx.TimeoutException)):
        smart3w_http.fetch_url(local_server + "/slow-body", str(output), timeout=1)
    elapsed = time.monotonic() - started

    assert elapsed < 1.8
    assert not output.exists()
    assert not (tmp_path / "slow.txt.part").exists()


def test_redirect_to_private_address_is_blocked(local_server, tmp_path, monkeypatch):
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    output = tmp_path / "page.html"
    with pytest.raises(smart3w_http.BlockedURLError):
        smart3w_http.fetch_url(local_server + "/to-private", str(output), timeout=5)
    assert not output.exists()


def test_blocked_url_reason_distinguishes_policy_and_robots(local_server, tmp_path, monkeypatch):
    # 错误文本里即使含 robots 字样（例如主机名 robots.example），仍是普通策略拒绝。
    real_policy_check = smart3w_http._url_policy_error
    monkeypatch.setattr(smart3w_http, "_url_policy_error", lambda url: f"主机不在允许列表: {url}")
    with pytest.raises(smart3w_http.BlockedURLError) as policy_exc:
        smart3w_http.fetch_url("https://robots.example/page", str(tmp_path / "policy.html"), engine="curl")
    assert policy_exc.value.reason == "policy"
    monkeypatch.setattr(smart3w_http, "_url_policy_error", real_policy_check)

    class _DenyAll:
        def allows(self, _url):
            return False

    with pytest.raises(smart3w_http.BlockedURLError) as robots_exc:
        smart3w_http.fetch_url(
            local_server + "/final", str(tmp_path / "robots.html"), robots_checker=_DenyAll(), engine="curl"
        )
    assert robots_exc.value.reason == "robots"


def test_redirect_limit_is_a_structured_block_reason(local_server, tmp_path):
    with pytest.raises(smart3w_http.BlockedURLError) as excinfo:
        smart3w_http.fetch_url(local_server + "/start", str(tmp_path / "redirect.html"), max_redirects=0)
    assert excinfo.value.reason == "redirect_limit"


def test_direct_private_url_is_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    with pytest.raises(smart3w_http.BlockedURLError):
        smart3w_http.fetch_url("http://169.254.169.254/latest", str(tmp_path / "x.html"), timeout=5)


def test_allowlist_blocks_non_listed_host(local_server, tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_ALLOWED_HOSTS", "example.com")
    with pytest.raises(smart3w_http.BlockedURLError):
        smart3w_http.fetch_url(local_server + "/final", str(tmp_path / "x.html"), timeout=5)


def test_download_limit_aborts_large_response(local_server, tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_MAX_DOWNLOAD_BYTES", "10")
    output = tmp_path / "large.txt"
    with pytest.raises(smart3w_http.DownloadTooLarge):
        smart3w_http.fetch_url(local_server + "/large", str(output), timeout=5)
    assert not output.exists()


def test_resolve_url_joins_relative_location(capsys):
    rc = smart3w_http.main(["--resolve-url", "https://example.com/a/b", "../c"])

    assert rc == 0
    assert capsys.readouterr().out.strip() == "https://example.com/c"


def test_proxy_for_honors_no_proxy_with_ipv6_brackets(monkeypatch):
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1],example.com")

    assert smart3w_http._proxy_for("http://[::1]:8080/") is None
    assert smart3w_http._proxy_for("https://example.com/") is None
    assert smart3w_http._proxy_for("https://other.test/") == "http://127.0.0.1:7890"


def test_pinned_ip_prefers_public_resolution(monkeypatch):
    monkeypatch.delenv("SMART3W_PROXY_URL", raising=False)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.setenv("SMART3W_DNS_PIN", "1")
    monkeypatch.setattr(smart3w_http, "resolve_target_ips", lambda host: ["10.0.0.1", "93.184.216.34"])

    assert smart3w_http._pinned_ip_for("https://example.com/a") == "93.184.216.34"


def test_pinned_ip_skips_private_only_and_ip_literals(monkeypatch):
    monkeypatch.delenv("SMART3W_PROXY_URL", raising=False)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.setenv("SMART3W_DNS_PIN", "1")
    monkeypatch.setattr(smart3w_http, "resolve_target_ips", lambda host: ["127.0.0.1"])

    assert smart3w_http._pinned_ip_for("https://internal.test/") is None
    assert smart3w_http._pinned_ip_for("https://93.184.216.34/") is None


def test_pinned_ip_disabled_by_env(monkeypatch):
    monkeypatch.delenv("SMART3W_PROXY_URL", raising=False)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.setenv("SMART3W_DNS_PIN", "0")
    monkeypatch.setattr(smart3w_http, "resolve_target_ips", lambda host: ["93.184.216.34"])

    assert smart3w_http._pinned_ip_for("https://example.com/") is None


def _clean_proxy_env(monkeypatch):
    for name in (
        "SMART3W_PROXY_URL",
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
        "SMART3W_ALLOW_PRIVATE_IPS",
        "SMART3W_ALLOWED_HOSTS",
        "SMART3W_ALLOW_UNRESOLVED",
        "SMART3W_TRUST_PROXY_DNS",
        "SMART3W_DNS_PIN",
    ):
        monkeypatch.delenv(name, raising=False)


def test_curl_engine_pins_to_policy_resolution_without_second_dns_lookup(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _clean_proxy_env(monkeypatch)
    monkeypatch.setenv("SMART3W_DNS_PIN", "1")
    answers = ["93.184.216.34", "127.0.0.1"]
    resolve_calls = []

    def fake_resolve(host):
        resolve_calls.append(host)
        return [answers.pop(0)] if answers else ["127.0.0.1"]

    import smart3w_url_utils as url_utils

    monkeypatch.setattr(url_utils, "resolve_target_ips", fake_resolve)
    commands = []

    def fake_run(cmd, capture_output=True, text=True, timeout=None):
        commands.append(list(cmd))
        header_path = cmd[cmd.index("-D") + 1]
        Path(header_path).write_text("HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n", encoding="utf-8")
        out_path = cmd[cmd.index("-o") + 1]
        Path(out_path).write_text("PINNED-BODY", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="200", stderr="")

    monkeypatch.setattr(smart3w_http.subprocess, "run", fake_run)
    output = tmp_path / "pinned.html"
    smart3w_http._fetch_with_curl("http://rebind.test:8080/secret", str(output), timeout=5)
    assert output.read_text(encoding="utf-8") == "PINNED-BODY"
    assert resolve_calls == ["rebind.test"]
    assert len(commands) == 1
    cmd = commands[0]
    assert "--resolve" in cmd
    assert cmd[cmd.index("--resolve") + 1] == "rebind.test:8080:93.184.216.34"


def test_curl_engine_fails_closed_when_policy_allows_without_pinned_ip(tmp_path, monkeypatch):
    _clean_proxy_env(monkeypatch)
    monkeypatch.setenv("SMART3W_DNS_PIN", "1")
    monkeypatch.setenv("SMART3W_ALLOW_UNRESOLVED", "1")
    import smart3w_url_utils as url_utils

    monkeypatch.setattr(url_utils, "resolve_target_ips", lambda host: [])
    called = []
    monkeypatch.setattr(smart3w_http.subprocess, "run", lambda *a, **k: called.append(1))
    with pytest.raises(smart3w_http.OutboundPinningError):
        smart3w_http._fetch_with_curl("http://unresolved.test:8080/secret", str(tmp_path / "x.html"), timeout=5)
    assert called == []


def test_curl_engine_ip_literal_does_not_need_resolve_override(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _clean_proxy_env(monkeypatch)
    monkeypatch.setenv("SMART3W_DNS_PIN", "1")
    monkeypatch.setattr(
        smart3w_http,
        "resolve_target_ips",
        lambda host: (_ for _ in ()).throw(AssertionError("IP literal must not resolve")),
    )
    commands = []

    def fake_run(cmd, capture_output=True, text=True, timeout=None):
        commands.append(list(cmd))
        Path(cmd[cmd.index("-D") + 1]).write_text(
            "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n", encoding="utf-8"
        )
        Path(cmd[cmd.index("-o") + 1]).write_text("LITERAL-OK", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="200", stderr="")

    monkeypatch.setattr(smart3w_http.subprocess, "run", fake_run)
    out = tmp_path / "literal.txt"
    smart3w_http._fetch_with_curl("http://93.184.216.34/x", str(out), timeout=5)
    assert out.read_text(encoding="utf-8") == "LITERAL-OK"
    assert "--resolve" not in commands[0]
