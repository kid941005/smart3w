#!/usr/bin/env python3
"""Smart3W MCP Server - 将 smart3w 搜索与网页抓取能力暴露为 MCP 工具。"""

import argparse
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, cast

import uvicorn
from mcp.server import MCPServer

from smart3w_auth import (
    OWNER_LOCAL,
    AuthRateLimiter,
    BearerAuthMiddleware,
    TokenRegistry,
    allow_insecure_enabled,
    current_owner,
    read_auth_tokens,
    reset_owner,
    resolve_admin_tokens,
    set_owner,
    validate_tokens,
)
from smart3w_budget import ByteBudget, request_deadline  # noqa: F401 - ByteBudget 供 smart3w_mcp_tools 经 srv 使用
from smart3w_cache_metrics import (
    EVENT_CACHE_LOOKUP,
    EVENT_COALESCED,
    EVENT_CONDITIONAL_REQUEST,
    EVENT_DISK_HIT,
    EVENT_FETCH_REQUEST,
    EVENT_MEMORY_HIT,
    EVENT_NOT_MODIFIED_304,
    EVENT_REVALIDATED,
    EVENT_UPSTREAM_FETCH,
    record_event,
)
from smart3w_content import filter_content
from smart3w_core import (  # noqa: F401 - 供 smart3w_mcp_tools 通过 srv 动态访问
    FETCH_MODES,
    SEARCH_TIME_RANGES,
    SitemapError,
    collect_sitemap_entries,
    format_sitemap_text,
    parse_sitemap,
    search_web,
)
from smart3w_discovery import (  # noqa: F401 - 供 smart3w_mcp_tools 通过 srv 动态访问
    extract_fields,
    extract_links,
    parse_robots_sitemaps,
    path_allowed,
    same_site,
)
from smart3w_executors import isolate_mcp_tool
from smart3w_fetch_cache import (
    PersistentFetchCache,
    clear_persistent_fetch_cache,
    fsync_parent_dir,
)
from smart3w_fetch_utils import (
    DEFAULT_CACHE_SIZE,
    DEFAULT_CACHE_TTL,
    DEFAULT_RESPECT_ROBOTS,
    DomainRateLimiter,
    FetchWaitCancelled,
    RobotsChecker,
    TTLCache,
    allows_with_budget,
    apply_window,
    is_rate_limited,  # noqa: F401 - 供 smart3w_mcp_tools 通过 srv 动态访问
    wait_with_budget,
)
from smart3w_interact import (  # noqa: F401 - 供 smart3w_mcp_tools 通过 srv 动态访问
    InteractionError,
    normalize_actions,
    normalize_cookies,
    run_interaction,
    validate_profile,
)
from smart3w_mcp_boundary import wrap_mcp_tool
from smart3w_provider_config import effective_searxng_instance
from smart3w_redact import redact_secrets
from smart3w_runtime_settings import get_runtime_setting, register_reset_hook
from smart3w_search_providers import provider_health_status  # noqa: F401 - 供 doctor 通过 srv 报告 provider 健康状态
from smart3w_url_utils import (  # noqa: F401 - 供 smart3w_mcp_tools 通过 srv 动态访问
    normalize_url,
    ssrf_blocked,
    url_policy_error,
    url_shape_error,
)
from smart3w_version import __version__
from smart3w_webui import attach_webui

# 版本号唯一来源：smart3w_version.__version__。

# 启动日志只打印一次；重复调用 main() / 多次初始化不会重复刷屏。
_STARTUP_LOGGED = False
_startup_logger = logging.getLogger("smart3w")


def _build_info() -> dict[str, str]:
    """返回启动日志使用的构建信息；缺失时降级为 unknown。"""
    return {
        "version": __version__,
        "commit": (os.getenv("SMART3W_BUILD_COMMIT") or "").strip() or "unknown",
        "build_time": (os.getenv("SMART3W_BUILD_TIME") or "").strip() or "unknown",
    }


def _startup_message(transport: str, host: str, port: int, path: str) -> str:
    info = _build_info()
    endpoint = f"http://{host}:{port}{path}" if transport == "streamable-http" else "stdio"
    python = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    return (
        f"starting smart3w-mcp version={info['version']} "
        f"commit={info['commit']} build_time={info['build_time']} "
        f"transport={transport} endpoint={endpoint} python={python}"
    )


def _log_startup(transport: str, host: str, port: int, path: str) -> None:
    """在服务启动前打印一行 INFO 日志；未配置构建信息时输出 unknown。"""
    global _STARTUP_LOGGED
    if _STARTUP_LOGGED:
        return
    if not _startup_logger.handlers:
        handler = logging.StreamHandler()
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        _startup_logger.addHandler(handler)
    _startup_logger.setLevel(logging.INFO)
    _startup_logger.propagate = False
    _startup_logger.info(_startup_message(transport, host, port, path))
    _STARTUP_LOGGED = True


SERVER_DIR = Path(__file__).resolve().parent
FETCH_SH = SERVER_DIR / "scripts" / "fetch.sh"

# 与 scripts/fetch.sh 的默认尝试次数保持一致（下方会显式传给 fetch.sh）
FETCH_RETRY = 2
_STRATEGY_COUNT = {"get": 2, "fetch": 1, "stealthy": 1, "smart": 4}


def _env_int(name: str, default: int) -> int:
    """读取整数环境变量；非法值回退默认值，避免 import 阶段崩溃。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


# 环境变量越界按运行期规格夹取；显式工具参数仍由各工具严格校验。
DEFAULT_TIMEOUT = max(1, min(120, _env_int("SMART3W_TIMEOUT", 30)))
DEFAULT_PORT = min(65535, max(1, _env_int("SMART3W_PORT", 50826)))
DEFAULT_HOST = (os.environ.get("SMART3W_HOST") or "127.0.0.1").strip() or "127.0.0.1"
MAX_CACHE_CONTENT_BYTES = 2_000_000
# 单次 MCP 请求的墙钟预算：crawl/extract/search(read_top) 共用，避免拖过客户端超时
MAX_REQUEST_BUDGET_SECONDS = max(10, min(600, _env_int("SMART3W_REQUEST_BUDGET_SECONDS", 110)))
# 全进程同时运行的抓取子进程上限，防止多租户并发把机器打满
MAX_CONCURRENT_FETCHES = max(1, min(64, _env_int("SMART3W_MAX_CONCURRENT_FETCHES", 8)))
FETCH_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_FETCHES)
# 浏览器交互并发上限：每个会话是完整 Chrome，需独立限流，避免并发会话把机器打满
MAX_CONCURRENT_INTERACTS = max(1, min(16, _env_int("SMART3W_MAX_CONCURRENT_INTERACTS", 2)))
INTERACT_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_INTERACTS)
# 单次抓取的墙钟上限：即使 smart 模式内部按策略放大，也不能超过 MCP 客户端超时
MAX_FETCH_SECONDS = max(10, min(600, _env_int("SMART3W_MAX_FETCH_SECONDS", 110)))
# 递归 crawl 的整体墙钟预算，避免宽站/慢站把一次 MCP 调用拖到客户端超时
MAX_CRAWL_SECONDS = max(10, min(600, _env_int("SMART3W_MAX_CRAWL_SECONDS", 110)))
# 子进程 stdout/stderr 保留上限，避免异常页面把日志无限读入内存
MAX_SUBPROCESS_OUTPUT_BYTES = max(65536, min(64 * 1024 * 1024, _env_int("SMART3W_MAX_SUBPROCESS_OUTPUT_BYTES", 4 * 1024 * 1024)))
# 单次抓取正文读取上限：fetch.sh 写出的文件可能远大于 max_length，先限制读入内存的字节数
MAX_FETCH_OUTPUT_BYTES = max(1_000_000, min(64 * 1024 * 1024, _env_int("SMART3W_MAX_FETCH_OUTPUT_BYTES", 8 * 1024 * 1024)))
# 任务持久化单条结果上限：完整结果仍保留在内存，落盘时截断避免 jobs.json 无限膨胀
JOB_RESULT_MAX_BYTES = max(262144, min(64 * 1024 * 1024, _env_int("SMART3W_JOB_RESULT_MAX_BYTES", 4 * 1024 * 1024)))

# 抓取治理：URL 去重缓存 / robots / 按域名限速
# max_age_seconds 允许到 7 天，缓存本身必须能存活 7 天，否则文档承诺失效
FETCH_CACHE = TTLCache(ttl=max(DEFAULT_CACHE_TTL, 604800))
SEARCH_CACHE = TTLCache()
# 搜索缓存按查询时效分级：day/week 这类强时效查询用更短 TTL
SEARCH_CACHE_TTL = max(0, min(604800, _env_int("SMART3W_SEARCH_CACHE_TTL", DEFAULT_CACHE_TTL)))
SEARCH_CACHE_RECENT_TTL = max(0, min(604800, _env_int("SMART3W_SEARCH_RECENT_CACHE_TTL", 60)))
# read_top 单页抓取墙钟预算：单个慢页面不能把搜索即读拖到整请求上限。
READ_TOP_TIMEOUT = max(1, min(60, _env_int("SMART3W_READ_TOP_TIMEOUT", 8)))
ROBOTS_CHECKER = RobotsChecker()
RATE_LIMITER = DomainRateLimiter()


def _sync_runtime_cache_limits() -> None:
    """把缓存容量同步为当前运行期设置；环境变量/默认值作为回退。"""
    size = get_runtime_setting("cache_max_entries", DEFAULT_CACHE_SIZE)
    FETCH_CACHE.max_size = max(1, int(size))
    SEARCH_CACHE.max_size = max(1, int(size))


def _clear_runtime_caches() -> None:
    """运行期设置保存后清空缓存，保证新 TTL/容量下一次请求立即生效。"""
    FETCH_CACHE.clear()
    SEARCH_CACHE.clear()
    clear_persistent_fetch_cache()
    _sync_runtime_cache_limits()


def _on_runtime_settings_changed(changed: frozenset[str]) -> None:
    """仅容量变化需要驱逐内存/持久缓存；TTL 与搜索语义变化由读取时校验/缓存键自然失效。"""
    if "cache_max_entries" not in changed:
        return
    FETCH_CACHE.clear()
    SEARCH_CACHE.clear()
    store = PersistentFetchCache.from_env(
        max_entries=int(get_runtime_setting("cache_max_entries", DEFAULT_CACHE_SIZE))
    )
    if store is not None:
        store.trim()
    _sync_runtime_cache_limits()


register_reset_hook(_on_runtime_settings_changed, keys={"cache_max_entries"})

mcp = MCPServer("smart3w", version=__version__)


class FetchError(RuntimeError):
    """fetch.sh 执行失败；子类通过 error_code 区分具体原因。"""

    error_code = "FETCH_FAILED"

    def __init__(self, message: object = "") -> None:
        super().__init__(redact_secrets(str(message)))


class FetchTimeoutError(FetchError):
    error_code = "FETCH_TIMEOUT"


class FetchUnavailableError(FetchError):
    error_code = "FETCH_UNAVAILABLE"


class FetchCancelledError(FetchError):
    """后台任务取消导致抓取中止。"""

    error_code = "FETCH_CANCELLED"


def _read_text_capped(path: Path, limit: int) -> tuple[str, bool]:
    """读取文本文件，最多读取 limit 字节；返回内容与是否被截断。"""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if size <= limit:
        return path.read_text(encoding="utf-8", errors="replace"), False
    with path.open("rb") as handle:
        raw = handle.read(limit)
    return raw.decode("utf-8", errors="replace"), True


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bool_error(value: object, name: str) -> str | None:
    """校验必填布尔参数；返回错误信息或 None。"""
    if not isinstance(value, bool):
        return f"{name} 必须是布尔值"
    return None


def _optional_bool_error(value: object, name: str) -> str | None:
    """校验可空布尔参数；None 表示跟随默认值。"""
    if value is not None and not isinstance(value, bool):
        return f"{name} 必须是布尔值或 null"
    return None


def _fetch_subprocess_timeout(timeout: int, mode: str, deadline: float | None = None) -> int:
    """计算 fetch.sh 子进程超时，覆盖每个策略的尝试次数与 smart 降级链路总时长。

    `deadline` 为整请求截止时间；剩余时间不足时返回 0，由调用方快速失败。
    """
    strategies = _STRATEGY_COUNT.get(mode, 1)
    # 每次尝试按 timeout 计（curl --max-time / scrapling timeout），另加建连与进程开销；
    # 乘以尝试次数与策略数后，再留固定余量；最后收口到整体墙钟上限。
    budget: float = float((timeout + 15) * FETCH_RETRY * strategies + 15)
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            return 0
        budget = min(budget, left)
    max_fetch_seconds = get_runtime_setting("max_fetch_seconds", MAX_FETCH_SECONDS)
    return max(1, min(max_fetch_seconds, int(budget)))


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """尽力终止 fetch.sh 及其子进程，避免取消后留下后台抓取。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            _killpg = getattr(os, "killpg", None)
            _getpgid = getattr(os, "getpgid", None)
            if _killpg is not None and _getpgid is not None:
                _killpg(_getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except OSError:
                pass
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    if os.name == "nt":
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            _killpg = getattr(os, "killpg", None)
            _getpgid = getattr(os, "getpgid", None)
            if _killpg is not None and _getpgid is not None:
                _killpg(_getpgid(proc.pid), getattr(signal, "SIGKILL", signal.SIGTERM))
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _validate_http_url(url: str) -> str | None:
    """校验 URL：仅允许 http/https 且带主机名；非法时返回错误信息，否则返回 None。"""
    return url_policy_error(url)


def _resolve_bash() -> str:
    """定位可用的 bash：优先 SMART3W_BASH，其次非 WSL 的 bash。

    Windows 的 CreateProcess 可能先命中 C:\\Windows\\System32\\bash.exe（WSL），
    导致 fetch.sh 报 WSL 未安装；这里显式跳过并回退到 Git Bash/MSYS2。
    """
    override = (os.environ.get("SMART3W_BASH") or "").strip()
    if override:
        if Path(override).is_file():
            return override
        raise FetchUnavailableError(f"SMART3W_BASH 指向的 bash 不存在: {override}")

    candidates: list[str] = []
    found = shutil.which("bash")
    if found:
        candidates.append(found)
    if os.name == "nt":
        for path in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\bin\bash.exe"),
            r"C:\msys64\usr\bin\bash.exe",
        ):
            candidates.append(path)

    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        if candidate.lower().replace("/", "\\").endswith("\\windows\\system32\\bash.exe"):
            continue
        return candidate

    raise FetchUnavailableError(
        "找不到可用的 bash；请安装 Git Bash/MSYS2，或用 SMART3W_BASH 指定 bash 路径"
    )


def _read_stream_capped(handle) -> str:
    """读取子进程输出文件，超过上限时截断，避免异常输出撑爆内存。"""
    handle.seek(0)
    data = handle.read(MAX_SUBPROCESS_OUTPUT_BYTES + 1)
    text = data.decode("utf-8", errors="replace")
    if len(data) > MAX_SUBPROCESS_OUTPUT_BYTES:
        text = text[:MAX_SUBPROCESS_OUTPUT_BYTES] + "\n...[output truncated]"
    return text


def _fetch_process_env(respect_robots: bool | None = None) -> dict[str, str]:
    """按白名单构造 fetch.sh 子进程环境，绝不传递鉴权 token 或任意 API key/secret。"""
    from smart3w_fetch_pipeline import build_child_env

    env = build_child_env({
        "SEARXNG_INSTANCE": effective_searxng_instance(),
        # 让 fetch.sh 使用当前 Python 解释器，避免 Windows/venv 下找不到 python3
        "SMART3W_PYTHON": sys.executable,
        "PYTHONIOENCODING": "utf-8",
    })
    # 让 Python HTTP 抓取器在每个 redirect hop 上检查 robots.txt
    if respect_robots is not None:
        env["SMART3W_RESPECT_ROBOTS"] = "1" if respect_robots else "0"
    return env


def _run_fetch(
    args: list[str],
    timeout: int = DEFAULT_TIMEOUT,
    respect_robots: bool | None = None,
    cancel_event: threading.Event | None = None,
    extra_env: dict[str, str] | None = None,
) -> str:
    """Run fetch.sh and return stdout.

    fetch.sh 约定：数据走 stdout，日志走 stderr，因此成功时只返回 stdout，
    失败时把 stderr（或 stdout）作为异常信息抛出，避免日志污染数据通道。

    统一使用 Popen 轮询：可在超时或后台任务取消时终止 fetch.sh 及其子进程；
    不传 cancel_event 时内部创建一个永不触发的事件，行为与普通调用一致。
    stdout/stderr 写入临时文件并限量读取，避免子进程输出无上限占用内存。
    """
    if not FETCH_SH.is_file():
        raise FetchUnavailableError(f"找不到抓取脚本: {FETCH_SH}")
    if cancel_event is not None and cancel_event.is_set():
        raise FetchCancelledError("抓取已取消")

    env = _fetch_process_env(respect_robots)
    if extra_env:
        from smart3w_fetch_pipeline import merge_child_env

        merge_child_env(env, extra_env)

    command = [_resolve_bash(), str(FETCH_SH), *args]

    # 统一走 Popen 轮询：即使没有取消事件，超时也必须终止整个进程树，
    # 避免 subprocess.run 只杀 bash、把 fetch.sh 拉起的 python/curl 留成孤儿进程。
    if cancel_event is None:
        cancel_event = threading.Event()

    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    stdout_handle = tempfile.TemporaryFile()
    stderr_handle = tempfile.TemporaryFile()
    proc: subprocess.Popen | None = None
    try:
        try:
            proc = subprocess.Popen(
                command,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=env,
                **popen_kwargs,
            )
        except OSError as exc:
            raise FetchUnavailableError(f"无法执行 fetch.sh（需要 bash）: {exc}") from exc

        deadline = time.monotonic() + timeout
        while True:
            if cancel_event.is_set():
                _terminate_process_tree(proc)
                raise FetchCancelledError("抓取已取消")

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process_tree(proc)
                raise FetchTimeoutError(f"fetch.sh 执行超时（>{timeout}s）")

            try:
                proc.wait(timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                continue

        stdout = _read_stream_capped(stdout_handle)
        stderr = _read_stream_capped(stderr_handle)
        if proc.returncode != 0:
            detail = redact_secrets((stderr or "").strip() or (stdout or "").strip() or f"Exit code {proc.returncode}")
            raise FetchError(detail)
        return stdout or ""
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_process_tree(proc)
        stdout_handle.close()
        stderr_handle.close()


_RUN_FETCH_LEGACY = _run_fetch


def _read_effective_url(path: str) -> str | None:
    """读取抓取侧车文件中的最终 URL（由 fetch.sh --effective-url 写入）；缺失或为空返回 None。"""
    try:
        url = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return url or None


def _read_page_meta(path: str) -> dict:
    """读取 fetch.sh 写出的页面元数据侧车；缺失/非法时返回空对象。"""
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _safe_cache_validator(value: object) -> str:
    """把缓存中的 ETag / Last-Modified 净化为可安全回传的条件请求头值。"""
    if not isinstance(value, str):
        return ""
    if "\r" in value or "\n" in value:
        return ""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 1024:
        return ""
    try:
        cleaned.encode("latin-1")
    except UnicodeEncodeError:
        return ""
    return cleaned


def _do_fetch_file(
    url: str,
    mode: str,
    compress: bool,
    timeout: int,
    respect_robots: bool = False,
    cancel_event: threading.Event | None = None,
    accept_html: bool = False,
    deadline: float | None = None,
    conditional: dict[str, str] | None = None,
) -> dict:
    """真正调用 fetch.sh 抓取一个 URL，返回包含完整正文的结构化结果。"""
    if cancel_event is not None and cancel_event.is_set():
        raise FetchCancelledError("抓取已取消")
    with tempfile.NamedTemporaryFile(mode="w+", suffix=".md", delete=False) as tmp:
        out_path = tmp.name
    effective_path = f"{out_path}.effective"
    meta_path = f"{out_path}.meta.json"
    http_meta_path = f"{out_path}.http.json"

    try:
        if _run_fetch is _RUN_FETCH_LEGACY:
            # 生产路径：HTTP/解析/压缩在进程内完成，只有浏览器策略派生 scrapling 子进程。
            from smart3w_fetch_pipeline import (
                PipelineCancelled,
                PipelineError,
                PipelineTimeout,
                fetch_to_file,
            )

            conditional_clean = {
                "if_none_match": _safe_cache_validator((conditional or {}).get("if_none_match")),
                "if_modified_since": _safe_cache_validator((conditional or {}).get("if_modified_since")),
            }
            try:
                pipeline_result = fetch_to_file(
                    url,
                    mode,
                    out_path,
                    compress=compress,
                    timeout=timeout,
                    max_attempts=FETCH_RETRY,
                    respect_robots=respect_robots,
                    accept_html=accept_html,
                    conditional=conditional_clean,
                    effective_path=effective_path,
                    meta_path=meta_path,
                    http_meta_path=http_meta_path,
                    cancel_event=cancel_event,
                    deadline=deadline,
                    robots_checker=ROBOTS_CHECKER if respect_robots else None,
                )
            except PipelineCancelled as exc:
                raise FetchCancelledError(str(exc)) from exc
            except PipelineTimeout as exc:
                raise FetchTimeoutError(str(exc)) from exc
            except PipelineError as exc:
                code = getattr(exc, "error_code", "FETCH_FAILED")
                if code == "FETCH_UNAVAILABLE":
                    raise FetchUnavailableError(str(exc)) from exc
                wrapped = FetchError(str(exc))
                wrapped.error_code = code
                raise wrapped from exc
            log = str(pipeline_result.get("log") or "")
        else:
            # 兼容既有测试/扩展点：monkeypatch _run_fetch 时沿用外部 fetch.sh 路径。
            args = [
                mode, url, out_path,
                "--timeout", str(timeout), "--retry", str(FETCH_RETRY),
                "--effective-url", effective_path,
                "--meta-out", meta_path,
                "--http-meta", http_meta_path,
            ]
            if not compress:
                args.append("--no-compress")
            if accept_html:
                args.append("--accept-html")
            conditional_env: dict[str, str] = {}
            if conditional:
                if_none_match = _safe_cache_validator(conditional.get("if_none_match"))
                if_modified_since = _safe_cache_validator(conditional.get("if_modified_since"))
                # 经环境变量而不是 argv 传递：Windows MSYS 会改写 argv 中包含双引号的
                # ETag（如 "v1"），导致服务端收不到合法的 If-None-Match。
                if if_none_match:
                    conditional_env["SMART3W_HTTP_IF_NONE_MATCH"] = if_none_match
                if if_modified_since:
                    conditional_env["SMART3W_HTTP_IF_MODIFIED_SINCE"] = if_modified_since

            run_kwargs: dict[str, Any] = {"respect_robots": respect_robots}
            if cancel_event is not None:
                run_kwargs["cancel_event"] = cancel_event
            if conditional_env:
                run_kwargs["extra_env"] = conditional_env
            subprocess_timeout = _fetch_subprocess_timeout(timeout, mode, deadline)
            if subprocess_timeout <= 0:
                raise FetchTimeoutError(f"抓取超时（>{timeout}s）")
            try:
                log = _run_fetch(
                    args,
                    subprocess_timeout,
                    **run_kwargs,
                )
            except FetchTimeoutError as exc:
                # 对外报告用户设置的超时，而不是内部放大的子进程超时
                raise FetchTimeoutError(f"抓取超时（>{timeout}s）") from exc
        method = None
        match = re.search(r"方法:\s*([^\s|]+)", log)
        if match:
            method = match.group(1)
        http_meta = _read_page_meta(http_meta_path)
        if http_meta.get("status") == 304 and method in (None, "python-http", "curl"):
            final_url = http_meta.get("final_url")
            result304: dict[str, Any] = {
                "success": True,
                "not_modified": True,
                "url": url,
                "mode": mode,
                "method": method,
            }
            if isinstance(final_url, str) and final_url:
                blocked304 = ssrf_blocked(final_url)
                if blocked304:
                    return {
                        "success": False,
                        "url": url,
                        "mode": mode,
                        "method": method,
                        "effective_url": final_url,
                        "error": f"重定向目标被拦截: {redact_secrets(blocked304)}",
                        "error_code": "SSRF_BLOCKED",
                    }
                result304["effective_url"] = final_url
            for key in ("etag", "last_modified"):
                value = _safe_cache_validator(http_meta.get(key))
                if value:
                    result304[key] = value
            return result304
        try:
            content, content_truncated = _read_text_capped(Path(out_path), MAX_FETCH_OUTPUT_BYTES)
        except OSError as exc:
            raise FetchError(f"fetch.sh 未生成输出文件: {exc}") from exc

        effective_url = _read_effective_url(effective_path)
        if effective_url:
            blocked = ssrf_blocked(effective_url)
            if blocked:
                return {
                    "success": False,
                    "url": url,
                    "mode": mode,
                    "method": method,
                    "effective_url": effective_url,
                    "error": f"重定向目标被拦截: {redact_secrets(blocked)}",
                    "error_code": "SSRF_BLOCKED",
                }

        result = {
            "success": True,
            "url": url,
            "mode": mode,
            "method": method,
            "content": content,
            "content_truncated": content_truncated,
            "log": redact_secrets(log.strip()),
        }
        if effective_url:
            result["effective_url"] = effective_url
        if method in (None, "python-http", "curl"):
            for key in ("etag", "last_modified"):
                value = _safe_cache_validator(http_meta.get(key))
                if value:
                    result[key] = value
        page_meta = _read_page_meta(meta_path)
        for key in ("published_at", "published_at_source"):
            page_value = page_meta.get(key)
            if isinstance(page_value, str) and page_value:
                result[key] = page_value
        document_match = re.search(r"^__SMART3W_DOCUMENT__\s+(\{.*\})\s*$", log, re.MULTILINE)
        if document_match:
            try:
                document_meta = json.loads(document_match.group(1))
            except json.JSONDecodeError:
                document_meta = None
            if isinstance(document_meta, dict):
                result["format"] = document_meta.get("kind")
                for key in ("pages", "sheets", "slides", "paragraphs", "tables", "chars"):
                    if key in document_meta:
                        result[key] = document_meta[key]
                result["document"] = document_meta
        return result
    finally:
        Path(out_path).unlink(missing_ok=True)
        Path(effective_path).unlink(missing_ok=True)
        Path(meta_path).unlink(missing_ok=True)
        Path(http_meta_path).unlink(missing_ok=True)


def _finalize_fetch_result(
    result: dict,
    query: str,
    max_tokens: int,
    start_index: int,
    max_length: int,
) -> dict:
    """按查询词筛选正文（可选），再按窗口参数切片。"""
    out = dict(result)
    content = out.get("content", "") or ""
    effective_limit = max_length
    if max_tokens > 0:
        # 粗估 4 字符 ≈ 1 token；两个上限同时给定时取更严格的那个
        token_limit = max_tokens * 4
        effective_limit = min(max_length, token_limit) if max_length > 0 else token_limit
    if query and out.get("success"):
        filtered, stats = filter_content(content, query, max_chars=effective_limit)
        out["content"] = filtered
        out["original_length"] = len(content)
        out["filter"] = {"query": query, **stats}
    return apply_window(out, start_index, effective_limit if effective_limit else max_length)


class _InflightFetch:
    """单飞抓取共享状态：leader 执行，followers 等待同一结果或错误。"""

    __slots__ = ("event", "result", "error", "cancelled")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: dict[str, Any] | None = None
        self.error: BaseException | None = None
        self.cancelled = False


_FETCH_INFLIGHT: dict[tuple[str, bool, str, str, bool, bool], _InflightFetch] = {}
_FETCH_INFLIGHT_LOCK = threading.Lock()
_FETCH_EPHEMERAL_KEYS = frozenset(
    {"cached", "cache_age", "cache_source", "revalidated", "not_modified", "coalesced"}
)


def _cacheable_fetch_result(result: dict[str, Any]) -> dict[str, Any]:
    """去掉一次请求的状态字段，得到可复用的原始抓取结果。"""
    return {key: value for key, value in result.items() if key not in _FETCH_EPHEMERAL_KEYS}


def _run_fetch_file(
    url: str,
    mode: str,
    compress: bool,
    timeout: int,
    max_length: int,
    start_index: int,
    use_cache: bool = True,
    respect_robots: bool | None = None,
    max_age_seconds: int = -1,
    query: str = "",
    max_tokens: int = 0,
    cancel_event: threading.Event | None = None,
    accept_html: bool | None = None,
    deadline: float | None = None,
    owner: str | None = None,
) -> dict:
    """抓取一个 URL：检查 robots.txt、按域名限速、查缓存，最后返回窗口切片结果。

    accept_html=None 时按 compress 推导：不压缩（原始内容）需要 HTML，
    压缩为 Markdown 时允许服务端内容协商返回 Markdown。
    """
    if owner is None:
        owner = current_owner()
    if cancel_event is not None and cancel_event.is_set():
        raise FetchCancelledError("抓取已取消")
    if deadline is None:
        deadline = request_deadline(
            get_runtime_setting("request_budget_seconds", MAX_REQUEST_BUDGET_SECONDS)
        )
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchTimeoutError("请求预算已耗尽，抓取已停止")
    timeout = max(1, min(timeout, int(left) or 1))
    if respect_robots is None:
        respect_robots = DEFAULT_RESPECT_ROBOTS
    _sync_runtime_cache_limits()
    if accept_html is None:
        accept_html = not compress

    def _is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    # robots 检查必须先于缓存：否则 robots 关闭时写入的缓存会绕过后续的 robots 开启请求
    if respect_robots:
        try:
            allowed = allows_with_budget(
                ROBOTS_CHECKER, url, deadline=deadline, is_cancelled=_is_cancelled
            )
        except FetchWaitCancelled as exc:
            raise FetchCancelledError(str(exc)) from exc
        except TimeoutError as exc:
            raise FetchTimeoutError("请求预算已耗尽，抓取已停止") from exc
        if not allowed:
            return {
                "success": False,
                "url": url,
                "mode": mode,
                "error": "robots.txt 禁止抓取该 URL",
                "error_code": "ROBOTS_BLOCKED",
            }

    if cancel_event is not None and cancel_event.is_set():
        raise FetchCancelledError("抓取已取消")

    # 缓存键与单飞键包含租户和 robots 设置：不同 owner 或不同 robots 策略绝不共享结果。
    cache_key = (owner, bool(respect_robots), normalize_url(url), mode, compress, accept_html)
    # -1 表示按全局 TTL（SMART3W_CACHE_TTL，默认 300s）判定新鲜度；
    # 缓存本身保留 7 天，只用于支持显式 max_age_seconds 的大值。
    effective_max_age = float(
        get_runtime_setting("cache_ttl", DEFAULT_CACHE_TTL)
        if max_age_seconds < 0
        else max_age_seconds
    )
    store = PersistentFetchCache.from_env(
        max_entries=int(get_runtime_setting("cache_max_entries", DEFAULT_CACHE_SIZE))
    )

    def _record_cache_event(name: str) -> None:
        """进程内指标始终计数；启用共享缓存时同步累计持久事件，写失败不影响抓取。"""
        record_event(name)
        if store is None:
            return
        try:
            store.record_event(name)
        except Exception as exc:  # noqa: BLE001 - 观测故障不能影响抓取主流程
            logging.getLogger("smart3w").warning("持久缓存事件写入失败，已忽略: %s", type(exc).__name__)

    _record_cache_event(EVENT_FETCH_REQUEST)
    result: dict[str, Any] | None = None
    stale_result: dict[str, Any] | None = None
    if use_cache:
        _record_cache_event(EVENT_CACHE_LOOKUP)
        cached_entry = FETCH_CACHE.get_with_age(cache_key)
        if cached_entry is not None:
            cached, age = cached_entry
            cached = cast(dict[str, Any], cached)
            if max_age_seconds != 0 and age <= effective_max_age:
                result = {
                    **cached,
                    "url": url,
                    "cached": True,
                    "cache_age": round(age, 3),
                    "cache_source": "memory",
                }
                _record_cache_event(EVENT_MEMORY_HIT)
            else:
                stale_result = dict(cached)
        if store is not None:
            disk_entry = store.lookup(cache_key)
            if disk_entry is not None:
                disk_raw, disk_age = disk_entry
                if result is None and max_age_seconds != 0 and disk_age <= effective_max_age:
                    result = {
                        **disk_raw,
                        "url": url,
                        "cached": True,
                        "cache_age": round(disk_age, 3),
                        "cache_source": "disk",
                    }
                    _record_cache_event(EVENT_DISK_HIT)
                elif result is None and stale_result is None:
                    stale_result = dict(disk_raw)

    if result is None:
        conditional: dict[str, str] = {}
        if (
            stale_result is not None
            and stale_result.get("success")
            and isinstance(stale_result.get("content"), str)
        ):
            etag = _safe_cache_validator(stale_result.get("etag"))
            last_modified = _safe_cache_validator(stale_result.get("last_modified"))
            if etag:
                conditional["if_none_match"] = etag
            if last_modified:
                conditional["if_modified_since"] = last_modified
            if conditional:
                _record_cache_event(EVENT_CONDITIONAL_REQUEST)

        def _execute_fetch_once() -> dict[str, Any]:
            try:
                wait_with_budget(
                    RATE_LIMITER, url, deadline=deadline, is_cancelled=_is_cancelled
                )
            except FetchWaitCancelled as exc:
                raise FetchCancelledError(str(exc)) from exc
            except TimeoutError as exc:
                raise FetchTimeoutError("请求预算已耗尽，抓取已停止") from exc
            if cancel_event is not None and cancel_event.is_set():
                raise FetchCancelledError("抓取已取消")
            acquired = FETCH_SEMAPHORE.acquire(
                timeout=min(30.0, max(0.1, deadline - time.monotonic()))
            )
            if not acquired:
                raise FetchTimeoutError("抓取并发已满，请稍后重试")
            try:
                try:
                    _record_cache_event(EVENT_UPSTREAM_FETCH)
                    raw = _do_fetch_file(
                        url, mode, compress, timeout,
                        respect_robots=respect_robots,
                        cancel_event=cancel_event,
                        accept_html=accept_html,
                        deadline=deadline,
                        conditional=conditional or None,
                    )
                except FetchCancelledError:
                    raise
                except FetchError as exc:
                    return {
                        "success": False,
                        "url": url,
                        "mode": mode,
                        "error": redact_secrets(str(exc)),
                        "error_code": exc.error_code,
                    }
            finally:
                FETCH_SEMAPHORE.release()
            if not raw.get("not_modified"):
                return raw
            _record_cache_event(EVENT_NOT_MODIFIED_304)
            if stale_result is None or not isinstance(stale_result.get("content"), str):
                return {
                    "success": False,
                    "url": url,
                    "mode": mode,
                    "method": raw.get("method"),
                    "error": "服务端返回 HTTP 304，但本地没有可用缓存正文",
                    "error_code": "FETCH_FAILED",
                }
            merged = dict(stale_result)
            merged["url"] = url
            merged["mode"] = mode
            if raw.get("method"):
                merged["method"] = raw["method"]
            for key in ("etag", "last_modified"):
                value = _safe_cache_validator(raw.get(key))
                if value:
                    merged[key] = value
            if isinstance(raw.get("effective_url"), str) and raw["effective_url"]:
                merged["effective_url"] = raw["effective_url"]
            merged["cached"] = True
            merged["revalidated"] = True
            merged["cache_age"] = 0.0
            merged["cache_source"] = "revalidated"
            _record_cache_event(EVENT_REVALIDATED)
            return merged

        # 同一 URL + 模式 + 压缩/协商方式的实际抓取合并为一次：
        # 其他并发调用等待 leader 的结果，避免重复消耗上游额度与浏览器资源。
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise FetchCancelledError("抓取已取消")
            if deadline - time.monotonic() <= 0:
                raise FetchTimeoutError("请求预算已耗尽，抓取已停止")
            with _FETCH_INFLIGHT_LOCK:
                flight = _FETCH_INFLIGHT.get(cache_key)
                leader = flight is None
                if flight is None:
                    flight = _InflightFetch()
                    _FETCH_INFLIGHT[cache_key] = flight
            if not leader:
                while not flight.event.is_set():
                    if cancel_event is not None and cancel_event.is_set():
                        raise FetchCancelledError("抓取已取消")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise FetchTimeoutError("等待同 URL 抓取超时")
                    flight.event.wait(min(0.05, remaining))
                if flight.cancelled:
                    continue
                if flight.error is not None:
                    raise flight.error
                if flight.result is None:
                    continue
                result = dict(flight.result)
                result["coalesced"] = True
                _record_cache_event(EVENT_COALESCED)
                break
            try:
                fetched = _execute_fetch_once()
                try:
                    # 单条目过大时不进缓存，避免 64 条大页面把内存/磁盘撑爆
                    if fetched.get("success") and len(str(fetched.get("content") or "")) <= MAX_CACHE_CONTENT_BYTES:
                        cache_copy = _cacheable_fetch_result(fetched)
                        FETCH_CACHE.put(cache_key, cache_copy)
                        if store is not None:
                            store.put(cache_key, cache_copy, owner=owner)
                except Exception as cache_exc:  # noqa: BLE001 - 缓存故障不能影响已成功的抓取
                    logging.getLogger("smart3w").warning("抓取缓存写入失败，已忽略: %s", redact_secrets(str(cache_exc)))
                flight.result = fetched
            except FetchCancelledError:
                flight.cancelled = True
                with _FETCH_INFLIGHT_LOCK:
                    if _FETCH_INFLIGHT.get(cache_key) is flight:
                        del _FETCH_INFLIGHT[cache_key]
                flight.event.set()
                raise
            except BaseException as exc:
                flight.error = exc
                with _FETCH_INFLIGHT_LOCK:
                    if _FETCH_INFLIGHT.get(cache_key) is flight:
                        del _FETCH_INFLIGHT[cache_key]
                flight.event.set()
                raise
            else:
                with _FETCH_INFLIGHT_LOCK:
                    if _FETCH_INFLIGHT.get(cache_key) is flight:
                        del _FETCH_INFLIGHT[cache_key]
                flight.event.set()
                result = flight.result
                break

    assert result is not None
    return _finalize_fetch_result(result, query, max_tokens, start_index, max_length)


def _compress_html_text(html: str) -> str | None:
    """把原始 HTML 压缩为 Markdown；失败返回 None，调用方回退原始内容。"""
    if not isinstance(html, str) or not html.strip():
        return None
    in_path = out_path = None
    try:
        from smart3w_core import compress_html

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".html", delete=False, encoding="utf-8", errors="replace"
        ) as handle:
            handle.write(html)
            in_path = handle.name
        fd, out_path = tempfile.mkstemp(suffix=".md")
        os.close(fd)
        if compress_html(in_path, out_path):
            return Path(out_path).read_text(encoding="utf-8", errors="replace")
        return None
    except Exception as exc:
        logging.getLogger("smart3w").warning("HTML 压缩失败，已回退原始内容: %s", redact_secrets(str(exc)))
        return None
    finally:
        if in_path:
            Path(in_path).unlink(missing_ok=True)
        if out_path:
            Path(out_path).unlink(missing_ok=True)


# 异步任务注册表：内存 + JSON 落盘；重启后未完成的任务会标记为失败。
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
JOBS_STATE_VERSION = 1
# 启动加载状态文件的大小上限：超过时只警告并忽略，避免损坏/恶意文件拖垮启动。
JOB_STATE_MAX_BYTES = 64 * 1024 * 1024
JOB_ID_MAX_LEN = 128
JOB_OWNER_MAX_LEN = 128
JOB_ERROR_MAX_LEN = 8192
JOB_MAX_KEEP = 50
# 每 owner 最多保留 JOB_MAX_KEEP 条；全局硬上限用于兜底内存（跨 owner 只淘汰已完成任务）。
JOB_MAX_TOTAL = 200
JOB_STATE_PATH = Path(
    os.getenv("SMART3W_JOB_STATE") or (Path.home() / ".smart3w" / "jobs.json")
).expanduser()
_jobs_logger = logging.getLogger("smart3w")


class JobLimitError(RuntimeError):
    """后台任务数量达到上限；调用方应提示稍后重试。"""


def _job_result_for_persist(result: object) -> object:
    """落盘前截断过大的任务结果；内存中的完整结果不受影响。"""
    if result is None:
        return None
    try:
        encoded = json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return {"result_truncated": True, "note": "结果无法序列化"}
    if len(encoded.encode("utf-8", errors="replace")) <= JOB_RESULT_MAX_BYTES:
        return result
    if isinstance(result, dict):
        clone = dict(result)
        clone.pop("log", None)
        content = clone.get("content")
        if isinstance(content, str):
            clone["content"] = content[:200_000]
            clone["content_truncated"] = True
        clone["result_truncated"] = True
        try:
            if len(json.dumps(clone, ensure_ascii=False).encode("utf-8", errors="replace")) <= JOB_RESULT_MAX_BYTES:
                return clone
        except (TypeError, ValueError):
            pass
        return {
            "result_truncated": True,
            "success": result.get("success"),
            "url": result.get("url"),
            "note": "任务结果过大，完整结果仅在内存中；重启后不可恢复",
        }
    return {"result_truncated": True, "note": "任务结果过大"}


def _job_view(job: dict, *, persist: bool = False) -> dict:
    """返回可序列化的任务快照，不暴露内部锁/线程对象。

    对外快照不包含 owner；持久化记录保留 owner 供重启恢复租户隔离。
    """
    view = {
        "job_id": job["job_id"],
        "status": job["status"],
        "created_at": job["created_at"],
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "cancel_requested": bool(job.get("cancel_requested")),
        "result": _job_result_for_persist(job.get("result")) if persist else job.get("result"),
        "error": _job_error_for_view(job.get("error")),
    }
    if persist:
        view["owner"] = job.get("owner", OWNER_LOCAL)
    return view


def _job_error_for_view(error: object) -> object:
    """脱敏并限制任务错误文本长度；非字符串保持原样（仅内存对象可能如此）。"""
    if not isinstance(error, str):
        return error
    text = redact_secrets(error)
    if len(text) > JOB_ERROR_MAX_LEN:
        suffix = "…（已截断）"
        text = text[: max(0, JOB_ERROR_MAX_LEN - len(suffix))] + suffix
    return text


def _job_timestamp(value: object) -> float | None:
    """校验时间戳为有限数值（拒绝 bool/字符串/NaN/Infinity）；无效返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sanitize_loaded_result(result: object) -> object:
    """保证加载的任务结果可严格 JSON 序列化且不超过 JOB_RESULT_MAX_BYTES。"""
    if result is None:
        return None
    encoded = None
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        pass
    if encoded is not None and len(encoded.encode("utf-8", errors="replace")) <= JOB_RESULT_MAX_BYTES:
        return result
    marker = {"result_truncated": True, "note": "任务结果无效或过大，加载时已丢弃"}
    marker_encoded = json.dumps(marker, ensure_ascii=False)
    if len(marker_encoded.encode("utf-8", errors="replace")) <= JOB_RESULT_MAX_BYTES:
        return marker
    return None




def _persist_jobs_locked() -> None:
    """把当前任务表原子写入 JOB_STATE_PATH；调用方必须已持有 JOBS_LOCK。

    写盘失败只记警告，不影响任务执行（任务结果仍可在内存查询）。
    cancel_event 等运行期对象不会写入文件。
    """
    try:
        payload = {
            "version": JOBS_STATE_VERSION,
            "jobs": [_job_view(job, persist=True) for job in JOBS.values()],
        }
        JOB_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(JOB_STATE_PATH.parent), prefix=".jobs-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, JOB_STATE_PATH)
            fsync_parent_dir(JOB_STATE_PATH.parent)
        except BaseException:
            Path(tmp_path).unlink(missing_ok=True)
            raise
    except Exception as exc:  # noqa: BLE001 - 持久化失败不能影响主流程
        _jobs_logger.warning(
            "任务状态持久化失败 path=%s error=%s",
            redact_secrets(str(JOB_STATE_PATH)),
            redact_secrets(str(exc)),
        )


def _load_jobs() -> None:
    """启动时加载任务快照；queued/running 视为已中断并标记 failed。

    状态文件不可信：读取前限制大小，只接受 JOBS_STATE_VERSION 对应的对象结构，
    逐条校验字段类型；任何解析/校验/排序异常只记 warning，不阻止服务启动。
    """
    skipped = 0
    try:
        try:
            stat_result = JOB_STATE_PATH.stat()
        except FileNotFoundError:
            return
        except OSError as exc:
            _jobs_logger.warning(
                "任务状态文件不可访问 path=%s error=%s",
                redact_secrets(str(JOB_STATE_PATH)),
                redact_secrets(str(exc)),
            )
            return
        if stat_result.st_size > JOB_STATE_MAX_BYTES:
            _jobs_logger.warning(
                "任务状态文件过大，已忽略 path=%s size=%d limit=%d",
                redact_secrets(str(JOB_STATE_PATH)),
                stat_result.st_size,
                JOB_STATE_MAX_BYTES,
            )
            return
        raw = json.loads(JOB_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            _jobs_logger.warning(
                "任务状态文件结构无效，已忽略 path=%s", redact_secrets(str(JOB_STATE_PATH))
            )
            return
        version = raw.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version != JOBS_STATE_VERSION:
            _jobs_logger.warning(
                "任务状态文件版本不受支持，已忽略 path=%s version=%r",
                redact_secrets(str(JOB_STATE_PATH)),
                version,
            )
            return
        items = raw.get("jobs")
        if not isinstance(items, list):
            _jobs_logger.warning(
                "任务状态文件 jobs 字段无效，已忽略 path=%s", redact_secrets(str(JOB_STATE_PATH))
            )
            return

        loaded: list[dict] = []
        seen_ids: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            job_id = item.get("job_id")
            if (
                not isinstance(job_id, str)
                or not job_id.strip()
                or len(job_id) > JOB_ID_MAX_LEN
                or job_id in seen_ids
            ):
                skipped += 1
                continue
            status = item.get("status")
            if status not in ("queued", "running", "completed", "failed", "cancelled"):
                skipped += 1
                continue
            created_at = _job_timestamp(item.get("created_at"))
            if created_at is None:
                skipped += 1
                continue
            started_raw = item.get("started_at")
            started_at: float | None = None
            if started_raw is not None:
                started_at = _job_timestamp(started_raw)
                if started_at is None:
                    skipped += 1
                    continue
            finished_raw = item.get("finished_at")
            finished_at: float | None = None
            if finished_raw is not None:
                finished_at = _job_timestamp(finished_raw)
                if finished_at is None:
                    skipped += 1
                    continue
            cancel_requested = item.get("cancel_requested", False)
            if not isinstance(cancel_requested, bool):
                skipped += 1
                continue
            raw_owner = item.get("owner")
            if raw_owner is None or raw_owner == "":
                owner = OWNER_LOCAL
            elif isinstance(raw_owner, str):
                owner = raw_owner.strip()
                if not owner:
                    owner = OWNER_LOCAL
                elif len(owner) > JOB_OWNER_MAX_LEN:
                    skipped += 1
                    continue
            else:
                skipped += 1
                continue
            error = item.get("error")
            if error is not None:
                if not isinstance(error, str) or len(error) > JOB_ERROR_MAX_LEN:
                    skipped += 1
                    continue
                error = _job_error_for_view(error)
            result = item.get("result")
            if result is not None:
                result = _sanitize_loaded_result(result)
            seen_ids.add(job_id)
            job = {
                "job_id": job_id,
                "status": status,
                "created_at": created_at,
                "started_at": started_at,
                "finished_at": finished_at,
                "cancel_requested": cancel_requested,
                "owner": owner,
                "result": result,
                "error": error,
                "cancel_event": threading.Event(),
            }
            if status in ("queued", "running"):
                job["status"] = "failed"
                job["error"] = "服务重启，任务已中断，请重新提交"
                job["finished_at"] = time.time()
            loaded.append(job)
        loaded.sort(key=lambda value: value["created_at"])
        # 按 owner 分别保留最近 JOB_MAX_KEEP 条，再应用全局上限；避免启动加载时只截断全局尾部。
        kept: list[dict] = []
        per_owner: dict[str, int] = {}
        for job in reversed(loaded):
            owner = job["owner"]
            if per_owner.get(owner, 0) >= JOB_MAX_KEEP:
                continue
            if len(kept) >= JOB_MAX_TOTAL:
                break
            per_owner[owner] = per_owner.get(owner, 0) + 1
            kept.append(job)
        kept.reverse()
    except Exception as exc:  # noqa: BLE001 - 损坏的状态文件不应阻止服务启动
        _jobs_logger.warning(
            "任务状态文件读取/校验失败，已忽略 path=%s error=%s",
            redact_secrets(str(JOB_STATE_PATH)),
            redact_secrets(str(exc)),
        )
        return
    if skipped:
        _jobs_logger.warning(
            "任务状态文件包含 %d 个无效条目，已忽略 path=%s",
            skipped,
            redact_secrets(str(JOB_STATE_PATH)),
        )
    with JOBS_LOCK:
        for job in kept:
            JOBS[job["job_id"]] = job
        _persist_jobs_locked()


def _new_job(owner: str | None = None) -> dict[str, Any]:
    """创建并登记一个后台任务；owner 用于租户隔离。"""
    job: dict[str, Any] = {
        "job_id": uuid.uuid4().hex,
        "owner": owner or current_owner(),
        "status": "queued",
        "created_at": time.time(),
        "cancel_requested": False,
        "cancel_event": threading.Event(),
    }
    with JOBS_LOCK:
        # 每 owner 独立配额：只淘汰该 owner 自己最早完成的任务，其他租户无法挤占。
        owner = job["owner"]
        def _finished_for(owner_filter: str | None = None) -> list[str]:
            return [
                key for key, value in JOBS.items()
                if (owner_filter is None or value.get("owner") == owner_filter)
                and value.get("status") in ("completed", "failed", "cancelled")
            ]

        own_finished = _finished_for(owner)
        while sum(1 for value in JOBS.values() if value.get("owner") == owner) >= JOB_MAX_KEEP and own_finished:
            JOBS.pop(own_finished.pop(0), None)
        if sum(1 for value in JOBS.values() if value.get("owner") == owner) >= JOB_MAX_KEEP:
            raise JobLimitError(f"后台任务数量已达上限 {JOB_MAX_KEEP}，请稍后重试")
        # 全局兜底：只在总量达到硬上限时淘汰任意 owner 最早完成的任务。
        any_finished = _finished_for()
        while len(JOBS) >= JOB_MAX_TOTAL and any_finished:
            JOBS.pop(any_finished.pop(0), None)
        if len(JOBS) >= JOB_MAX_TOTAL:
            raise JobLimitError("后台任务总量已达服务上限，请稍后重试")
        JOBS[job["job_id"]] = job
        _persist_jobs_locked()
    return job


def _run_job(job: dict, target, *args, **kwargs) -> None:
    """后台线程入口：执行目标函数并记录结果/异常。"""
    with JOBS_LOCK:
        job["status"] = "running"
        job["started_at"] = time.time()
        _persist_jobs_locked()
    # 后台线程不继承请求的 ContextVar：显式恢复任务 owner，避免回落到本地命名空间。
    owner_token = set_owner(str(job.get("owner") or OWNER_LOCAL))
    try:
        result = target(*args, **kwargs)
        failed = isinstance(result, dict) and result.get("success") is False
        with JOBS_LOCK:
            if job.get("cancel_requested"):
                job["status"] = "cancelled"
            elif failed:
                job["status"] = "failed"
                job["error"] = redact_secrets(str(result.get("error") or "任务返回失败")) if isinstance(result, dict) else "任务返回失败"
            else:
                job["status"] = "completed"
            job["result"] = result
            job["finished_at"] = time.time()
            _persist_jobs_locked()
    except FetchCancelledError as exc:
        with JOBS_LOCK:
            job["status"] = "cancelled"
            job["error"] = redact_secrets(str(exc))
            job["finished_at"] = time.time()
            _persist_jobs_locked()
    except BaseException as exc:  # noqa: BLE001 - 后台线程必须记录所有异常并落终态
        with JOBS_LOCK:
            job["status"] = "failed"
            job["error"] = redact_secrets(str(exc))
            job["finished_at"] = time.time()
            _persist_jobs_locked()
    finally:
        reset_owner(owner_token)


# 注意：任务状态在 main() 启动时加载（_load_jobs），避免 import 阶段产生文件副作用。

# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# MCP Tools（实现已拆分到 smart3w_mcp_tools 包；此处注册并 re-export 以保持兼容）
# ---------------------------------------------------------------------------
from smart3w_mcp_tools import (  # noqa: E402
    smart3w_cache_search,
    smart3w_crawl,
    smart3w_doctor,
    smart3w_extract,
    smart3w_fetch,
    smart3w_interact,
    smart3w_job,
    smart3w_map,
    smart3w_scholar,
    smart3w_search,
    smart3w_sitemap,
)
from smart3w_mcp_tools.crawl import _crawl_site as _crawl_site  # noqa: E402
from smart3w_mcp_tools.map import _origin_of as _origin_of  # noqa: E402
from smart3w_mcp_tools.search import _attach_search_content as _attach_search_content  # noqa: E402

for _tool in (
    smart3w_search,
    smart3w_fetch,
    smart3w_map,
    smart3w_crawl,
    smart3w_extract,
    smart3w_job,
    smart3w_interact,
    smart3w_scholar,
    smart3w_sitemap,
    smart3w_doctor,
    smart3w_cache_search,
):
    mcp.tool()(isolate_mcp_tool(wrap_mcp_tool(_tool)))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _auth_registry() -> TokenRegistry:
    """读取并校验鉴权配置；未配置 token 时返回空表，由启动流程 fail-closed。"""
    tokens = read_auth_tokens()
    validate_tokens(tokens)
    return TokenRegistry(tokens, admin_tokens=resolve_admin_tokens(tokens))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="smart3w-mcp", description="Smart3W MCP Server")
    transport = (os.getenv("MCP_TRANSPORT") or "streamable-http").strip().lower()
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=transport,
    )
    parser.add_argument("--version", action="version", version=f"smart3w {__version__}")
    args = parser.parse_args(argv)
    if args.transport not in ("stdio", "streamable-http"):
        parser.error(f"无效的 MCP_TRANSPORT: {args.transport}（可选 stdio/streamable-http）")
    path = (os.getenv("MCP_PATH") or "/mcp").strip() or "/mcp"
    _log_startup(args.transport, DEFAULT_HOST, DEFAULT_PORT, path)
    _load_jobs()
    if args.transport == "streamable-http":
        registry = _auth_registry()
        allow_insecure = allow_insecure_enabled()
        if len(registry):
            logging.getLogger("smart3w").info(
                "鉴权已启用：token 数=%d，绑定=%s", len(registry), DEFAULT_HOST
            )
        elif allow_insecure:
            logging.getLogger("smart3w").warning(
                "SMART3W_ALLOW_INSECURE 已显式启用：未配置 token，"
                "所有 MCP 请求无需鉴权（仅限本机开发，切勿暴露公网；绑定 %s）",
                DEFAULT_HOST,
            )
        else:
            raise SystemExit(
                "拒绝启动 HTTP MCP 服务：未配置 SMART3W_AUTH_TOKEN / SMART3W_AUTH_TOKENS。"
                "服务默认 fail-closed；请设置至少 16 个字符的随机 token，"
                "或仅在本机开发环境显式设置 SMART3W_ALLOW_INSECURE=1。"
            )
        rate_limit = max(1, _env_int("SMART3W_AUTH_RATE_LIMIT", 600))
        limiter = AuthRateLimiter(rate_limit)
        app = mcp.streamable_http_app(streamable_http_path=path, host=DEFAULT_HOST)
        # /ui 自带 Cookie 会话与 CSRF 校验；外层中间件仅把该前缀交给管理台，其余路径仍强制 Bearer。
        attach_webui(
            app,
            registry=registry,
            limiter=limiter,
            allow_insecure=allow_insecure,
            version=__version__,
        )
        wrapped = BearerAuthMiddleware(
            app,
            registry,
            limiter,
            version=__version__,
            allow_insecure=allow_insecure,
            delegate_prefixes=("/ui",),
            public_redirects={"/": "/ui"},
        )
        uvicorn.run(
            wrapped,
            host=DEFAULT_HOST,
            port=DEFAULT_PORT,
            log_level=(os.getenv("SMART3W_LOG_LEVEL") or "info").strip().lower(),
        )
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
