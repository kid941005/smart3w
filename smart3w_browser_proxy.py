"""浏览器出站策略代理：把浏览器的 DNS 解析与连接统一收口到本地策略层。

Chrome/Chromium 会自行解析域名，Playwright 的 page/context.route 只能看到
URL 字符串，无法阻止“策略校验解析到公网、浏览器随后重解析到内网”的
DNS rebinding。浏览器只被配置使用本模块启动的 127.0.0.1 随机端口 HTTP
代理：每个 CONNECT / 明文 HTTP 请求都调用 url_policy_result 校验，并只
连接到该次校验返回的 resolved_ips，不再让浏览器或系统重新解析目标域名。
"""

from __future__ import annotations

import base64
import ipaddress
import socket
import socketserver
import ssl
import struct
import threading
import urllib.parse
from typing import Callable

from smart3w_url_utils import env_flag, explicit_proxy_url, trust_proxy_dns, url_policy_result

_MAX_HEADER_BYTES = 64 * 1024
_CONNECT_TIMEOUT = 10.0
_HEADER_TIMEOUT = 15.0
_IO_TIMEOUT = 30.0


class BrowserProxyError(Exception):
    """本地策略代理无法建立到目标或上游代理的连接。"""


def _authority(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _split_authority(authority: str, default_port: int) -> tuple[str, int] | None:
    raw = (authority or "").strip()
    if not raw or "/" in raw or "@" in raw:
        return None
    try:
        parsed = urllib.parse.urlsplit(f"http://{raw}/")
        host = parsed.hostname
        port = parsed.port or default_port
    except ValueError:
        return None
    if not host:
        return None
    return host, int(port)


def _recv_until_headers(sock: socket.socket) -> tuple[bytes, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(8192)
        if not chunk:
            break
        data += chunk
        if len(data) > _MAX_HEADER_BYTES:
            raise BrowserProxyError("HTTP 请求头超过上限")
    head, sep, rest = data.partition(b"\r\n\r\n")
    if not sep:
        raise BrowserProxyError("HTTP 请求头不完整")
    return head, rest


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise BrowserProxyError("上游代理提前关闭连接")
        data += chunk
    return data


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _relay(client: socket.socket, upstream: socket.socket, initial: bytes = b"") -> None:
    """双向转发直到任一端关闭；关闭时同时唤醒另一方向，避免线程悬挂。"""
    stop = threading.Event()
    if initial:
        try:
            upstream.sendall(initial)
        except OSError:
            _close_socket(upstream)
            _close_socket(client)
            return

    def pipe(src: socket.socket, dst: socket.socket) -> None:
        try:
            while not stop.is_set():
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            if not stop.is_set():
                stop.set()
                _close_socket(src)
                _close_socket(dst)

    worker = threading.Thread(target=pipe, args=(client, upstream), daemon=True)
    worker.start()
    pipe(upstream, client)
    stop.set()
    _close_socket(upstream)
    _close_socket(client)
    worker.join(timeout=1.0)


def _parse_upstream(upstream: str) -> tuple[str, str, int, str | None, str | None]:
    raw = (upstream or "").strip()
    if not raw:
        raise BrowserProxyError("上游代理地址为空")
    parsed = urllib.parse.urlsplit(raw if "://" in raw else f"http://{raw}")
    scheme = parsed.scheme.lower()
    if scheme in {"socks", "socks5h"}:
        scheme = "socks5"
    if scheme not in {"http", "https", "socks5"}:
        raise BrowserProxyError(f"不支持的上游代理协议: {scheme}")
    if not parsed.hostname:
        raise BrowserProxyError("上游代理地址缺少主机名")
    port = parsed.port or (1080 if scheme == "socks5" else (443 if scheme == "https" else 8080))
    username = urllib.parse.unquote(parsed.username) if parsed.username else None
    password = urllib.parse.unquote(parsed.password) if parsed.password else None
    return scheme, parsed.hostname, int(port), username, password


def _socks5_connect(
    proxy_sock: socket.socket,
    host: str,
    port: int,
    resolved_ips: tuple[str, ...],
    username: str | None,
    password: str | None,
) -> None:
    methods = b"\x00\x02" if username else b"\x00"
    proxy_sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
    version, method = _recv_exact(proxy_sock, 2)
    if version != 5 or method == 0xFF:
        raise BrowserProxyError("SOCKS5 代理不接受认证方式")
    if method == 2:
        if not username:
            raise BrowserProxyError("SOCKS5 代理要求用户名密码认证")
        user = username.encode("utf-8")
        pwd = (password or "").encode("utf-8")
        proxy_sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
        if _recv_exact(proxy_sock, 2)[1] != 0:
            raise BrowserProxyError("SOCKS5 代理认证失败")
    target = resolved_ips[0] if resolved_ips else host
    try:
        ip = ipaddress.ip_address(target)
    except ValueError:
        encoded = host.encode("idna")
        addr = b"\x03" + bytes([len(encoded)]) + encoded
    else:
        addr = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
    proxy_sock.sendall(b"\x05\x01\x00" + addr + struct.pack("!H", port))
    head = _recv_exact(proxy_sock, 4)
    if head[0] != 5 or head[1] != 0:
        raise BrowserProxyError(f"SOCKS5 代理连接目标失败: 0x{head[1]:02x}")
    atyp = head[3]
    if atyp == 1:
        _recv_exact(proxy_sock, 4)
    elif atyp == 4:
        _recv_exact(proxy_sock, 16)
    elif atyp == 3:
        _recv_exact(proxy_sock, _recv_exact(proxy_sock, 1)[0])
    else:
        raise BrowserProxyError("SOCKS5 代理返回未知地址类型")
    _recv_exact(proxy_sock, 2)


def _http_proxy_tunnel(
    proxy_sock: socket.socket,
    host: str,
    port: int,
    resolved_ips: tuple[str, ...],
    username: str | None = None,
    password: str | None = None,
) -> None:
    # 上游 HTTP 代理：优先 CONNECT 到本轮已校验的固定 IP，避免上游重解析。
    authority = _authority(resolved_ips[0] if resolved_ips else host, port)
    headers = [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}", "Proxy-Connection: keep-alive"]
    if username is not None:
        token = base64.b64encode(f"{username}:{password or ''}".encode("utf-8")).decode("ascii")
        headers.append(f"Proxy-Authorization: Basic {token}")
    request = ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1", "strict")
    proxy_sock.sendall(request)
    head, _rest = _recv_until_headers(proxy_sock)
    first = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    parts = first.split()
    if len(parts) < 2 or parts[1] != "200":
        raise BrowserProxyError(f"上游代理 CONNECT 失败: {first}")


class _ThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class BrowserPolicyProxy:
    """127.0.0.1 随机端口上的策略强制代理；可作上下文管理器使用。"""

    def __init__(
        self,
        *,
        upstream_proxy: str | None = None,
        on_block: Callable[[str], None] | None = None,
    ) -> None:
        self._upstream_raw = upstream_proxy if upstream_proxy is not None else (explicit_proxy_url() or "")
        self._on_block = on_block
        self.denied: list[str] = []
        self._lock = threading.Lock()
        self._server: _ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "BrowserPolicyProxy":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def start(self) -> None:
        if self._server is not None:
            return
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                try:
                    proxy._handle_client(self.request)
                except (OSError, BrowserProxyError):
                    pass

        server = _ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001 - 关闭阶段尽力清理
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def _deny(self, reason: str) -> None:
        with self._lock:
            if len(self.denied) < 20:
                self.denied.append(reason)
        if self._on_block is not None:
            try:
                self._on_block(reason)
            except Exception:  # noqa: BLE001
                pass

    def _send_status(self, client: socket.socket, code: int, reason: str) -> None:
        try:
            client.sendall(
                f"HTTP/1.1 {code} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")
            )
        except OSError:
            pass

    def _open_socket(self, host: str, port: int, resolved_ips: tuple[str, ...]) -> socket.socket:
        """建立到目标的连接；上游代理存在时把校验后的目标交给上游。"""
        upstream = self._upstream_raw.strip()
        if not upstream:
            if not resolved_ips:
                raise BrowserProxyError("策略未返回可固定连接的目标地址")
            return socket.create_connection((resolved_ips[0], port), timeout=_CONNECT_TIMEOUT)
        proxy_sock, scheme, username, password = self._connect_upstream(upstream)
        try:
            if scheme == "socks5":
                _socks5_connect(proxy_sock, host, port, resolved_ips, username, password)
            else:
                _http_proxy_tunnel(proxy_sock, host, port, resolved_ips, username, password)
            proxy_sock.settimeout(_IO_TIMEOUT)
            return proxy_sock
        except Exception:
            _close_socket(proxy_sock)
            raise

    def _connect_upstream(self, upstream: str) -> tuple[socket.socket, str, str | None, str | None]:
        """连接上游代理本身（https 上游完成 TLS），不发送目标请求。"""
        scheme, up_host, up_port, username, password = _parse_upstream(upstream)
        proxy_sock = socket.create_connection((up_host, up_port), timeout=_CONNECT_TIMEOUT)
        try:
            if scheme == "https":
                # 上游本身是 HTTPS 代理时先与上游完成 TLS，再发送 CONNECT。
                tls_context = ssl.create_default_context()
                if not env_flag("SMART3W_SSL_VERIFY", True):
                    tls_context.check_hostname = False
                    tls_context.verify_mode = ssl.CERT_NONE
                proxy_sock = tls_context.wrap_socket(proxy_sock, server_hostname=up_host)
            proxy_sock.settimeout(_HEADER_TIMEOUT)
            return proxy_sock, scheme, username, password
        except Exception:
            _close_socket(proxy_sock)
            raise

    def _policy(self, url: str):
        try:
            return url_policy_result(url)
        except Exception as exc:  # noqa: BLE001 - 策略异常必须 fail-closed
            raise BrowserProxyError(f"URL 策略检查异常: {exc}") from exc

    def _handle_client(self, client: socket.socket) -> None:
        client.settimeout(_HEADER_TIMEOUT)
        try:
            head, rest = _recv_until_headers(client)
        except (OSError, BrowserProxyError):
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        lines = head.decode("latin-1", errors="replace").split("\r\n")
        if not lines:
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        parts = lines[0].split(" ")
        if len(parts) != 3:
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        method, target, version = parts
        if method.upper() == "CONNECT":
            self._handle_connect(client, target, rest)
        else:
            self._handle_http(client, method, target, version, lines[1:], rest)

    def _handle_connect(self, client: socket.socket, target: str, rest: bytes) -> None:
        parsed = _split_authority(target, 443)
        if parsed is None:
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        host, port = parsed
        policy_url = f"https://{_authority(host, port)}/"
        try:
            result = self._policy(policy_url)
        except BrowserProxyError as exc:
            self._deny(f"{host}:{port}: {exc}")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        if result.error:
            self._deny(f"{host}:{port}: {result.error}")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        if not result.resolved_ips and not (self._upstream_raw.strip() and trust_proxy_dns()):
            self._deny(f"{host}:{port}: 策略未返回可固定的目标地址")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        try:
            upstream = self._open_socket(host, port, result.resolved_ips)
        except (OSError, BrowserProxyError) as exc:
            if isinstance(exc, BrowserProxyError):
                self._deny(f"{host}:{port}: 连接失败: {exc}")
            self._send_status(client, 502, "Bad Gateway")
            _close_socket(client)
            return
        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        except OSError:
            _close_socket(upstream)
            _close_socket(client)
            return
        client.settimeout(_IO_TIMEOUT)
        upstream.settimeout(_IO_TIMEOUT)
        _relay(client, upstream, rest)

    def _handle_http(
        self,
        client: socket.socket,
        method: str,
        target: str,
        version: str,
        header_lines: list[str],
        rest: bytes,
    ) -> None:
        raw = target
        try:
            parsed = urllib.parse.urlsplit(raw)
        except ValueError:
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        scheme = parsed.scheme.lower()
        if scheme in {"ws", "wss"}:
            mapped_scheme = "https" if scheme == "wss" else "http"
            policy_target = mapped_scheme + raw[len(scheme) :]
        else:
            policy_target = raw
        try:
            parsed_policy = urllib.parse.urlsplit(policy_target)
            host = parsed_policy.hostname
            port = parsed_policy.port or (443 if parsed_policy.scheme == "https" else 80)
        except ValueError:
            host = None
            port = 80
        if not host or parsed_policy.scheme not in {"http", "https"} or not parsed_policy.netloc:
            self._send_status(client, 400, "Bad Request")
            _close_socket(client)
            return
        try:
            result = self._policy(policy_target)
        except BrowserProxyError as exc:
            self._deny(f"{host}:{port}: {exc}")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        if result.error:
            self._deny(f"{host}:{port}: {result.error}")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        if not result.resolved_ips and not (self._upstream_raw.strip() and trust_proxy_dns()):
            self._deny(f"{host}:{port}: 策略未返回可固定的目标地址")
            self._send_status(client, 403, "Forbidden")
            _close_socket(client)
            return
        # 明文 HTTP 经 http/https 上游代理时使用标准绝对形式转发（而不是 CONNECT
        # 到 80 端口）：不少代理默认只允许 CONNECT 443。请求目标使用已校验的
        # 固定 IP，Host 头保留原域名，避免上游代理重新解析域名。
        upstream_raw = self._upstream_raw.strip()
        forward_plain = False
        forward_username: str | None = None
        forward_password: str | None = None
        if upstream_raw and parsed_policy.scheme == "http":
            try:
                parsed_upstream = _parse_upstream(upstream_raw)
            except BrowserProxyError as exc:
                self._deny(f"{host}:{port}: 连接失败: {exc}")
                self._send_status(client, 502, "Bad Gateway")
                _close_socket(client)
                return
            if parsed_upstream[0] in {"http", "https"}:
                forward_plain = True
                forward_username, forward_password = parsed_upstream[3], parsed_upstream[4]
        try:
            if forward_plain:
                upstream, _scheme, _username, _secret = self._connect_upstream(upstream_raw)
                forward_username, forward_password = _username, _secret
            else:
                upstream = self._open_socket(host, int(port), result.resolved_ips)
        except (OSError, BrowserProxyError) as exc:
            if isinstance(exc, BrowserProxyError):
                self._deny(f"{host}:{port}: 连接失败: {exc}")
            self._send_status(client, 502, "Bad Gateway")
            _close_socket(client)
            return
        path = parsed_policy.path or "/"
        if parsed_policy.query:
            path += "?" + parsed_policy.query
        if forward_plain:
            pinned_host = result.resolved_ips[0] if result.resolved_ips else host
            request_target = f"http://{_authority(pinned_host, int(port))}{path}"
        else:
            request_target = path
        has_upgrade = any(line.lower().startswith("upgrade:") for line in header_lines)
        out_lines = [f"{method} {request_target} {version}"]
        for line in header_lines:
            lower = line.lower()
            if lower.startswith(("proxy-connection:", "proxy-authorization:", "connection:", "keep-alive:")):
                continue
            out_lines.append(line)
        if forward_plain and forward_username is not None:
            token = base64.b64encode(f"{forward_username}:{forward_password or ''}".encode("utf-8")).decode("ascii")
            out_lines.append(f"Proxy-Authorization: Basic {token}")
        if not has_upgrade:
            out_lines.append("Connection: close")
        else:
            out_lines.append("Connection: Upgrade")
        request_head = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1", errors="replace")
        try:
            upstream.sendall(request_head)
        except OSError:
            _close_socket(upstream)
            self._send_status(client, 502, "Bad Gateway")
            _close_socket(client)
            return
        client.settimeout(_IO_TIMEOUT)
        upstream.settimeout(_IO_TIMEOUT)
        _relay(client, upstream, rest)
