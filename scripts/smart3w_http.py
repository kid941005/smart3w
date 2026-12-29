#!/usr/bin/env python3
"""轻量 HTTP 抓取器：逐跳校验重定向、SSRF/robots，并优先接受 Markdown。

实现参考 modelcontextprotocol/servers/src/fetch 的核心语义：
- 每个 redirect hop 都做 URL 安全校验（SMART3W_ALLOWED_HOSTS + 私网 SSRF）
- 可选地在每个 hop 检查 robots.txt
- 请求头优先 Accept: text/markdown，站点支持时直接返回 Markdown
- 支持标准 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 环境变量
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

# 从 scripts/ 运行时也能 import 仓库根目录的公共模块
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import httpx
except ImportError:  # 延迟到实际抓取时再提示，--check-policy 仍可用
    httpx = None  # type: ignore[assignment]

from smart3w_pinned_transport import (  # noqa: E402
    OutboundPinningError,
    _build_pinned_transport,
)
from smart3w_pinned_transport import _canonical_ip_literal as _canonical_ip_literal  # noqa: E402, F401
from smart3w_pinned_transport import _normalize_pin_host as _normalize_pin_host  # noqa: E402, F401
from smart3w_pinned_transport import _PinnedBackend as _PinnedBackend  # noqa: E402, F401
from smart3w_url_utils import (  # noqa: E402
    env_flag,
    is_private_ip,
    proxy_for_url,
    resolve_target_ips,
    url_policy_error,
    url_policy_result,
)

try:
    from smart3w_fetch_utils import RobotsChecker  # noqa: E402
except ImportError:  # pragma: no cover - 极端环境缺少依赖时只关闭 robots 检查
    RobotsChecker = None  # type: ignore[assignment,misc]

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MARKDOWN_ACCEPT = "text/markdown, text/html;q=0.9, */*;q=0.8"
HTML_ACCEPT = "text/html, application/xhtml+xml, */*;q=0.8"


class BlockedURLError(RuntimeError):
    """URL 被 allowlist、SSRF 或 robots 规则拒绝。"""

    def __init__(self, message: str, *, reason: str = "policy") -> None:
        super().__init__(message)
        # 调用方不能靠错误文本猜分类（例如白名单拒绝信息中可能含 “robots” 字样）。
        self.reason = reason


class HTTPXUnavailable(RuntimeError):
    """运行环境未安装 httpx；fetch.sh 会回退到 curl。"""


class DownloadTooLarge(RuntimeError):
    """响应体超过下载上限，避免恶意大文件写满磁盘。"""


class HTTPNotModified(RuntimeError):
    """HTTP 304 Not Modified：沿用调用方已缓存正文，helper 不写输出文件。"""


DEFAULT_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024


def _max_download_bytes() -> int:
    """读取下载上限；非正整数回退 50MB。"""
    raw = os.environ.get("SMART3W_MAX_DOWNLOAD_BYTES")
    if raw is None:
        return DEFAULT_MAX_DOWNLOAD_BYTES
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_DOWNLOAD_BYTES
    return value if value > 0 else DEFAULT_MAX_DOWNLOAD_BYTES


def _url_policy_error(url: str) -> str | None:
    """兼容内部调用名；实际校验逻辑统一在 smart3w_url_utils。"""
    return url_policy_error(url)


def _proxy_for(url: str) -> str | None:
    """兼容内部调用名；显式代理优先与 NO_PROXY 规则统一在 smart3w_url_utils。"""
    return proxy_for_url(url)


def _pinned_ip_for(url: str) -> str | None:
    """返回应固定的目标 IP；代理模式、IP 字面量或关闭固定时返回 None。

    固定 DNS 结果可消除“策略校验解析到公网、实际连接又被重解析到内网”的
    rebinding 窗口。代价是多 IP 站点只尝试首个公网 IP。
    """
    if not env_flag("SMART3W_DNS_PIN", True):
        return None
    if _proxy_for(url):
        # 代理自行解析目标域名，本地固定没有意义
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").strip().strip("[]")
    except ValueError:
        return None
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    candidates = [ip for ip in resolve_target_ips(host) if not is_private_ip(ip)]
    return candidates[0] if candidates else None


def _write_effective(path: str | None, url: str) -> None:
    if not path:
        return
    try:
        Path(path).write_text(url.rstrip("\n") + "\n", encoding="utf-8")
    except OSError:
        # 侧车文件只是给上层复查用，写失败不影响正文抓取
        pass


def _clean_conditional_header(value: str | None, label: str) -> str:
    raw = value or ""
    if "\r" in raw or "\n" in raw:
        raise ValueError(f"{label} 条件请求头包含非法换行")
    return raw.strip()


def _retry_after_seconds(value: str | None) -> int:
    """把 Retry-After（秒数或 HTTP-date）归一为 0..300 秒；非法值返回 0。"""
    raw = (value or "").strip()
    if not raw:
        return 0
    if raw.isdigit():
        return min(int(raw), 300)
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return 0
    if moment is None:
        return 0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = int((moment - datetime.now(timezone.utc)).total_seconds())
    return max(0, min(seconds, 300))


def _write_http_meta(
    path: str | None,
    status: int,
    headers,
    final_url: str,
) -> None:
    """写终端响应元数据供上层缓存验证器/重试；失败不影响抓取正文。"""
    if not path:
        return
    try:
        meta = {
            "status": int(status),
            "final_url": final_url,
            "content_type": str(headers.get("content-type", "") or ""),
            "etag": str(headers.get("etag", "") or "").strip(),
            "last_modified": str(headers.get("last-modified", "") or "").strip(),
            "retry_after": _retry_after_seconds(str(headers.get("retry-after", "") or "")),
        }
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _write_body(output: str, chunks, max_bytes: int | None = None, deadline: float | None = None) -> None:
    """先写 .part 再原子替换，避免异常时留下被误判为成功的半截文件。"""
    part = output + ".part"
    try:
        with open(part, "wb") as fh:
            total = 0
            for chunk in chunks:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("读取响应体超过总超时")
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise DownloadTooLarge(f"响应体超过下载上限 {max_bytes} 字节")
                fh.write(chunk)
        os.replace(part, output)
    except Exception:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise


def _parse_curl_headers(path: str) -> dict[str, str]:
    """解析 curl -D 写出的响应头，只保留最后一组（跨重定向时）。"""
    headers: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="iso-8859-1", errors="replace")
    except OSError:
        return headers
    for line in text.splitlines():
        if not line.strip() or ":" not in line:
            continue
        name, value = line.split(":", 1)
        name = name.strip().lower()
        value = value.strip()
        if name:
            headers[name] = value
    return headers


def _fetch_with_curl(
    url: str,
    output: str | None = None,
    *,
    timeout: int = 15,
    user_agent: str = DEFAULT_USER_AGENT,
    max_redirects: int = 10,
    effective_url_path: str | None = None,
    respect_robots: bool = False,
    validate_only: bool = False,
    if_none_match: str = "",
    if_modified_since: str = "",
    http_meta_path: str | None = None,
    robots_checker: object | None = None,
    accept_html: bool | None = None,
) -> str:
    """curl 引擎：与 httpx 引擎共用同一套逐跳 URL 策略和 robots 检查。"""
    timeout = max(1, int(timeout))
    max_redirects = max(0, int(max_redirects))
    checker = (
        robots_checker
        if robots_checker is not None
        else (RobotsChecker() if respect_robots and RobotsChecker is not None else None)
    )
    max_bytes = _max_download_bytes()
    etag_header = _clean_conditional_header(if_none_match, "If-None-Match")
    modified_header = _clean_conditional_header(if_modified_since, "If-Modified-Since")
    use_html = env_flag("SMART3W_ACCEPT_HTML", False) if accept_html is None else bool(accept_html)
    accept = HTML_ACCEPT if use_html else MARKDOWN_ACCEPT
    current = url
    for hop in range(max_redirects + 1):
        proxy = _proxy_for(current)
        pin_direct = proxy is None and env_flag("SMART3W_DNS_PIN", True)
        policy = None
        if pin_direct:
            # 与 httpx 引擎一致：策略判定与 --resolve 固定地址共用同一次解析。
            policy = url_policy_result(current)
            blocked = policy.error
        else:
            blocked = _url_policy_error(current)
        if blocked:
            raise BlockedURLError(blocked, reason="policy")
        if pin_direct and policy is not None:
            parsed_pin = urllib.parse.urlsplit(current)
            raw_host = (parsed_pin.hostname or "").strip().strip("[]")
            try:
                ipaddress.ip_address(raw_host)
                is_literal = True
            except ValueError:
                is_literal = False
            if not is_literal:
                if not policy.host or not policy.resolved_ips:
                    # 策略放行但本轮没有可固定的地址时，curl 会自行重新解析；
                    # 不能退回这种未固定直连（fail-closed）。
                    raise OutboundPinningError(
                        "策略已放行但本轮未解析出可固定的 IP，拒绝未固定的 curl 直连: "
                        f"{current}（如确需关闭固定请显式设置 SMART3W_DNS_PIN=0）"
                    )
        if checker is not None and not checker.allows(current):
            raise BlockedURLError(f"robots.txt 禁止抓取: {current}", reason="robots")
        if not output and not validate_only:
            raise ValueError("output 不能为空")
        output_path = Path(output) if output else None
        part_path = None
        header_name = ""
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            part_path = str(output_path) + ".part"
        fd, header_name = tempfile.mkstemp(prefix="smart3w-curl-", suffix=".hdr")
        os.close(fd)
        cmd = [
            "curl",
            "-sS",
            "-f",
            "--compressed",
            "--max-time",
            str(timeout),
            "--connect-timeout",
            str(min(timeout, 10)),
            "--proto",
            "=http,https",
            "--max-filesize",
            str(max_bytes),
            "-A",
            user_agent,
            "-H",
            f"Accept: {accept}",
            "-H",
            "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8",
            "-H",
            "Cache-Control: no-cache",
            "-D",
            header_name,
            "-o",
            part_path or os.devnull,
            "-w",
            "%{http_code}",
        ]
        if hop == 0:
            if etag_header:
                cmd.extend(["-H", f"If-None-Match: {etag_header}"])
            if modified_header:
                cmd.extend(["-H", f"If-Modified-Since: {modified_header}"])
        if proxy:
            cmd.extend(["--proxy", proxy])
        if pin_direct and policy is not None and policy.host and policy.resolved_ips:
            parsed = urllib.parse.urlsplit(current)
            host = (parsed.hostname or "").strip().strip("[]")
            try:
                ipaddress.ip_address(host)
                host_is_literal = True
            except ValueError:
                host_is_literal = False
            if host_is_literal:
                pinned_ip = ""
            else:
                pinned_ip = policy.resolved_ips[0]
        else:
            pinned_ip = ""
        if pinned_ip:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            address = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
            cmd.extend(["--resolve", f"{host}:{port}:{address}"])
        if not env_flag("SMART3W_SSL_VERIFY", True):
            cmd.append("-k")
        if validate_only:
            cmd.append("--head")
        cmd.append(current)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        except FileNotFoundError as exc:
            Path(header_name).unlink(missing_ok=True)
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            raise HTTPXUnavailable("curl 未安装，无法使用 curl 引擎") from exc
        except subprocess.TimeoutExpired as exc:
            Path(header_name).unlink(missing_ok=True)
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            raise TimeoutError(f"curl 抓取超时: {current}") from exc
        code = (proc.stdout or "").strip()
        headers = _parse_curl_headers(header_name)
        Path(header_name).unlink(missing_ok=True)
        if code.isdigit() and int(code) > 0:
            _write_http_meta(http_meta_path, int(code), headers, current)
        if code == "304":
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            raise HTTPNotModified(f"HTTP 304 Not Modified: {current}")
        if proc.returncode != 0:
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            if proc.returncode == 63:
                raise DownloadTooLarge(f"响应体超过下载上限 {max_bytes} 字节")
            raise RuntimeError(f"curl 抓取失败 rc={proc.returncode}: {proc.stderr.strip()}")
        if code.startswith("3"):
            location = headers.get("location")
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            if not location:
                raise RuntimeError(f"重定向缺少 Location: {current}")
            if hop >= max_redirects:
                raise BlockedURLError(f"重定向次数超过上限 {max_redirects}", reason="redirect_limit")
            current = urllib.parse.urljoin(current, location)
            continue
        if not code.startswith("2"):
            if part_path:
                Path(part_path).unlink(missing_ok=True)
            raise RuntimeError(f"HTTP 抓取失败 status={code}: {current}")
        if validate_only:
            _write_effective(effective_url_path, current)
            return ""
        assert part_path is not None
        try:
            downloaded = os.path.getsize(part_path)
        except OSError:
            downloaded = 0
        if downloaded > max_bytes:
            Path(part_path).unlink(missing_ok=True)
            raise DownloadTooLarge(f"响应体超过下载上限 {max_bytes} 字节")
        os.replace(part_path, part_path[: -len(".part")])
        _write_effective(effective_url_path, current)
        return headers.get("content-type", "")
    raise BlockedURLError(f"重定向次数超过上限 {max_redirects}", reason="redirect_limit")


def fetch_url(
    url: str,
    output: str | None = None,
    *,
    timeout: int = 15,
    user_agent: str = DEFAULT_USER_AGENT,
    max_redirects: int = 10,
    effective_url_path: str | None = None,
    respect_robots: bool = False,
    validate_only: bool = False,
    engine: str = "python",
    if_none_match: str = "",
    if_modified_since: str = "",
    http_meta_path: str | None = None,
    robots_checker: object | None = None,
    accept_html: bool | None = None,
) -> str:
    """抓取 URL，返回最终响应的 Content-Type；失败抛异常。

    engine=python 使用 httpx，engine=curl 使用 curl；两者的逐跳安全策略一致。
    条件请求头只发送到首跳；304 抛 HTTPNotModified 且不写 output。可选 meta
    侧车记录终端 HTTP 状态、ETag/Last-Modified 与 Retry-After，供上层缓存/重试。
    """
    if_none_match = _clean_conditional_header(if_none_match, "If-None-Match")
    if_modified_since = _clean_conditional_header(if_modified_since, "If-Modified-Since")
    if engine == "curl":
        return _fetch_with_curl(
            url,
            output,
            timeout=timeout,
            user_agent=user_agent,
            max_redirects=max_redirects,
            effective_url_path=effective_url_path,
            respect_robots=respect_robots,
            validate_only=validate_only,
            if_none_match=if_none_match,
            if_modified_since=if_modified_since,
            http_meta_path=http_meta_path,
            robots_checker=robots_checker,
            accept_html=accept_html,
        )
    return _fetch_with_httpx(
        url,
        output,
        timeout=timeout,
        user_agent=user_agent,
        max_redirects=max_redirects,
        effective_url_path=effective_url_path,
        respect_robots=respect_robots,
        validate_only=validate_only,
        if_none_match=if_none_match,
        if_modified_since=if_modified_since,
        http_meta_path=http_meta_path,
        robots_checker=robots_checker,
        accept_html=accept_html,
    )


def _fetch_with_httpx(
    url: str,
    output: str | None = None,
    *,
    timeout: int = 15,
    user_agent: str = DEFAULT_USER_AGENT,
    max_redirects: int = 10,
    effective_url_path: str | None = None,
    respect_robots: bool = False,
    validate_only: bool = False,
    if_none_match: str = "",
    if_modified_since: str = "",
    http_meta_path: str | None = None,
    robots_checker: object | None = None,
    accept_html: bool | None = None,
) -> str:
    """抓取 URL，返回最终响应的 Content-Type；失败抛异常。

    直连（未选中代理）且 SMART3W_DNS_PIN 开启（默认）时，每一跳都用
    url_policy_result() 做一次策略校验并取得同一轮解析的 IP，随后把这个
    IP 列表固定进 httpcore 的 TCP 连接后端；策略与连接不再各自解析 DNS。
    选中代理时目标域名由代理解析，本地不做固定（代理信任边界）。
    """
    if httpx is None:
        # 保持原有优先级：先用策略拒绝非法 URL，再提示缺少 httpx。
        blocked = _url_policy_error(url)
        if blocked:
            raise BlockedURLError(blocked, reason="policy")
        raise HTTPXUnavailable("httpx 未安装，无法使用 Python HTTP 抓取")
    timeout = max(1, int(timeout))
    deadline = time.monotonic() + timeout
    max_redirects = max(0, int(max_redirects))
    checker = (
        robots_checker
        if robots_checker is not None
        else (RobotsChecker() if respect_robots and RobotsChecker is not None else None)
    )
    use_html = env_flag("SMART3W_ACCEPT_HTML", False) if accept_html is None else bool(accept_html)
    headers = {
        "User-Agent": user_agent,
        "Accept": HTML_ACCEPT if use_html else MARKDOWN_ACCEPT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    }
    first_hop_headers = dict(headers)
    etag_header = _clean_conditional_header(if_none_match, "If-None-Match")
    modified_header = _clean_conditional_header(if_modified_since, "If-Modified-Since")
    if etag_header:
        first_hop_headers["If-None-Match"] = etag_header
    if modified_header:
        first_hop_headers["If-Modified-Since"] = modified_header

    current = url
    for hop in range(max_redirects + 1):
        proxy = _proxy_for(current)
        pin_direct = proxy is None and env_flag("SMART3W_DNS_PIN", True)
        pin_host = ""
        resolved_ips: tuple[str, ...] = ()
        if pin_direct:
            # 关键：本轮策略判定与后续固定连接共用这一次 DNS 解析结果，
            # 不再调用 _pinned_ip_for() 重新解析（否则仍有 rebinding 窗口）。
            policy = url_policy_result(current)
            blocked = policy.error
            pin_host = policy.host
            resolved_ips = policy.resolved_ips
        else:
            # 代理路径由代理解析目标域名，不做直连固定；显式设置
            # SMART3W_DNS_PIN=0 时也沿用旧的未固定直连行为（opt-out）。
            blocked = _url_policy_error(current)
        if blocked:
            raise BlockedURLError(blocked, reason="policy")
        if checker is not None and not checker.allows(current):
            raise BlockedURLError(f"robots.txt 禁止抓取: {current}", reason="robots")

        # 每跳单独建客户端：重定向可能改变 host，NO_PROXY/代理选择要随之变化；
        # trust_env=False 避免 httpx 解析 NO_PROXY 中的 [::1] 时报 Invalid port。
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise httpx.TimeoutException(f"抓取超时（>{timeout}s）")
        timeout_obj = httpx.Timeout(remaining, connect=min(remaining, 10))
        verify = env_flag("SMART3W_SSL_VERIFY", True)
        if pin_direct:
            if not pin_host or not resolved_ips:
                # 策略放行但本轮没有可固定的地址（如 ALLOW_UNRESOLVED/白名单
                # 放行、ALLOW_PRIVATE_IPS 下解析失败）：不得退回系统 DNS 直连。
                raise OutboundPinningError(
                    "策略已放行但本轮未解析出可固定的 IP，拒绝未固定的直连: "
                    f"{current}（如确需关闭固定请显式设置 SMART3W_DNS_PIN=0）"
                )
            transport = _build_pinned_transport(pin_host, resolved_ips, verify=verify)
            client = httpx.Client(
                follow_redirects=False,
                timeout=timeout_obj,
                trust_env=False,
                transport=transport,
                headers=headers,
            )
        else:
            client = httpx.Client(
                follow_redirects=False,
                timeout=timeout_obj,
                proxy=proxy,
                trust_env=False,
                verify=verify,
                headers=headers,
            )
        with client:
            request_headers = first_hop_headers if hop == 0 else headers
            with client.stream("GET", current, headers=request_headers) as response:
                # httpx 的 Response.is_redirect 对全部 3xx 为 True（含 304），
                # 不能直接拿来判断重定向，否则 304 会被误报成缺少 Location。
                _write_http_meta(http_meta_path, response.status_code, response.headers, str(response.url))
                if response.status_code == 304:
                    raise HTTPNotModified(f"HTTP 304 Not Modified: {response.url}")
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise httpx.HTTPError(f"重定向缺少 Location: {current}")
                    current = urllib.parse.urljoin(str(response.url), location)
                    continue
                response.raise_for_status()
                if validate_only:
                    _write_effective(effective_url_path, str(response.url))
                    return ""

                if not output:
                    raise ValueError("output 不能为空")
                max_bytes = _max_download_bytes()
                declared_length = response.headers.get("content-length")
                if declared_length:
                    try:
                        if int(declared_length) > max_bytes:
                            raise DownloadTooLarge(f"响应体超过下载上限 {max_bytes} 字节")
                    except ValueError:
                        pass
                Path(output).parent.mkdir(parents=True, exist_ok=True)
                _write_body(output, response.iter_bytes(), max_bytes, deadline=deadline)
                _write_effective(effective_url_path, str(response.url))
                return response.headers.get("content-type", "")

    raise BlockedURLError(f"重定向次数超过上限 {max_redirects}", reason="redirect_limit")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smart3W lightweight HTTP fetcher")
    parser.add_argument("url", nargs="?")
    parser.add_argument("output", nargs="?")
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--ua", default=DEFAULT_USER_AGENT)
    parser.add_argument("--max-redirs", type=int, default=10)
    parser.add_argument("--effective-url", default=None)
    parser.add_argument("--respect-robots", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--engine", choices=["python", "curl"], default="python")
    parser.add_argument("--if-none-match", default="")
    parser.add_argument("--if-modified-since", default="")
    parser.add_argument("--http-meta", default=None)
    parser.add_argument("--check-policy", action="store_true")
    parser.add_argument("--check-robots", action="store_true")
    parser.add_argument("--resolve-url", nargs=2, metavar=("BASE", "LOCATION"))
    args = parser.parse_args(argv)

    if args.resolve_url:
        print(urllib.parse.urljoin(args.resolve_url[0], args.resolve_url[1]))
        return 0
    if not args.url:
        parser.error("url 不能为空")

    if args.check_policy:
        error = _url_policy_error(args.url)
        if error:
            print(f"URL 被拒绝: {error}", file=sys.stderr)
            return 2
        return 0

    if args.check_robots:
        error = _url_policy_error(args.url)
        if error:
            print(f"URL 被拒绝: {error}", file=sys.stderr)
            return 2
        if RobotsChecker is not None and not RobotsChecker().allows(args.url):
            print(f"robots.txt 禁止抓取: {args.url}", file=sys.stderr)
            return 2
        return 0

    if not args.validate_only and not args.output:
        print("output 不能为空", file=sys.stderr)
        return 2

    respect_robots = args.respect_robots or env_flag("SMART3W_RESPECT_ROBOTS", False)
    try:
        content_type = fetch_url(
            args.url,
            args.output,
            timeout=args.timeout,
            user_agent=args.ua,
            max_redirects=args.max_redirs,
            effective_url_path=args.effective_url,
            respect_robots=respect_robots,
            validate_only=args.validate_only,
            engine=args.engine,
            if_none_match=args.if_none_match,
            if_modified_since=args.if_modified_since,
            http_meta_path=args.http_meta,
        )
        if content_type:
            print(content_type)
        return 0
    except HTTPNotModified:
        return 4
    except BlockedURLError as exc:
        print(f"URL 被拒绝: {exc}", file=sys.stderr)
        return 2
    except HTTPXUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except DownloadTooLarge as exc:
        print(f"抓取失败: {exc}", file=sys.stderr)
        return 1
    except TimeoutError as exc:
        print(f"抓取超时: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        if httpx is not None and isinstance(exc, httpx.TimeoutException):
            print(f"抓取超时: {exc}", file=sys.stderr)
        elif httpx is not None and isinstance(exc, httpx.HTTPError):
            print(f"HTTP 抓取失败: {exc}", file=sys.stderr)
        else:
            print(f"抓取失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
