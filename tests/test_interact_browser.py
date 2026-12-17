"""Playwright 真实浏览器集成测试。

没有可用的 Chrome/Chromium 时自动跳过；需要走本地 HTTP 服务，因此只在
设置 SMART3W_ALLOW_PRIVATE_IPS=1 的用例中放行 127.0.0.1。
"""

import base64
import contextlib
import hashlib
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("playwright.sync_api")

import smart3w_interact as interact
from smart3w_interact import InteractionError, find_chrome, run_interaction


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        body = b"""<!doctype html><html><head><title>Demo</title></head><body>
        <form action="/done" method="get">
          <input id="name" name="q" />
          <button id="go" type="submit">Go</button>
        </form></body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静默测试日志
        return


@pytest.fixture()
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def _require_chrome():
    if not find_chrome():
        pytest.skip("本机没有 Chrome，跳过真实浏览器集成测试")


def test_browser_blocks_private_target_by_default(local_server, monkeypatch):
    _require_chrome()
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    with pytest.raises(InteractionError) as exc:
        run_interaction(local_server, timeout=10, wait_ms=0)
    assert exc.value.code == "SSRF_BLOCKED"


def test_browser_click_fill_and_navigate(local_server, monkeypatch):
    _require_chrome()
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    result = run_interaction(
        local_server,
        actions=[
            {"type": "fill", "selector": "#name", "value": "abc"},
            {"type": "click", "selector": "#go"},
            {"type": "wait_for_load"},
        ],
        timeout=15,
        wait_ms=100,
        content_format="text",
    )
    assert result["title"] == "Demo"
    assert result["final_url"].startswith(local_server + "done")
    assert "q=abc" in result["final_url"]
    assert result["action_count"] == 3


class _WebSocketEchoServer:
    """极简 RFC6455 服务端：握手后发一帧 text，用于验证浏览器的 WS 路由守卫。"""

    def __init__(self):
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(5)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        self._stop = threading.Event()
        self._workers: list[threading.Thread] = []
        self.connections = 0
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self._thread.start()

    def close(self):
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(timeout=5)
        for worker in self._workers:
            worker.join(timeout=2)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            worker = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            self._workers.append(worker)
            worker.start()

    def _recv_exact(self, conn, count):
        data = b""
        while len(data) < count:
            if self._stop.is_set():
                return None
            try:
                chunk = conn.recv(count - len(data))
            except socket.timeout:
                continue
            if not chunk:
                return None
            data += chunk
        return data

    def _handle(self, conn):
        conn.settimeout(0.2)
        try:
            data = b""
            while b"\r\n\r\n" not in data and not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                data += chunk
            if b"\r\n\r\n" not in data:
                return
            key = ""
            for line in data.decode("latin-1").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
                    break
            if not key:
                return
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            payload = b"open"
            conn.sendall(bytes((0x81, len(payload))) + payload)
            while not self._stop.is_set():
                header = self._recv_exact(conn, 2)
                if header is None:
                    break
                opcode = header[0] & 0x0F
                masked = header[1] & 0x80
                length = header[1] & 0x7F
                if length == 126:
                    ext = self._recv_exact(conn, 2)
                    if ext is None:
                        break
                    length = struct.unpack("!H", ext)[0]
                elif length == 127:
                    ext = self._recv_exact(conn, 8)
                    if ext is None:
                        break
                    length = struct.unpack("!Q", ext)[0]
                mask = self._recv_exact(conn, 4) if masked else b""
                if mask is None:
                    break
                body = self._recv_exact(conn, length) if length else b""
                if body is None:
                    break
                if masked:
                    body = bytes(byte ^ mask[i % 4] for i, byte in enumerate(body))
                if opcode == 0x8:
                    try:
                        conn.sendall(b"\x88\x00")
                    except OSError:
                        pass
                    break
                if opcode == 0x9 and len(body) < 126:
                    conn.sendall(bytes((0x8A, len(body))) + body)
        except OSError:
            pass
        finally:
            conn.close()


@pytest.fixture()
def ws_echo_server():
    server = _WebSocketEchoServer()
    server.start()
    try:
        yield server
    finally:
        server.close()


@contextlib.contextmanager
def _html_page(html: str):
    body = html.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _websocket_page(ws_url: str) -> str:
    return f"""<!doctype html><html><head><title>WS</title></head><body>
<div id="state">state:connecting</div>
<script>
  const state = document.getElementById('state');
  const ws = new WebSocket({ws_url!r});
  ws.addEventListener('open', () => {{ state.textContent = 'state:open'; }});
  ws.addEventListener('close', (event) => {{ state.textContent = 'state:closed-' + event.code; }});
</script></body></html>"""


def test_browser_websocket_guard_allows_and_closes_blocked(ws_echo_server, monkeypatch):
    _require_chrome()
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    original_policy = interact.url_policy_error

    def fake_policy(url):
        if "/blocked" in url:
            return "blocked by test policy"
        return original_policy(url)

    monkeypatch.setattr(interact, "url_policy_error", fake_policy)
    port = ws_echo_server.port

    with _html_page(_websocket_page(f"ws://127.0.0.1:{port}/blocked")) as blocked_page:
        started = time.monotonic()
        blocked = run_interaction(blocked_page, timeout=3, wait_ms=500, content_format="text")
        elapsed = time.monotonic() - started
    assert "state:closed-1008" in blocked["content"], blocked["content"]
    assert elapsed < 4.0
    assert blocked["blocked_requests"]
    assert ws_echo_server.connections == 0

    with _html_page(_websocket_page(f"ws://127.0.0.1:{port}/echo")) as allowed_page:
        allowed = run_interaction(allowed_page, timeout=5, wait_ms=500, content_format="text")
    assert "state:open" in allowed["content"], allowed["content"]
    assert ws_echo_server.connections >= 1
    assert not allowed.get("blocked_requests")


def test_browser_long_wait_is_cut_at_external_deadline(local_server, monkeypatch):
    _require_chrome()
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    started = time.monotonic()
    with pytest.raises(InteractionError) as exc:
        run_interaction(
            local_server,
            actions=[{"type": "wait", "ms": 10_000}],
            timeout=20,
            wait_ms=0,
            content_format="text",
            deadline=time.monotonic() + 1.0,
        )
    elapsed = time.monotonic() - started
    assert exc.value.code == "INTERACTION_TIMEOUT"
    assert elapsed < 5.0
