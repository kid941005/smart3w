#!/usr/bin/env python3
"""Scrapling 浏览器抓取包装器（fetch / stealthy）。

保留 `scrapling extract fetch` / `stealthy-fetch` 的行为，但额外写出最终 URL
（effective URL）侧车文件。除了调用方抓取后的最终 URL 复检，本包装器还会在
导航前安装 Playwright 路由守卫：首个请求与浏览器内每一次子请求/重定向都会
按 smart3w_url_utils.url_policy_error 校验，命中内网/保留地址或非法 scheme 时
直接 abort；WebSocket 连接同样先校验 wss/ws 目标再决定是否放行。

退出码：0=成功；1=抓取失败或 scrapling/浏览器依赖不可用（可重试）；2=调用参数错误或首跳 URL 未通过策略。
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.parse
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from smart3w_browser_proxy import BrowserPolicyProxy  # noqa: E402
from smart3w_url_utils import url_policy_error, url_shape_error  # noqa: E402

_ALLOWED_NON_HTTP_SCHEMES = ("data", "blob", "about")


def _schedule_websocket_close(ws, code: int, reason: str) -> None:
    """关闭被拦截的 WebSocket，同时不阻塞 Playwright 同步事件循环。

    Playwright 同步 WebSocket 路由回调运行在事件循环内，直接调用同步
    WebSocketRoute.close() 会等待当前循环而死锁；真实对象调度底层 close，
    测试替身则退回公开方法。
    """
    impl = getattr(ws, "_impl_obj", None)
    loop = getattr(impl, "_loop", None) if impl is not None else None
    if impl is not None and loop is not None and not loop.is_closed():
        close_coro = impl.close(code=code, reason=reason)
        try:
            loop.create_task(close_coro)
            return
        except RuntimeError:
            close_coro.close()
    ws.close(code=code, reason=reason)


def _check_url(url: str) -> str | None:
    """对 http(s) 与 ws(s) 目标执行统一策略校验；ws 映射为 http 以复用规则。"""
    raw = (url or "").strip()
    try:
        scheme = urllib.parse.urlsplit(raw).scheme.lower()
    except ValueError:
        return "URL 格式无效"
    if scheme in ("ws", "wss"):
        raw = ("https" if scheme == "wss" else "http") + raw[len(scheme) :]
    return url_policy_error(raw)


def _make_guards():
    """返回 (request_guard, websocket_guard)，供 page_setup 安装。

    按 origin 缓存策略结果，避免同一站点的图片/脚本/字体等每个子请求都做 DNS；
    形状校验仍逐 URL 执行，防止同 origin 的后续 URL 绕过长度/控制字符检查。
    """
    origin_cache: dict[str, str | None] = {}

    def _blocked(url: str) -> str | None:
        try:
            parsed = urllib.parse.urlsplit(url)
        except ValueError:
            return "URL 格式无效"
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https", "ws", "wss"):
            if scheme in _ALLOWED_NON_HTTP_SCHEMES:
                return None
            return f"禁止的请求 scheme: {scheme or '(empty)'}"
        mapped = url
        if scheme in ("ws", "wss"):
            mapped = ("https" if scheme == "wss" else "http") + mapped[len(scheme) :]
        shape_error = url_shape_error(mapped)
        if shape_error:
            return shape_error
        try:
            mapped_parsed = urllib.parse.urlsplit(mapped)
        except ValueError:
            return "URL 格式无效"
        origin = f"{mapped_parsed.scheme.lower()}://{mapped_parsed.netloc.lower()}"
        if origin in origin_cache:
            return origin_cache[origin]
        error = url_policy_error(mapped)
        origin_cache[origin] = error
        return error

    def request_guard(route, request):
        # 必须是同步回调：Playwright 同步 API 不 await async 路由处理器，
        # 返回 coroutine 会让请求永久挂起直至导航超时。
        try:
            error = _blocked(getattr(request, "url", ""))
        except Exception:  # noqa: BLE001 - 策略检查异常时 fail-closed，不由浏览器放行
            error = "URL 策略检查异常"
        if error:
            route.abort("blockedbyclient")
            return
        route.continue_()

    def websocket_guard(ws):
        try:
            error = _blocked(getattr(ws, "url", ""))
        except Exception:  # noqa: BLE001 - 策略检查异常时 fail-closed
            error = "URL 策略检查异常"
        if error:
            _schedule_websocket_close(ws, 1008, "blocked by smart3w url policy")
            return
        ws.connect_to_server()

    return request_guard, websocket_guard


def _write_effective(path: str | None, url: str) -> None:
    """原子写入最终 URL；失败不阻断抓取结果。"""
    if not path:
        return
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(url.strip() + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scrapling_extract", description="Scrapling fetch wrapper")
    parser.add_argument("kind", choices=("fetch", "stealthy"), help="fetch=DynamicFetcher, stealthy=StealthyFetcher")
    parser.add_argument("url", help="目标 URL")
    parser.add_argument("output", help="输出文件（.html/.md/.txt）")
    parser.add_argument("--effective-url", default=None, help="最终 URL 侧车文件")
    parser.add_argument("--proxy", default=None, help="代理地址")
    parser.add_argument("--real-chrome", action="store_true", help="使用本机 Chrome")
    parser.add_argument("--headless", action="store_true", default=True, help="无头模式（默认开启）")
    parser.add_argument("--no-headless", dest="headless", action="store_false", help="显示浏览器窗口")
    parser.add_argument("--solve-cloudflare", action="store_true", help="stealthy 模式破解 Cloudflare")
    parser.add_argument("--timeout-ms", type=int, default=30000, help="浏览器超时（毫秒）")
    parser.add_argument("--wait-ms", type=int, default=0, help="页面加载后额外等待（毫秒）")
    args = parser.parse_args(argv)

    first_hop_error = _check_url(args.url)
    if first_hop_error:
        print(f"目标 URL 未通过策略校验: {first_hop_error}", file=sys.stderr)
        return 2

    try:
        from scrapling.core.shell import Convertor
        from scrapling.fetchers import DynamicFetcher, StealthyFetcher
    except Exception as exc:  # noqa: BLE001
        print(f"scrapling 不可用: {exc}", file=sys.stderr)
        return 1

    request_guard, websocket_guard = _make_guards()

    def _page_setup(page) -> None:
        # context 级路由同时覆盖点击打开的新页面/弹窗；page.route 只覆盖当前页。
        target = getattr(page, "context", None) or page
        target.route("**/*", request_guard)
        try:
            target.route_web_socket("**/*", websocket_guard)
        except Exception:  # noqa: BLE001 - 老版本 Playwright 无 WS 路由时降级为仅 HTTP 守卫
            pass

    kwargs = {
        "headless": bool(args.headless),
        "real_chrome": bool(args.real_chrome),
        "timeout": max(1, int(args.timeout_ms)),
        "disable_resources": False,
        "network_idle": False,
        "block_ads": False,
        "dns_over_https": False,
        "page_setup": _page_setup,
        # service worker 请求不经过 page.route；默认阻断，保持策略守卫完整。
        "additional_args": {"service_workers": "block"},
    }
    if args.wait_ms > 0:
        kwargs["wait"] = int(args.wait_ms)
    policy_proxy = None
    try:
        with BrowserPolicyProxy(upstream_proxy=args.proxy or "") as policy_proxy:
            kwargs["proxy"] = {"server": policy_proxy.url}
            if args.kind == "stealthy":
                kwargs.update(
                    {
                        "solve_cloudflare": bool(args.solve_cloudflare),
                        "block_webrtc": False,
                        "allow_webgl": True,
                        "hide_canvas": False,
                    }
                )
                response = StealthyFetcher.fetch(args.url, **kwargs)
            else:
                response = DynamicFetcher.fetch(args.url, **kwargs)

            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            Convertor.write_content_to_file(response, str(output_path))
            _write_effective(args.effective_url, str(getattr(response, "url", "") or args.url))
            if policy_proxy.denied:
                print(f"请求被安全策略拒绝: {policy_proxy.denied[0]}", file=sys.stderr)
                return 2
            return 0
    except Exception as exc:  # noqa: BLE001
        if policy_proxy is not None and policy_proxy.denied:
            print(f"请求被安全策略拒绝: {policy_proxy.denied[0]}", file=sys.stderr)
            return 2
        print(f"抓取失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
