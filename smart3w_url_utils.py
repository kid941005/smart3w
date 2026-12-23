"""Smart3W 公共 URL 工具：规范化、追踪参数过滤与 SSRF 检查。

仅依赖标准库，便于单元测试；被 MCP 层（smart3w_fetch_utils / mcp_server）与
子进程脚本（scripts/smart3w_utils.py）共同引用，避免 URL 逻辑重复实现。
"""

from __future__ import annotations

import ipaddress
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple

TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "ref", "spm", "from",
})

# 内网 / 保留 / 特殊用途地址段（SSRF 防护用）。
# 参考 modelcontextprotocol/servers/src/fetch 的地址分类，并补充 NAT64 本地前缀、
# IPv4-compatible IPv6 与 IANA 公共例外，避免漏拦或误拦。
PRIVATE_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    # IPv4-compatible IPv6（RFC 4291 2.5.5.1）：包含 :: 与 ::1，且不能路由。
    ipaddress.ip_network("::/96"),
    # NAT64 本地使用前缀（RFC 8215），不是公网 NAT64。
    ipaddress.ip_network("64:ff9b:1::/48"),
    # 2001::/23 覆盖 Teredo、benchmarking、ORCHID 等特殊用途段。
    ipaddress.ip_network("2001::/23"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("2002::/16"),         # 6to4
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fec0::/10"),         # 已废弃的 site-local
    ipaddress.ip_network("ff00::/8"),
)

# 上述特殊段中仍然全球可达的例外（与 CPython ipaddress 的公开例外一致）。
PUBLIC_EXCEPTIONS = (
    ipaddress.ip_network("192.0.0.9/32"),
    ipaddress.ip_network("192.0.0.10/32"),
    ipaddress.ip_network("2001:1::1/128"),
    ipaddress.ip_network("2001:1::2/128"),
    ipaddress.ip_network("2001:3::/32"),
    ipaddress.ip_network("2001:4:112::/48"),
    ipaddress.ip_network("2001:20::/28"),
    ipaddress.ip_network("2001:30::/28"),
)

# RFC 6052 的 well-known NAT64 前缀：按低 32 位嵌入的 IPv4 判断。
NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", ""})

# 可选的主机白名单：逗号分隔，支持精确主机、IP 与 *.example.com。
ALLOWED_HOSTS_ENV = "SMART3W_ALLOWED_HOSTS"
PROXY_URL_ENV = "SMART3W_PROXY_URL"
TRUST_PROXY_DNS_ENV = "SMART3W_TRUST_PROXY_DNS"
_PROXY_ENV_KEYS = (
    "SMART3W_PROXY_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


def _normalize_allowed_host(entry: str) -> str | None:
    """规范化一条白名单条目；非法条目返回 None（配置错误不应阻断全部抓取）。"""
    value = (entry or "").strip().rstrip(".").lower()
    if not value:
        return None
    wildcard = value.startswith("*.")
    name = value[2:] if wildcard else value
    if not name or any(ch in name for ch in "*/\\:@[]?#% ") or ".." in name:
        return None
    try:
        return ipaddress.ip_address(name.strip("[]")).compressed
    except ValueError:
        pass
    return f"*.{name}" if wildcard else name


def get_allowed_hosts() -> tuple[str, ...]:
    """读取 SMART3W_ALLOWED_HOSTS（每次调用读取，便于运行期修改）。"""
    raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
    entries: list[str] = []
    for part in raw.split(","):
        normalized = _normalize_allowed_host(part)
        if normalized and normalized not in entries:
            entries.append(normalized)
    return tuple(entries)


def host_is_allowed(host: str, allowed_hosts: tuple[str, ...]) -> bool:
    """判断 host 是否命中白名单；通配符只匹配子域名，不匹配裸域名。"""
    value = (host or "").strip().strip("[]").rstrip(".").lower()
    try:
        value = ipaddress.ip_address(value).compressed
    except ValueError:
        pass
    for entry in allowed_hosts:
        if entry.startswith("*."):
            if value.endswith(entry[1:]) and value != entry[2:]:
                return True
        elif value == entry:
            return True
    return False


def allowed_hosts_error(url: str) -> str | None:
    """检查 URL 是否在可选的 SMART3W_ALLOWED_HOSTS 白名单内。"""
    allowed = get_allowed_hosts()
    if not allowed:
        return None
    if not isinstance(url, str):
        return "URL 格式无效"
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        host = (parsed.hostname or "").strip().strip("[]").rstrip(".")
    except ValueError:
        return "URL 格式无效"
    if not host:
        return "URL 缺少主机名"
    if not host_is_allowed(host, allowed):
        return f"目标主机不在 {ALLOWED_HOSTS_ENV} 白名单中: {host}"
    return None


def env_flag(name: str, default: bool = False) -> bool:
    """读取布尔型环境变量；未设置或值无法识别时返回 default。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    return default


def proxy_url() -> str:
    """读取显式出口代理地址；空字符串表示未配置。"""
    return (os.environ.get(PROXY_URL_ENV) or "").strip()


def proxy_configured() -> bool:
    """任一标准代理变量已配置时返回 True（用于 DNS 失败的 fail-closed 判断）。"""
    return any((os.environ.get(name) or "").strip() for name in _PROXY_ENV_KEYS)


def _normalize_proxy_url(value: str) -> str:
    """把 socks:// 与 socks5h:// 规范化为 httpx 可识别的 socks5://。"""
    lower = value.lower()
    if lower.startswith("socks5h://"):
        return "socks5://" + value[len("socks5h://"):]
    if lower.startswith("socks://"):
        return "socks5://" + value[len("socks://"):]
    return value


def explicit_proxy_url() -> str | None:
    """返回规范化的显式 SMART3W_PROXY_URL；未配置时返回 None。"""
    return _normalize_proxy_url(proxy_url()) or None


def proxy_for_url(url: str) -> str | None:
    """按目标地址选择代理：显式 SMART3W_PROXY_URL 优先，其次标准环境变量。

    命中 NO_PROXY（含方括号 IPv6）时返回 None，由调用方直连。标准代理变量
    仅在显式变量未配置时回退，便于非 Docker 环境沿用系统约定。
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        scheme = parsed.scheme.lower()
    except ValueError:
        host = ""
        scheme = ""
    if host and host_bypasses_proxy(host):
        return None
    explicit = explicit_proxy_url()
    if explicit:
        return explicit
    keys = (
        ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")
        if scheme == "https"
        else ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    )
    for key in keys:
        raw = (os.environ.get(key) or "").strip()
        if raw:
            return _normalize_proxy_url(raw)
    return None


class _ExplicitProxyHandler(urllib.request.ProxyHandler):
    """显式 SMART3W_PROXY_URL 的 urllib 处理器，按统一 NO_PROXY 规则直连。"""

    def proxy_open(self, req, proxy, type):
        if req.host and host_bypasses_proxy(req.host):
            return None
        return super().proxy_open(req, proxy, type)


def urllib_explicit_proxy_handler() -> urllib.request.ProxyHandler | None:
    """显式代理配置时返回专用处理器；未配置返回 None，保留 urllib 默认行为。"""
    explicit = explicit_proxy_url()
    if not explicit:
        return None
    return _ExplicitProxyHandler({"http": explicit, "https": explicit})


def trust_proxy_dns() -> bool:
    """是否信任代理侧解析目标域名。

    只有显式设置 SMART3W_PROXY_URL 且 SMART3W_TRUST_PROXY_DNS=1 才生效；
    这是安全边界转移，代理本身必须实施出口白名单。
    """
    return bool(proxy_url()) and env_flag(TRUST_PROXY_DNS_ENV, False)


def _no_proxy_entries() -> tuple[str, ...]:
    raw = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    entries = []
    for part in raw.split(","):
        item = part.strip().lower().rstrip(".")
        # NO_PROXY 中 IPv6 常写成 [::1]，去掉方括号后才能与 hostname 比较
        if item.startswith("[") and item.endswith("]"):
            item = item[1:-1]
        if item:
            entries.append(item)
    return tuple(entries)


def host_bypasses_proxy(host: str) -> bool:
    """目标 host 是否命中 NO_PROXY（命中时不应跳过本地 SSRF 检查）。"""
    value = (host or "").strip().strip("[]").rstrip(".").lower()
    for entry in _no_proxy_entries():
        if entry == "*":
            return True
        if entry.startswith("*."):
            entry = entry[1:]
        if entry.startswith("."):
            if value.endswith(entry) and value != entry[1:]:
                return True
        elif value == entry:
            return True
    return False


def _is_local_hostname(host: str) -> bool:
    value = (host or "").strip().rstrip(".").lower()
    return value in {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"} or value.endswith(
        ".localhost"
    )


def is_private_ip(ip: str) -> bool:
    """判断 IP 是否不属于全球可达的公网地址。

    IPv6 地址会先剥离 zone id（如 fe80::1%eth0）；IPv4-mapped IPv6
    （::ffff:127.0.0.1）与 well-known NAT64（64:ff9b::/96）按其嵌入的
    IPv4 地址递归判断；其余特殊用途段与 IANA 公共例外参考官方 fetch 实现。
    """
    try:
        addr = ipaddress.ip_address((ip or "").split("%", 1)[0])
    except ValueError:
        return True  # 无法解析为合法 IP 时按不安全处理
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return is_private_ip(str(mapped))
        if addr in NAT64_WELL_KNOWN:
            embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
            return is_private_ip(str(embedded))
    if any(addr in net for net in PUBLIC_EXCEPTIONS):
        return False
    if any(addr in net for net in PRIVATE_NETWORKS):
        return True
    return not (addr.is_global and not addr.is_multicast)


def resolve_target_ips(host: str) -> list[str]:
    """解析主机名到 IP 列表；解析失败或超时返回空列表。"""
    try:
        timeout = max(0.1, float(os.environ.get("SMART3W_DNS_TIMEOUT", "5")))
    except (TypeError, ValueError):
        timeout = 5.0
    result: list[list[str]] = []

    def _resolve() -> None:
        try:
            infos = socket.getaddrinfo(host, None)
        except Exception:
            result.append([])
            return
        ips: list[str] = []
        for info in infos:
            ip = str(info[4][0]).split("%", 1)[0]
            if ip not in ips:
                ips.append(ip)
        result.append(ips)

    # getaddrinfo 没有超时参数；放进 daemon 线程等待，避免单次抓取被 DNS 卡死
    import threading

    thread = threading.Thread(target=_resolve, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive() or not result:
        return []
    return result[0]


class UrlPolicyResult(NamedTuple):
    """一次 URL 策略校验的结果。

    error: 拒绝原因；None 表示放行。
    host: 归一化后的目标主机（已去方括号/尾点/zone），供直连固定映射。
    resolved_ips: 同一次策略校验中实际解析并核验过的目标 IP；直连请求只能
        连接这些地址。放行但无法给出地址时为空（例如未解析放行、代理信任
        DNS、ALLOW_PRIVATE_IPS 下解析失败），此时调用方不得自行重新解析。
    """

    error: str | None
    host: str = ""
    resolved_ips: tuple[str, ...] = ()


def _resolve_target_for_pinning(url: str) -> tuple[str, tuple[str, ...]]:
    """为 ALLOW_PRIVATE_IPS 放行分支收集本轮目标（不参与 SSRF 判定）。"""
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        host = (parsed.hostname or "").strip().strip("[]")
    except ValueError:
        return "", ()
    host = host.split("%", 1)[0].rstrip(".")
    if not host:
        return "", ()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host, tuple(resolve_target_ips(host))
    return host, (host,)


def _ssrf_check(url: str, *, capture_targets: bool = False) -> UrlPolicyResult:
    """SSRF 校验核心；capture_targets=True 时返回同一次解析得到的目标地址。"""
    allow_error = allowed_hosts_error(url)
    if allow_error:
        return UrlPolicyResult(allow_error)
    if env_flag("SMART3W_ALLOW_PRIVATE_IPS", False):
        if not capture_targets:
            return UrlPolicyResult(None)
        host, ips = _resolve_target_for_pinning(url)
        return UrlPolicyResult(None, host, ips)
    raw = (url or "").strip()
    if not raw or any(ord(ch) < 0x20 for ch in raw):
        return UrlPolicyResult("URL 格式无效")
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").strip().strip("[]")
    except ValueError:
        return UrlPolicyResult("URL 格式无效")
    if not host:
        return UrlPolicyResult("URL 缺少主机名")
    host = host.split("%", 1)[0].rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        return UrlPolicyResult("URL 主机名包含非法字符")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if trust_proxy_dns() and not host_bypasses_proxy(host):
            if _is_local_hostname(host):
                return UrlPolicyResult("禁止访问本地主机名", host)
            return UrlPolicyResult(None, host)  # 由可信代理解析目标域名
        ips = tuple(resolve_target_ips(host))
        if not ips:
            # 显式白名单是运维已知目标，DNS 失败时保持原有放行语义。
            allowed = get_allowed_hosts()
            if allowed and host_is_allowed(host, allowed):
                return UrlPolicyResult(None, host)
            # 代理模式下不能把本地 DNS 失败当成公网目标放行：代理可能自行解析
            # 到内网地址，形成 SSRF 绕过。
            if proxy_configured() and not host_bypasses_proxy(host):
                return UrlPolicyResult("目标域名本地解析失败，代理模式下拒绝放行", host)
            # 直连模式同样默认拒绝（fail-closed）：解析失败可能被后续连接流程
            # 用不同的解析结果利用。显式设置 SMART3W_ALLOW_UNRESOLVED=1 才放行。
            if env_flag("SMART3W_ALLOW_UNRESOLVED", False):
                return UrlPolicyResult(None, host)
            return UrlPolicyResult(
                "目标域名本地解析失败，已拒绝放行（可设置 SMART3W_ALLOW_UNRESOLVED=1 放行）",
                host,
            )
        blocked = [ip for ip in ips if is_private_ip(ip)]
        if blocked:
            return UrlPolicyResult(
                f"目标主机解析到内网/保留地址，已拦截: {', '.join(blocked)}", host
            )
        return UrlPolicyResult(None, host, tuple(ips))
    if is_private_ip(host):
        return UrlPolicyResult(f"目标 IP 属于内网/保留地址，已拦截: {host}", host)
    return UrlPolicyResult(None, host, (host,))


def ssrf_blocked(url: str) -> str | None:
    """SSRF 检查：目标指向内网/保留地址时返回错误信息，否则返回 None。

    SMART3W_ALLOW_PRIVATE_IPS=1 可关闭（仅建议在内网可信环境使用）。
    SMART3W_ALLOWED_HOSTS 非空时，还会先做主机白名单校验。
    SMART3W_TRUST_PROXY_DNS=1 且配置 SMART3W_PROXY_URL 时，对未被
    NO_PROXY 命中的主机名跳过本地 DNS 检查，交由可信代理解析；直接 IP
    字面量与 localhost 仍会拦截。代理必须自行实施出口白名单。
    注意：本函数只做校验，不负责建立连接。需要消除“校验解析 → 实际连接”
    之间 DNS rebinding 窗口的调用方（如 smart3w_http 的直连请求）应改用
    url_policy_result() 取得同一轮解析的 resolved_ips 并固定连接地址；
    代理、curl、urllib 等其它路径仍应叠加出站网络策略。
    """
    return _ssrf_check(url).error


def url_shape_error(url: str, max_length: int = 8192) -> str | None:
    """只校验 URL 形状（长度/控制字符/scheme/userinfo/端口），不做 DNS/SSRF。

    单独拆出来是为了让调用方在按 origin 缓存 SSRF 结果时，仍然逐 URL
    执行形状校验，避免同一 origin 的后续 URL 绕过长度或控制字符检查。
    """
    if not isinstance(url, str):
        return "URL 必须是字符串"
    raw = url.strip()
    if not raw or len(raw) > max_length:
        return f"URL 不能为空且长度不能超过 {max_length}"
    if any(ord(ch) < 0x20 for ch in raw):
        return "URL 包含非法控制字符"
    try:
        parsed = urllib.parse.urlsplit(raw)
        _ = parsed.port  # 触发非法端口校验
    except ValueError as exc:
        return f"URL 格式无效: {exc}"
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return "仅支持 http/https URL"
    if parsed.username or parsed.password:
        return "URL 不允许包含用户名/密码"
    return None


def url_policy_error(url: str, max_length: int = 8192) -> str | None:
    """统一 URL 形状 + 主机白名单 + SSRF 校验；MCP 与 HTTP 抓取器共用。"""
    shape_error = url_shape_error(url, max_length=max_length)
    if shape_error:
        return shape_error
    return _ssrf_check(url).error


def url_policy_result(url: str, max_length: int = 8192) -> UrlPolicyResult:
    """与 url_policy_error 同规则的校验，并返回本轮策略解析出的目标快照。

    仅 url_shape_error 与 _ssrf_check 通过后，resolved_ips 才可能是非空；
    它来自本次校验调用 resolve_target_ips 的结果，调用方应直接把 TCP
    连接固定到这些地址，而不是再次解析主机名。放行但 resolved_ips 为空
    （代理信任 DNS、白名单/ALLOW_UNRESOLVED 放行、允许私网时解析失败等）
    表示“策略放行但无法固定”，直连固定模式必须 fail-closed，不得退回
    系统 DNS 解析后直接连接。
    """
    shape_error = url_shape_error(url, max_length=max_length)
    if shape_error:
        return UrlPolicyResult(shape_error)
    return _ssrf_check(url, capture_targets=True)


class PolicyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """在 urllib 跟随重定向前校验下一跳，避免先请求内网再拦截。

    供 robots.txt、sitemap 等所有基于 urllib 的抓取路径复用，确保
    重定向目标同样经过 scheme/userinfo/端口/SSRF 策略校验。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        blocked = url_policy_error(newurl)
        if blocked:
            raise urllib.error.HTTPError(
                newurl, 403, f"重定向目标被拦截: {blocked}", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def normalize_url(url: str) -> str:
    """URL 规范化：小写 scheme/host、去默认端口与 fragment、去追踪参数并排序 query。

    同时丢弃 URL 中的 userinfo（user:pass@host），避免凭据进入缓存键或日志；
    对 IPv6 主机名保留方括号，保证输出仍是合法 URL。
    """
    if not isinstance(url, str):
        return ""
    raw = url.strip()
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw
    scheme = parsed.scheme.lower()
    try:
        host = (parsed.hostname or "").lower()
    except ValueError:
        return raw
    if scheme not in ("http", "https") or not host:
        return raw
    try:
        port = parsed.port
    except ValueError:
        return raw  # 端口非法时不尝试“修复”，保持原样交由调用方报错
    if port is not None and (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        port = None
    host_part = f"[{host}]" if ":" in host else host
    netloc = host_part if port is None else f"{host_part}:{port}"
    query = urllib.parse.urlencode(sorted(
        (k, v) for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ))
    return urllib.parse.urlunsplit((scheme, netloc, parsed.path or "/", query, ""))
