"""直连出站固定：把 HTTP 连接固定到策略校验时解析出的 IP，消除 DNS rebinding 窗口。"""

from __future__ import annotations

import ipaddress
import time

import httpx


class OutboundPinningError(RuntimeError):
    """直连请求无法固定到策略校验时解析出的 IP，拒绝退回未固定的系统 DNS。"""


def _normalize_pin_host(host: str) -> str:
    """把 URL/httpx/httpcore 中的同一主机名归一成稳定映射键。

    去掉方括号、尾点与 IPv6 zone，IP 字面量统一为 compressed 形式，普通
    主机名转 IDNA ASCII 小写；这样 httpcore 的 origin.host 一定能命中映射。
    """
    value = (host or "").strip().strip("[]").lower()
    value = value.split("%", 1)[0].rstrip(".")
    if not value:
        return ""
    try:
        return ipaddress.ip_address(value).compressed
    except ValueError:
        pass
    try:
        return value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return value


def _canonical_ip_literal(value: str) -> str | None:
    """固定映射的值必须本身就是 IP 字面量，防止误把主机名交给系统再解析。"""
    try:
        return ipaddress.ip_address(str(value).strip()).compressed
    except ValueError:
        return None


class _PinnedBackend:
    """httpcore 直连网络后端：只允许连接本轮策略校验解析出的固定 IP。

    - 映射键是 httpcore 传来的原始 origin 主机名；映射值是同一次策略校验
      解析出的 IP 列表。未命中映射时直接抛 OutboundPinningError，绝不交给
      系统解析器重新解析主机名。
    - connect_tcp 只建立 TCP；HTTPS 由 httpcore 随后用原始 server_hostname
      （URL 主机名）调用 stream.start_tls()，Host 头也由 httpx 按原 URL 生成。
      因此固定连接 IP 不会改变 Host、TLS SNI 或证书主机名校验。
    - 多个已校验 IP 按解析顺序尝试，共享同一个 connect 超时预算。
    """

    def __init__(self, targets: dict[str, str | list[str] | tuple[str, ...]]) -> None:
        normalized: dict[str, tuple[str, ...]] = {}
        for host, raw_ips in targets.items():
            key = _normalize_pin_host(host)
            ips = (raw_ips,) if isinstance(raw_ips, str) else tuple(raw_ips)
            values: list[str] = []
            for raw_ip in ips:
                ip = _canonical_ip_literal(raw_ip)
                if ip is None:
                    raise OutboundPinningError(f"固定目标必须是 IP 字面量: {host!r} -> {raw_ip!r}")
                if ip not in values:
                    values.append(ip)
            if not key or not values:
                raise OutboundPinningError(f"固定目标缺少主机名或有效 IP: {host!r}")
            normalized[key] = tuple(values)
        if not normalized:
            raise OutboundPinningError("固定目标为空，拒绝建立未固定的直连")
        self._targets = normalized

    def _targets_for(self, host: str) -> tuple[str, ...]:
        ips = self._targets.get(_normalize_pin_host(host))
        if not ips:
            raise OutboundPinningError(f"直连目标主机 {host!r} 没有本轮校验的固定 IP，拒绝连接")
        return ips

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        from httpcore._backends.sync import SyncBackend
        from httpcore._exceptions import ConnectError, ConnectTimeout

        targets = self._targets_for(host)
        backend = SyncBackend()
        budget = None if timeout is None else max(0.0, float(timeout))
        deadline = None if budget is None else time.monotonic() + budget
        last_error: Exception | None = None
        for index, ip in enumerate(targets):
            attempt_timeout = budget
            if deadline is not None:
                attempt_timeout = max(0.0, deadline - time.monotonic())
                if index and attempt_timeout <= 0:
                    break
            try:
                # 只传 IP 字面量给 socket 层：即使 create_connection 内部调用
                # getaddrinfo，也只是数字地址转换，不会再次解析原主机名。
                return backend.connect_tcp(
                    ip,
                    port,
                    timeout=attempt_timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (ConnectError, ConnectTimeout) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise OutboundPinningError(f"直连目标主机 {host!r} 没有可尝试的固定 IP")

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise OutboundPinningError("固定目标直连不允许改用 Unix socket")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _build_pinned_transport(host: str, resolved_ips: tuple[str, ...], *, verify: bool):
    """构造只服务本次直连请求的 httpx transport，把 TCP 目标固定到已校验 IP。

    httpx 0.28 的 HTTPTransport 没有公开的 network_backend 注入参数，因此先在
    新建的空连接池上确认私有属性存在，再替换其网络后端（此时尚无任何连接）。
    若未来 httpx/httpcore 内部结构变化导致无法确认，立即关闭 transport 并抛
    OutboundPinningError，绝不静默退回未固定的系统 DNS 直连。
    """
    transport = httpx.HTTPTransport(verify=verify, trust_env=False)
    pool = getattr(transport, "_pool", None)
    if pool is None or not hasattr(pool, "_network_backend"):
        transport.close()
        raise OutboundPinningError(
            "当前 httpx/httpcore 版本不支持固定直连地址（连接池缺少网络后端），拒绝退回未固定的系统 DNS 连接"
        )
    try:
        backend = _PinnedBackend({host: resolved_ips})
    except Exception:
        transport.close()
        raise
    pool._network_backend = backend
    return transport
