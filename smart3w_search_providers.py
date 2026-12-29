"""第三方搜索 provider 抽象。

统一 SearXNG 之外的 DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch 搜索接入。
所有 endpoint 固定；API key 来自环境变量与 WebUI 保存的 provider 配置，provider 失败由核心层决定是否 fallback。
"""

from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from typing import Any

import httpx

from smart3w_dates import normalize_published_at
from smart3w_provider_config import (
    DEFAULT_FREE_PROVIDERS,
    EXTERNAL_PROVIDER_ORDER,
    PROVIDER_ALIASES,
    PROVIDER_NAMES,
    SEARXNG,
    effective_priority_order,
    effective_searxng_instance,
    load_provider_config,
    resolve_requested_provider,
)
from smart3w_provider_health import (
    KEY_SCOPED_CATEGORIES,
    RATE_LIMIT,
    ProviderHealthStore,
    classify_provider_error,
    get_provider_health_store,
    key_fingerprint,
    parse_retry_after,
)
from smart3w_provider_meta import (
    KEYLESS_PROVIDERS,
    NEED_CONTENT_PROVIDER_ORDER,
    get_provider_meta,
    require_provider_meta,
)
from smart3w_query import ParsedQuery, parse_query
from smart3w_quota_ledger import record_quota_usage
from smart3w_time_capabilities import (
    brave_freshness,
    deepseek_time_after,
    doubao_time_range,
    exa_time_params,
    firecrawl_tbs,
    normalize_time_range,
    published_in_time_window,
    rank_chain_by_time,
    tavily_time_params,
    time_window,
    yuanbao_freshness,
)
from smart3w_url_utils import proxy_for_url

DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
EXA_SEARCH_URL = "https://api.exa.ai/search"
EXA_MCP_URL = "https://mcp.exa.ai/mcp"
FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"
YUANBAO_SEARCH_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
DOUBAO_SEARCH_URL = "https://open.feedcoopapi.com/search_api/web_search"
ANYSEARCH_SEARCH_URL = "https://api.anysearch.com/v1/search"
# 匿名连接使用独立的稳定指纹，不占用也不冒充任何真实 API key 的健康记录。
KEYLESS_KEY_ID = "<anonymous>"
EXA_SNIPPET_TEXT_CHARS = 1_500
MAX_PROVIDER_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_PROVIDER_TIMEOUT = 20
MAX_PROVIDER_TIMEOUT = 120.0
MAX_RESULT_TITLE_CHARS = 500
MAX_RESULT_SNIPPET_CHARS = 1_000
MAX_RESULT_SUMMARY_CHARS = 2_000
MAX_RESULT_CONTENT_CHARS = 20_000
MAX_DEEPSEEK_QUERY_CHARS = 128
DEEPSEEK_TIME_RANGE_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
MAX_DOUBAO_QUERY_CHARS = 100
MAX_DOUBAO_RESULTS = 50
MAX_DOUBAO_SITES = 20
MAX_DOUBAO_BLOCK_HOSTS = 5
DOUBAO_TIME_RANGES = {"day": "OneDay", "week": "OneWeek", "month": "OneMonth", "year": "OneYear"}
DOUBAO_AUTH_ERROR_CODES = frozenset({10401, 10403, 10409})
DOUBAO_QUOTA_ERROR_CODES = frozenset({10406, 10408, 10410, 10412})
DOUBAO_RATE_LIMIT_ERROR_CODES = frozenset({700429})
MAX_ANYSEARCH_RESULTS = 10
# 每次 search_external 调用可通过上下文设置单调截止时间，使同请求内的 HTTP
# 超时、多 key 轮换与多源并发请求共享同一份总预算。
_PROVIDER_DEADLINE: ContextVar[float | None] = ContextVar("smart3w_provider_deadline", default=None)
# 单次 provider 尝试的截止时间；与共享总预算分别记录，才能区分“本次尝试超时”
# 和“整次搜索总预算耗尽”，前者只影响当前 provider，后者应立即停止回退。
_PROVIDER_ATTEMPT_DEADLINE: ContextVar[float | None] = ContextVar("smart3w_provider_attempt_deadline", default=None)


def provider_timeout_seconds(provider: str) -> float:
    """读取 provider 的单次尝试超时（秒）；非法或非正值回退默认 20 秒并限制上限。

    环境变量名为 ``SMART3W_PROVIDER_TIMEOUT_<PROVIDER>``，例如
    ``SMART3W_PROVIDER_TIMEOUT_DEEPSEEK=8``、``SMART3W_PROVIDER_TIMEOUT_SEARXNG=12``。
    """
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", str(provider or "").strip()).strip("_").upper()
    raw = (os.environ.get(f"SMART3W_PROVIDER_TIMEOUT_{normalized}") or "").strip() if normalized else ""
    if not raw:
        return float(DEFAULT_PROVIDER_TIMEOUT)
    try:
        value = float(raw)
    except ValueError:
        return float(DEFAULT_PROVIDER_TIMEOUT)
    if not math.isfinite(value) or value <= 0:
        return float(DEFAULT_PROVIDER_TIMEOUT)
    return min(value, MAX_PROVIDER_TIMEOUT)


@contextmanager
def provider_search_deadline(deadline: float | None) -> Iterator[None]:
    """为当前调用上下文设置 provider 请求的共享单调截止时间（time.monotonic）。"""
    token = _PROVIDER_DEADLINE.set(deadline)
    try:
        yield
    finally:
        _PROVIDER_DEADLINE.reset(token)


@contextmanager
def provider_attempt_budget(name: str, outer_deadline: float | None = None) -> Iterator[float]:
    """为单个 provider 尝试设置超时上下文，返回实际生效的单调截止时间。

    尝试超时 = min(当前时间 + provider 单次超时, 外层共享总预算)。
    外层预算优先保留为共享截止时间，供多 key 轮换和下游请求继续共享。
    """
    existing = _PROVIDER_DEADLINE.get()
    budgets = [value for value in (existing, outer_deadline) if value is not None]
    budget = min(budgets) if budgets else None
    attempt = time.monotonic() + provider_timeout_seconds(name)
    effective = attempt if budget is None else min(budget, attempt)
    budget_token = _PROVIDER_DEADLINE.set(budget)
    attempt_token = _PROVIDER_ATTEMPT_DEADLINE.set(attempt)
    try:
        yield effective
    finally:
        _PROVIDER_ATTEMPT_DEADLINE.reset(attempt_token)
        _PROVIDER_DEADLINE.reset(budget_token)


ANYSEARCH_AUTH_ERROR_CODES = frozenset(
    {"401", "403", "unauthorized", "forbidden", "invalid_api_key", "authentication_error"}
)
ANYSEARCH_QUOTA_ERROR_CODES = frozenset(
    {"402", "quota_exceeded", "insufficient_quota", "insufficient_balance", "payment_required"}
)
ANYSEARCH_RATE_LIMIT_ERROR_CODES = frozenset({"429", "rate_limit", "rate_limit_exceeded", "too_many_requests"})


class ProviderError(RuntimeError):
    """provider 调用失败；retryable 只影响 fallback 决策，不代表可无限重试。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROVIDER_ERROR",
        retryable: bool = True,
        status: int = 0,
        retry_after: float | None = None,
        provider_code: str = "",
        provider_message: str = "",
        category: str = "",
        request_id: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after
        self.provider_code = provider_code
        # provider 返回的错误说明只用于本地分类，不写入日志、状态文件或异常文本。
        self.provider_message = provider_message
        self.category = category
        self.request_id = request_id
        self.health: dict[str, Any] | None = None


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit]


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    summary: str = ""
    content: str = ""
    score: float = 0.0
    provider: str = ""
    provider_rank: int = 0
    access_mode: str = "authenticated"
    published_at: str = ""
    published_at_source: str = ""
    authority: int | None = None
    site_name: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "title": _clip(self.title, MAX_RESULT_TITLE_CHARS),
            "url": self.url,
            "snippet": _clip(self.snippet, MAX_RESULT_SNIPPET_CHARS),
            "score": self.score,
            "provider": self.provider,
            "provider_rank": self.provider_rank,
            "access_mode": self.access_mode or "authenticated",
            "engines": [self.provider] if self.provider else [],
        }
        if self.summary:
            data["summary"] = _clip(self.summary, MAX_RESULT_SUMMARY_CHARS)
        if self.content:
            data["content"] = _clip(self.content, MAX_RESULT_CONTENT_CHARS)
        if self.published_at:
            data["published_at"] = self.published_at
            data["published_at_source"] = self.published_at_source or self.provider
        if self.authority is not None:
            data["authority"] = self.authority
        if self.site_name:
            data["site_name"] = self.site_name
        data.update(self.extra)
        return data


class SearchProvider:
    name = "base"
    key_envs: tuple[str, ...] = ()
    multi_key_envs: tuple[str, ...] = ()
    base_url = ""
    keyless_capable = False
    access_modes: tuple[str, ...] = ()
    time_capable = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """按 provider name 从 smart3w_provider_meta 注入密钥环境变量与访问档等声明。"""
        super().__init_subclass__(**kwargs)
        meta = get_provider_meta(getattr(cls, "name", ""))
        if meta is None:
            return
        cls.key_envs = meta.key_envs
        cls.multi_key_envs = meta.multi_key_envs
        cls.keyless_capable = meta.keyless
        cls.access_modes = meta.access_modes
        cls.time_capable = meta.time_capable

    def available(self) -> bool:
        return bool(self.api_key()) or bool(self.keyless_capable)

    def _access_tier(self, api_key: str = "", prefer_keyless: bool = False) -> tuple[str, str]:
        """解析 dual-tier provider 的调用档位；显式 api_key 永远代表 authenticated。

        规则：显式 api_key -> authenticated；prefer_keyless -> 仅 anonymous；否则有已配置 key
        走 authenticated，无 key 时走 anonymous。调用方绝不跨档重试（不会用 key 绕过匿名配额，
        也不会在 keyed 配额/限流失败后切到匿名）。
        """
        if api_key:
            return "authenticated", api_key
        if prefer_keyless and self.keyless_capable:
            return "anonymous", ""
        key = self.api_key()
        if key:
            return "authenticated", key
        if self.keyless_capable:
            return "anonymous", ""
        raise ProviderError(f"未配置 {self.name} API key", code="MISSING_KEY", retryable=False)

    def api_key(self) -> str:
        keys = self.api_keys()
        return keys[0] if keys else ""

    def api_keys(self) -> list[str]:
        """环境变量优先、WebUI 保存的密钥在后；去重并支持逗号/分号/换行分隔。"""
        keys: list[str] = []
        for env_name in (*self.multi_key_envs, *self.key_envs):
            raw = os.environ.get(env_name) or ""
            for part in re.split(r"[\r\n,;]+", raw):
                value = part.strip()
                if value and value not in keys:
                    keys.append(value)
        config = load_provider_config(strict=False)
        for value in config.get("keys", {}).get(self.name, []):
            if isinstance(value, str) and value and value not in keys:
                keys.append(value)
        return keys

    def search(
        self,
        query: str,
        parsed: ParsedQuery,
        count: int,
        language: str,
        time_range: str,
        need_content: bool,
        intent: str = "",
        api_key: str = "",
        prefer_keyless: bool = False,
    ) -> list[SearchResult]:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available(),
            "keyless": bool(self.keyless_capable),
            "access_modes": provider_access_modes(self.name),
            "key_env": list(self.key_envs),
            "multi_key_env": list(self.multi_key_envs),
            "key_count": len(self.api_keys()),
            "base_url": self.base_url,
        }


def anonymous_fingerprint(name: str) -> str:
    """返回 provider 匿名档的稳定健康指纹（不暴露也不等价于任何真实 key 指纹）。"""
    return key_fingerprint(str(name or "").strip().lower(), KEYLESS_KEY_ID)


def provider_anonymous_fingerprint(name: str) -> str:
    """公开 API：provider 匿名档指纹；所有 provider 都返回确定值。"""
    return anonymous_fingerprint(name)


def provider_keyless_capable(name: str) -> bool:
    """公开 API：provider 是否支持无 key 的匿名访问档。"""
    meta = get_provider_meta(name)
    return bool(meta is not None and meta.keyless)


def provider_access_modes(name: str) -> list[str]:
    """公开 API：provider 支持的访问档位；dual-tier 同时列出 anonymous 与 authenticated。"""
    meta = get_provider_meta(name)
    return list(meta.access_modes) if meta is not None else []


def provider_cooling_info(
    name: str,
    health: ProviderHealthStore | None = None,
    *,
    prefer_keyless: bool = False,
    access_mode: str | None = None,
) -> dict[str, Any] | None:
    """返回 provider 当前访问档位是否处于冷却，供路由/融合选源提前避开。

    与 search_external 的档位判定一致：显式 access_mode 优先；否则 keyless
    provider 在 prefer_keyless 或没有配置密钥时看匿名指纹，其余有密钥时看全部
    密钥指纹。只读，不修改健康状态，也不返回任何密钥。"""
    normalized = str(name or "").strip().lower()
    store = health if health is not None else get_provider_health_store()
    if normalized == SEARXNG:
        return store.cooldown_info(normalized, anonymous_fingerprint(normalized))
    provider = PROVIDERS.get(normalized)
    if provider is None:
        return None
    keys = provider.api_keys()
    mode = str(access_mode or "").strip().lower()
    if mode not in ("anonymous", "authenticated"):
        if provider.keyless_capable and (prefer_keyless or not keys):
            mode = "anonymous"
        elif keys:
            mode = "authenticated"
        elif provider.keyless_capable:
            mode = "anonymous"
        else:
            return None
    if mode == "anonymous":
        if not provider.keyless_capable:
            return None
        return store.cooldown_info(normalized, anonymous_fingerprint(normalized))
    if not keys:
        return None
    key_ids = [key_fingerprint(normalized, key) for key in keys]
    if store.candidate_keys(normalized, key_ids):
        return None
    return store.cooling_summary(normalized, key_ids) or {
        "category": RATE_LIMIT,
        "retry_after_seconds": 1.0,
        "cooldown_until": None,
    }


ERROR_BODY_READ_LIMIT = 16 * 1024


def _read_error_body(response: Any) -> bytes:
    """有界读取非 2xx 响应体，仅用于提取错误类型；失败时按无响应体处理。"""
    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in response.iter_bytes():
            if not isinstance(chunk, (bytes, bytearray)):
                continue
            room = ERROR_BODY_READ_LIMIT - total
            if room <= 0:
                break
            piece = bytes(chunk[:room])
            chunks.append(piece)
            total += len(piece)
            if total >= ERROR_BODY_READ_LIMIT:
                break
    except Exception:  # noqa: BLE001 - 错误分类是尽力而为，不能掩盖原始 HTTP 失败
        pass
    return b"".join(chunks)


def _clean_provider_code(value: Any) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    return re.sub(r"[^a-zA-Z0-9_.:-]", "", str(value))[:64].lower()


def _provider_error_details(raw: bytes) -> tuple[str, str]:
    """从上游错误响应中尽量提取结构化 code 与简短 message，供健康分类使用。"""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return "", ""
    message = ""
    code = ""
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if not isinstance(error, dict):
            # 腾讯云 API 3.0 风格：业务错误位于 Response.Error。
            nested = payload.get("Response")
            if isinstance(nested, dict):
                error = nested.get("Error")
        if isinstance(error, dict):
            code = _clean_provider_code(
                error.get("code")
                or error.get("Code")
                or error.get("type")
                or error.get("status")
                or error.get("error_code")
            )
            message = error.get("message") or error.get("Message") or error.get("detail") or error.get("msg") or ""
        elif isinstance(error, str):
            code = _clean_provider_code(error if len(error) <= 64 and " " not in error else "")
            message = error
        if not code:
            code = _clean_provider_code(payload.get("code") or payload.get("error_code") or payload.get("errorCode"))
        if not message:
            message = payload.get("message") or payload.get("detail") or payload.get("msg") or ""
        if not isinstance(message, str):
            message = (
                json.dumps(message, ensure_ascii=False)[:400] if isinstance(message, (dict, list)) else str(message)
            )
    else:
        message = text
    return code, re.sub(r"\s+", " ", message).strip()[:300]


def _body_retry_after(raw: bytes) -> float | None:
    """部分 provider（如 OpenAlex）在错误 JSON 中用 retryAfter 返回等待秒数。"""
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("retryAfter", "retry_after"):
        if key not in payload:
            continue
        value = payload.get(key)
        # 只接受有限的非负数字；布尔和负数不是等待时间。
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parsed = parse_retry_after(value)
            if parsed is not None:
                return parsed
    return None


# 复用 provider HTTP 客户端：按 (Client 工厂, 代理, 目标源, 请求头摘要) 隔离连接池。
# 请求头摘要覆盖鉴权头，不同 API key 不共享 cookie jar；跨 provider 也不会混用连接。
_PROVIDER_CLIENT_CACHE_MAX = 16
_PROVIDER_CLIENTS_LOCK = threading.Lock()


class _ProviderClientEntry:
    """池中一个客户端；in_use 计数防止淘汰/关闭时打断在途请求。"""

    __slots__ = ("client", "in_use", "retired")

    def __init__(self, client: Any) -> None:
        self.client = client
        self.in_use = 0
        self.retired = False


_PROVIDER_CLIENTS: OrderedDict[tuple[Any, ...], _ProviderClientEntry] = OrderedDict()


def _close_provider_client_quietly(client: Any) -> None:
    close = getattr(client, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:  # noqa: BLE001 - 关闭失败不应影响请求结果或后续清理
        pass


def _provider_client_key(url: str, proxy: str | None, headers: dict[str, str] | None) -> tuple[Any, ...] | None:
    """客户端隔离键：仅供绝对 URL 复用；凭据头只以摘要形式参与键，不落原值。"""
    parts = urllib.parse.urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    header_items = sorted((str(name).lower(), str(value)) for name, value in (headers or {}).items())
    header_digest = hashlib.sha256(json.dumps(header_items, ensure_ascii=False).encode("utf-8")).hexdigest()
    return (httpx.Client, proxy or "", parts.scheme.lower(), parts.netloc.lower(), header_digest)


def _release_provider_client(entry: _ProviderClientEntry) -> None:
    should_close = False
    with _PROVIDER_CLIENTS_LOCK:
        entry.in_use -= 1
        if entry.retired and entry.in_use == 0:
            should_close = True
    if should_close:
        _close_provider_client_quietly(entry.client)


def close_provider_clients() -> None:
    """关闭池中空闲的 provider 客户端；在途请求归还时关闭各自客户端，后续请求重新创建。"""
    stale: list[_ProviderClientEntry] = []
    with _PROVIDER_CLIENTS_LOCK:
        while _PROVIDER_CLIENTS:
            _, entry = _PROVIDER_CLIENTS.popitem(last=False)
            entry.retired = True
            if entry.in_use == 0:
                stale.append(entry)
    for old in stale:
        _close_provider_client_quietly(old.client)


atexit.register(close_provider_clients)


@contextmanager
def _provider_client(
    url: str,
    proxy: str | None,
    headers: dict[str, str] | None,
    timeout: float,
) -> Iterator[Any]:
    """借出一个 provider 客户端：命中复用连接，未命中按原参数新建；归还时只释放租约。"""
    key = _provider_client_key(url, proxy, headers)
    if key is None:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            proxy=proxy,
        ) as client:
            yield client
        return
    stale: list[_ProviderClientEntry] = []
    with _PROVIDER_CLIENTS_LOCK:
        entry = _PROVIDER_CLIENTS.get(key)
        if entry is not None and not entry.retired:
            _PROVIDER_CLIENTS.move_to_end(key)
        else:
            client = httpx.Client(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                proxy=proxy,
            )
            entry = _ProviderClientEntry(client)
            if len(_PROVIDER_CLIENTS) >= _PROVIDER_CLIENT_CACHE_MAX:
                _, oldest = _PROVIDER_CLIENTS.popitem(last=False)
                oldest.retired = True
                if oldest.in_use == 0:
                    stale.append(oldest)
            _PROVIDER_CLIENTS[key] = entry
        entry.in_use += 1
    for old in stale:
        _close_provider_client_quietly(old.client)
    try:
        yield entry.client
    finally:
        _release_provider_client(entry)


def _request_text(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = DEFAULT_PROVIDER_TIMEOUT,
) -> tuple[int, str]:
    """请求固定 provider endpoint，流式读取并限制响应大小，返回解码文本（供 JSON/SSE 使用）。"""
    chunks: list[bytes] = []
    # 与抓取路径共用同一套选择逻辑：SMART3W_PROXY_URL 优先于标准代理变量，
    # NO_PROXY 命中则直连。关闭 trust_env 避免 httpx 重复解析方括号 IPv6 的 NO_PROXY。
    proxy = proxy_for_url(url)
    budget_deadline = _PROVIDER_DEADLINE.get()
    attempt_deadline = _PROVIDER_ATTEMPT_DEADLINE.get()
    deadlines = [value for value in (budget_deadline, attempt_deadline) if value is not None]
    deadline = min(deadlines) if deadlines else None
    # 截止时间同时受总预算与单次尝试约束时，由更早到期的那个决定错误语义。
    budget_limited = budget_deadline is not None and (attempt_deadline is None or budget_deadline <= attempt_deadline)

    def deadline_error(reading: bool = False) -> ProviderError:
        if budget_limited:
            return ProviderError(
                "provider 响应读取超出本次搜索总时间预算" if reading else "provider 请求超出本次搜索总时间预算",
                code="SEARCH_BUDGET_EXCEEDED",
                retryable=False,
                category="timeout",
            )
        return ProviderError(
            "provider 响应读取超过单次尝试超时" if reading else "provider 请求超过单次尝试超时",
            code="PROVIDER_TIMEOUT",
            retryable=True,
            category="timeout",
        )

    effective_timeout: float = float(timeout)
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise deadline_error()
        if effective_timeout <= 0:
            effective_timeout = remaining
        else:
            effective_timeout = min(effective_timeout, remaining)
    try:
        with _provider_client(url, proxy, headers, effective_timeout) as client:
            # 复用客户端时按本次请求的预算单独设置超时，避免沿用首次创建时的 timeout。
            with client.stream(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=effective_timeout,
            ) as response:
                status = response.status_code
                if status < 200 or status >= 300:
                    response_headers = getattr(response, "headers", None)
                    retry_after_header = response_headers.get("retry-after") if response_headers is not None else None
                    retry_after = parse_retry_after(retry_after_header)
                    raw_error = _read_error_body(response)
                    provider_code, provider_message = _provider_error_details(raw_error)
                    if retry_after is None:
                        # HTTP 头优先；缺失时再读取错误体的 retryAfter/retry_after。
                        retry_after = _body_retry_after(raw_error)
                    raise ProviderError(
                        f"{urllib.parse.urlsplit(url).hostname} 返回 HTTP {status}",
                        code=f"HTTP_{status}",
                        retryable=status in (408, 409, 425, 429) or status >= 500,
                        status=status,
                        retry_after=retry_after,
                        provider_code=provider_code,
                        provider_message=provider_message,
                    )
                total = 0
                for chunk in response.iter_bytes():
                    if deadline is not None and time.monotonic() >= deadline:
                        raise deadline_error(reading=True)
                    total += len(chunk)
                    if total > MAX_PROVIDER_RESPONSE_BYTES:
                        raise ProviderError(
                            "provider 响应超过大小上限",
                            code="RESPONSE_TOO_LARGE",
                            retryable=False,
                        )
                    chunks.append(chunk)
    except ProviderError:
        raise
    except httpx.TimeoutException as exc:
        if deadline is not None and time.monotonic() >= deadline - 0.05:
            raise deadline_error() from exc
        raise ProviderError("provider 请求超时", code="TIMEOUT", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise ProviderError("provider 网络错误", code="NETWORK_ERROR", retryable=True) from exc

    return status, b"".join(chunks).decode("utf-8", errors="replace")


def _request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = DEFAULT_PROVIDER_TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    """请求返回对象 JSON 的 provider endpoint；错误分类与响应大小限制由 _request_text 统一处理。"""
    status, text = _request_text(
        method,
        url,
        headers=headers,
        params=params,
        json_body=json_body,
        timeout=timeout,
    )
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ProviderError("provider 返回非法 JSON", code="INVALID_JSON", retryable=True) from exc
    if not isinstance(payload, dict):
        raise ProviderError("provider 返回非对象 JSON", code="INVALID_JSON", retryable=True)
    return status, payload


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _plain_text(value: object) -> str:
    """去上游摘要中的简单 HTML 标签（元宝搜索的 passage 可能带高亮标签）。"""
    text = _text(value)
    if not text:
        return ""
    return unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _score(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _results(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("results", "data", "web"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _published(value: object, source: str) -> tuple[str, str]:
    normalized = normalize_published_at(value) if isinstance(value, str) else None
    if not normalized:
        return "", ""
    return normalized, source


def _query_has_operator(query: str, operator: str) -> bool:
    return re.search(rf"(?i)(?:^|\s){re.escape(operator)}:", query) is not None


def _deepseek_language(language: str) -> str:
    """把 BCP-47 值（如 zh-CN/en_US）归一为 DeepSeek lang: 接受的主语言代码。"""
    value = (language or "").split(",")[0].strip()
    if not value:
        return ""
    return value.replace("_", "-").split("-")[0].lower()


def _deepseek_time_after(time_range: str, now: datetime | None = None) -> str:
    """DeepSeek after: 日期值；支持固定档与自定义相对时长（12h/3d/2w/2mo 等）。

    绝对 after:/before: 边界由原始 query 操作符保留，本函数只计算相对下界；
    DeepSeek 只有日期精度且无上界，因此相对/固定约束在能力矩阵中为 approximate。
    """
    token = normalize_time_range(time_range)
    if not token:
        return ""
    return deepseek_time_after(token, now=now)


def _deepseek_query(
    query: str,
    language: str,
    time_range: str,
    now: datetime | None = None,
) -> str:
    """把语言/时间范围映射为 DeepSeek 查询操作符，并保证总长不超过 128 字符。"""
    base = (query or "").strip()
    if not base:
        return ""
    suffixes: list[str] = []
    lang = _deepseek_language(language)
    if lang and not _query_has_operator(base, "lang"):
        suffixes.append(f"lang:{lang}")
    after = _deepseek_time_after(time_range, now)
    if after and not _query_has_operator(base, "after") and not _query_has_operator(base, "before"):
        suffixes.append(f"after:{after}")
    if not suffixes:
        return _clip(base, MAX_DEEPSEEK_QUERY_CHARS)
    suffix = " ".join(suffixes)
    room = MAX_DEEPSEEK_QUERY_CHARS - len(suffix) - 1
    if room <= 0:
        return _clip(base, MAX_DEEPSEEK_QUERY_CHARS)
    return f"{_clip(base, room).rstrip()} {suffix}"


def _authority_value(value: object) -> int | None:
    """authority 合法范围 0-4；-1 或越界值表示未知，返回 None 交给本地域名规则回退。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        score = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if score < 0 or score > 4:
        return None
    return int(score)


class DeepSeekProvider(SearchProvider):
    name = "deepseek"
    base_url = DEEPSEEK_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 DeepSeek API key", code="MISSING_KEY", retryable=False)
        search_query = _deepseek_query(query or parsed.cleaned, language, time_range)
        if not search_query:
            raise ProviderError("DeepSeek query 不能为空", code="INVALID_QUERY", retryable=False)
        body: dict[str, Any] = {
            "query": search_query,
            "count": max(1, min(50, count)),
            "need_content": bool(need_content),
        }
        ori_question = _clip((intent or "").strip(), MAX_DEEPSEEK_QUERY_CHARS)
        if ori_question:
            body["ori_question"] = ori_question
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body=body,
        )
        rows: list[SearchResult] = []
        for index, item in enumerate(_results(payload)):
            url = _text(item.get("url"))
            if not url:
                continue
            published_at, published_source = _published(item.get("date"), "deepseek")
            snippet = _text(item.get("snippet"))
            summary = _text(item.get("summary"))
            content = _text(item.get("content"))
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=snippet or summary or content,
                    summary=summary,
                    content=content,
                    score=_score(item.get("rerank_score")),
                    provider=self.name,
                    provider_rank=index,
                    published_at=published_at,
                    published_at_source=published_source,
                    authority=_authority_value(item.get("authority")),
                    site_name=_text(item.get("site_name")),
                )
            )
        return rows


class TavilyProvider(SearchProvider):
    name = "tavily"
    base_url = TAVILY_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        mode, key = self._access_tier(api_key, prefer_keyless)
        body: dict[str, Any] = {
            "query": parsed.cleaned or query,
            "max_results": max(1, min(20, count)),
            "include_answer": False,
            "include_raw_content": bool(need_content),
            "search_depth": "advanced" if need_content else "basic",
        }
        if parsed.sites:
            body["include_domains"] = parsed.sites
        if parsed.exclude_sites:
            body["exclude_domains"] = parsed.exclude_sites
        body.update(tavily_time_params(time_window(parsed, time_range)))
        headers = {"Content-Type": "application/json"}
        if mode == "authenticated":
            headers["Authorization"] = f"Bearer {key}"
        else:
            # Tavily 匿名档：同一 endpoint 与请求体，不带 Authorization，用专用头声明 keyless。
            headers["x-tavily-access-mode"] = "keyless"
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers=headers,
            json_body=body,
        )
        rows: list[SearchResult] = []
        for index, item in enumerate(_results(payload)):
            url = _text(item.get("url"))
            if not url:
                continue
            content = _text(item.get("raw_content")) or _text(item.get("content"))
            published_at, published_source = _published(item.get("published_date"), "tavily")
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=_text(item.get("content")),
                    summary=_text(item.get("content")),
                    content=content,
                    score=_score(item.get("score")),
                    provider=self.name,
                    provider_rank=index,
                    access_mode=mode,
                    published_at=published_at,
                    published_at_source=published_source,
                )
            )
        return rows


class BraveProvider(SearchProvider):
    name = "brave"
    base_url = BRAVE_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 Brave Search API key", code="MISSING_KEY", retryable=False)
        brave_query = parsed.cleaned or query
        if parsed.sites:
            brave_query = " ".join([brave_query, *(f"site:{site}" for site in parsed.sites)]).strip()
        params: dict[str, Any] = {
            "q": brave_query,
            "count": max(1, min(20, count)),
            "safesearch": "off",
        }
        freshness = brave_freshness(time_window(parsed, time_range))
        if freshness:
            params["freshness"] = freshness
        if language:
            params["search_lang"] = language.split(",")[0].strip()
        _, payload = _request_json(
            "GET",
            self.base_url,
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            params=params,
        )
        web = payload.get("web")
        items = web.get("results") if isinstance(web, dict) else None
        rows: list[SearchResult] = []
        for index, item in enumerate(items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            url = _text(item.get("url"))
            if not url:
                continue
            page_age = item.get("page_age")
            published_at, published_source = _published(page_age, "brave")
            profile = item.get("profile")
            site_name = _text(profile.get("name")) if isinstance(profile, dict) else ""
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=_text(item.get("description")),
                    summary=_text(item.get("description")),
                    score=0.0,
                    provider=self.name,
                    provider_rank=index,
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=site_name,
                )
            )
        return rows


def _mcp_json_values(text: str) -> list[dict[str, Any]]:
    """从 Exa MCP 的 JSON / SSE(data:) / JSONL 响应中提取 JSON-RPC 对象列表。"""
    raw = (text or "").strip()
    if not raw:
        return []
    values: list[dict[str, Any]] = []

    def append_value(obj: Any) -> bool:
        if isinstance(obj, dict):
            values.append(obj)
            return True
        if isinstance(obj, list):
            before = len(values)
            values.extend(item for item in obj if isinstance(item, dict))
            return len(values) > before
        return False

    try:
        whole = json.loads(raw)
    except ValueError:
        whole = None
    else:
        if append_value(whole):
            return values

    # SSE：空行分隔事件，事件内多个 data: 行按规范用换行拼接。
    events: list[str] = []
    pending: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            if pending:
                events.append("\n".join(pending))
                pending = []
            continue
        if line.startswith("data:"):
            data = line[5:]
            if data.startswith(" "):
                data = data[1:]
            pending.append(data)
    if pending:
        events.append("\n".join(pending))
    for event in events:
        try:
            append_value(json.loads(event))
        except ValueError:
            continue
    if values:
        return values

    # 兼容每个 data: 行各自是一个完整 JSON 对象，以及无 data: 前缀的逐行 JSON。
    candidates: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("data:"):
            candidates.append(stripped[5:].strip())
        elif stripped.startswith(("{", "[")):
            candidates.append(stripped)
    for candidate in candidates:
        try:
            append_value(json.loads(candidate))
        except ValueError:
            continue
    return values


def _exa_mcp_texts(text: str) -> list[str]:
    """解包 JSON-RPC envelope，返回 Exa MCP result.content 的文本块；协议错误抛 ProviderError。"""
    payloads = _mcp_json_values(text)
    if not payloads:
        raise ProviderError("Exa MCP 返回无法解析的响应", code="INVALID_RESPONSE", retryable=True)
    texts: list[str] = []
    found_result = False
    for payload in payloads:
        error = payload.get("error")
        if error:
            code = ""
            message = ""
            if isinstance(error, dict):
                code = str(error.get("code") or error.get("type") or "")
                message = str(error.get("message") or "")
            elif isinstance(error, str):
                message = error
            raise ProviderError(
                "Exa MCP 返回 JSON-RPC 错误" + (f"（{code}）" if code else ""),
                code="EXA_MCP_ERROR",
                retryable=False,
                provider_code=_clean_provider_code(code),
                provider_message=message[:300],
            )
        result = payload.get("result")
        if not isinstance(result, dict):
            # 兼容非 JSON-RPC 包装但直接返回 MCP result 内容的 JSON 响应。
            if isinstance(payload.get("content"), list):
                result = payload
            else:
                continue
        found_result = True
        blocks = result.get("content")
        block_texts: list[str] = []
        if isinstance(blocks, list):
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    block_texts.append(block["text"])
                elif isinstance(block, str):
                    block_texts.append(block)
        if result.get("isError"):
            detail = " ".join(part.strip() for part in block_texts if part.strip())[:300]
            raise ProviderError(
                "Exa MCP 工具返回错误",
                code="EXA_MCP_TOOL_ERROR",
                retryable=False,
                provider_message=detail,
            )
        texts.extend(block_texts)
    if not found_result:
        raise ProviderError("Exa MCP 响应缺少 result", code="INVALID_RESPONSE", retryable=True)
    return texts


def _parse_exa_mcp_rows(text: str, need_content: bool) -> list[SearchResult]:
    """解析 Exa MCP 文本结果（Title/URL/Published/Highlights 块）为 SearchResult。"""
    rows: list[SearchResult] = []
    for block in _exa_mcp_texts(text):
        if "Title:" not in block and "URL:" not in block:
            continue
        for chunk in re.split(r"(?m)^(?=Title:\s*)", block):
            fields: dict[str, str] = {}
            current = ""
            for raw_line in chunk.splitlines():
                line = raw_line.rstrip()
                match = re.match(
                    r"^(Title|URL|Published|Published Date|Date|Author|Highlights|Text|Summary|Score):\s?(.*)$",
                    line,
                    re.I,
                )
                if match:
                    key = match.group(1).lower()
                    if key in {"published date", "date"}:
                        key = "published"
                    elif key == "summary":
                        key = "text"
                    current = key
                    fields[key] = match.group(2)
                elif current:
                    previous = fields.get(current, "")
                    fields[current] = (previous + "\n" + line) if previous else line
            url = _text(fields.get("url"))
            if not url:
                continue
            published_at, published_source = _published(fields.get("published", ""), "exa")
            highlights = _text(fields.get("highlights", ""))
            text_body = _text(fields.get("text", ""))
            snippet = highlights or text_body
            summary = text_body or highlights
            content = text_body or (highlights if need_content else "")
            rows.append(
                SearchResult(
                    title=_text(fields.get("title")) or url,
                    url=url,
                    snippet=snippet,
                    summary=summary,
                    content=content,
                    score=_score(fields.get("score")),
                    provider="exa",
                    provider_rank=len(rows),
                    access_mode="anonymous",
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(fields.get("author", "")),
                )
            )
    return rows


class ExaProvider(SearchProvider):
    name = "exa"
    base_url = EXA_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        mode, key = self._access_tier(api_key, prefer_keyless)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("Exa query 不能为空", code="INVALID_QUERY", retryable=False)
        window = time_window(parsed, time_range)
        if mode == "anonymous":
            return self._search_anonymous(search_query, window, count, need_content)
        text_limit = MAX_RESULT_CONTENT_CHARS if need_content else EXA_SNIPPET_TEXT_CHARS
        body: dict[str, Any] = {
            "query": search_query,
            "numResults": max(1, min(100, count)),
            "contents": {"text": {"maxCharacters": text_limit}},
        }
        if parsed.sites:
            body["includeDomains"] = parsed.sites
        if parsed.exclude_sites:
            body["excludeDomains"] = parsed.exclude_sites
        body.update(exa_time_params(window))
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body=body,
        )
        rows: list[SearchResult] = []
        for index, item in enumerate(_results(payload)):
            url = _text(item.get("url"))
            if not url:
                continue
            text = _text(item.get("text"))
            highlights = item.get("highlights")
            highlight_text = (
                "\n".join(part for part in (_text(entry) for entry in highlights) if part)
                if isinstance(highlights, list)
                else ""
            )
            published_at, published_source = _published(item.get("publishedDate"), "exa")
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=highlight_text or text,
                    summary=text or highlight_text,
                    content=text,
                    score=_score(item.get("score")),
                    provider=self.name,
                    provider_rank=index,
                    access_mode=mode,
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(item.get("author")),
                )
            )
        return rows

    def _search_anonymous(
        self,
        search_query: str,
        window: Any,
        count: int,
        need_content: bool,
    ) -> list[SearchResult]:
        """Exa 公共 MCP 匿名档：tools/call web_search_exa；无日期参数，仅客户端后过滤。"""
        rpc_body = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000),
            "method": "tools/call",
            "params": {
                "name": "web_search_exa",
                "arguments": {"query": search_query, "numResults": max(1, min(100, count))},
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        _, text = _request_text("POST", EXA_MCP_URL, headers=headers, json_body=rpc_body)
        rows = _parse_exa_mcp_rows(text, need_content)
        if window is not None and window.active:
            # MCP 没有 startPublishedDate/endPublishedDate；仅用结果日期后过滤，无日期结果无法确认，丢弃。
            rows = [row for row in rows if published_in_time_window(row.published_at, window)]
            for index, row in enumerate(rows):
                row.provider_rank = index
        return rows


class FirecrawlProvider(SearchProvider):
    name = "firecrawl"
    base_url = FIRECRAWL_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        mode, key = self._access_tier(api_key, prefer_keyless)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("Firecrawl query 不能为空", code="INVALID_QUERY", retryable=False)
        body: dict[str, Any] = {
            "query": search_query,
            "limit": max(1, min(100, count)),
        }
        # Firecrawl v2 的 includeDomains 与 excludeDomains 互斥；同时出现时优先包含。
        if parsed.sites:
            body["includeDomains"] = parsed.sites
        elif parsed.exclude_sites:
            body["excludeDomains"] = parsed.exclude_sites
        tbs = firecrawl_tbs(time_window(parsed, time_range))
        if tbs:
            body["tbs"] = tbs
        if need_content:
            body["scrapeOptions"] = {"formats": [{"type": "markdown"}]}
        headers = {"Content-Type": "application/json"}
        if mode == "authenticated":
            headers["Authorization"] = f"Bearer {key}"
        try:
            _, payload = _request_json(
                "POST",
                self.base_url,
                headers=headers,
                json_body=body,
            )
        except ProviderError as exc:
            if mode == "anonymous":
                # 匿名档受出口 IP 配额/Bot 限制：403 归为 bot_wall（300s 冷却），429 归为 rate_limit。
                # 只修改匿名调用产生的异常，并确保不带任何 key 信息。
                if exc.status == 403:
                    exc.category = "bot_wall"
                    exc.retryable = True
                elif exc.status == 429:
                    exc.category = "rate_limit"
                    exc.retryable = True
            raise
        data = payload.get("data")
        items: list[Any] = []
        if isinstance(data, dict):
            web = data.get("web")
            if isinstance(web, list):
                items = web
        elif isinstance(data, list):
            items = data
        rows: list[SearchResult] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            url = _text(item.get("url"))
            if not url:
                continue
            description = _text(item.get("description"))
            markdown = _text(item.get("markdown")) or _text(item.get("content"))
            raw_metadata = item.get("metadata")
            metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
            published_raw = (
                item.get("publishedDate")
                or item.get("publishedTime")
                or metadata.get("publishedTime")
                or metadata.get("publishedDate")
                or metadata.get("date")
            )
            published_at, published_source = _published(published_raw, "firecrawl")
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=description or markdown,
                    summary=description or markdown,
                    content=markdown,
                    score=_score(item.get("score")),
                    provider=self.name,
                    provider_rank=index,
                    access_mode=mode,
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(metadata.get("siteName")) or _text(metadata.get("site_name")),
                )
            )
        return rows


def _raise_yuanbao_error(error: dict[str, Any]) -> None:
    raw_code = _text(error.get("Code")) or _text(error.get("code"))
    raw_message = _text(error.get("Message")) or _text(error.get("message"))
    provider_code = _clean_provider_code(raw_code)
    normalized_code = raw_code.lower()
    if normalized_code.startswith(("authfailure", "unauthorizedoperation", "resourcenotfound")):
        status, category, retryable = 403, "auth", False
    elif normalized_code.startswith(("resourceunavailable", "limitexceeded", "resourceinsufficient")):
        status, category, retryable = 402, "quota", False
    elif normalized_code.startswith("requestlimitexceeded"):
        status, category, retryable = 429, "rate_limit", True
    else:
        status, category, retryable = 502, "server_error", True
    raise ProviderError(
        f"元宝搜索返回错误（{provider_code or 'unknown'}）",
        code=f"HTTP_{status}",
        retryable=retryable,
        status=status,
        provider_code=provider_code,
        provider_message=raw_message[:300],
        category=category,
    )


class YuanbaoProvider(SearchProvider):
    name = "yuanbao"
    base_url = YUANBAO_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置元宝搜索 API key", code="MISSING_KEY", retryable=False)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("元宝搜索 query 不能为空", code="INVALID_QUERY", retryable=False)
        limit = max(1, min(50, count))
        # SearchPro 的 Cnt 仅支持 10/20/30/40/50；取能覆盖请求量的最小值，返回后按 limit 截断。
        cnt = min(50, ((limit + 9) // 10) * 10)
        body: dict[str, Any] = {"Query": search_query, "Cnt": cnt}
        if len(parsed.sites) == 1:
            body["Site"] = parsed.sites[0]
        elif parsed.exclude_sites:
            body["Site"] = "exclude:" + "|".join(parsed.exclude_sites[:5])
        # Freshness 仅支持 d1/d7/m1/y1；自定义/绝对窗口按能力层 best-fit 固定桶近似，不传原始值。
        freshness = yuanbao_freshness(time_window(parsed, time_range))
        if freshness:
            body["Freshness"] = freshness
        if need_content:
            body["NeedContent"] = True
        try:
            _, payload = _request_json(
                "POST",
                self.base_url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json_body=body,
            )
        except ProviderError as exc:
            nested_code = exc.provider_code or ""
            if nested_code.startswith(
                (
                    "authfailure",
                    "unauthorizedoperation",
                    "resourcenotfound",
                    "resourceunavailable",
                    "limitexceeded",
                    "resourceinsufficient",
                    "requestlimitexceeded",
                )
            ):
                _raise_yuanbao_error({"Code": nested_code, "Message": exc.provider_message})
            raise
        response = payload.get("Response")
        if not isinstance(response, dict):
            raise ProviderError("元宝搜索返回无效响应", code="INVALID_RESPONSE", retryable=True)
        error = response.get("Error")
        if isinstance(error, dict) and error:
            _raise_yuanbao_error(error)
        pages = response.get("Pages")
        if not isinstance(pages, list):
            raise ProviderError("元宝搜索返回无效响应", code="INVALID_RESPONSE", retryable=True)
        rows: list[SearchResult] = []
        for raw in pages:
            if len(rows) >= limit:
                break
            item: Any = raw
            if isinstance(raw, str):
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
            if not isinstance(item, dict):
                continue
            url = _text(item.get("url"))
            if not url:
                continue
            title = _text(item.get("title")) or url
            passage = _plain_text(item.get("passage"))
            content = _text(item.get("content"))
            snippet = passage if passage and passage != title else (content or passage)
            published_at, published_source = _published(item.get("date"), "yuanbao")
            rows.append(
                SearchResult(
                    title=title,
                    url=url,
                    snippet=snippet,
                    summary=passage,
                    content=content,
                    score=_score(item.get("score")),
                    provider=self.name,
                    provider_rank=len(rows),
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(item.get("site")),
                )
            )
        # 上游已确认成功（HTTP 与业务响应均有效）；无论解析出多少条都计一次免费额度用量。
        record_quota_usage(self.name)
        return rows


def _doubao_error_number(error: dict[str, Any]) -> int:
    """提取豆包错误码数字（优先 CodeN，其次数字形式的 Code）。"""
    numeric = 0
    raw = error.get("CodeN")
    if not isinstance(raw, bool):
        if isinstance(raw, int):
            numeric = raw
        elif isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
            numeric = int(raw.strip())
    if not numeric:
        raw_code = _text(error.get("Code"))
        if raw_code.lstrip("-").isdigit():
            numeric = int(raw_code)
    return numeric


def _raise_doubao_error(error: dict[str, Any]) -> None:
    """HTTP 2xx 但响应内嵌错误时，按豆包错误码映射为可被健康分类识别的 ProviderError。"""
    raw_code = _text(error.get("Code"))
    raw_message = _text(error.get("Message")) or _text(error.get("message"))
    numeric = _doubao_error_number(error)
    provider_code = _clean_provider_code(numeric if numeric else raw_code)
    if numeric in DOUBAO_AUTH_ERROR_CODES:
        status, category, retryable = 403, "auth", False
    elif numeric in DOUBAO_QUOTA_ERROR_CODES:
        status, category, retryable = 402, "quota", False
    elif numeric in DOUBAO_RATE_LIMIT_ERROR_CODES:
        status, category, retryable = 429, "rate_limit", True
    else:
        status, category, retryable = 502, "server_error", True
    raise ProviderError(
        f"豆包搜索返回错误（{provider_code or 'unknown'}）",
        code=f"HTTP_{status}",
        retryable=retryable,
        status=status,
        provider_code=provider_code,
        provider_message=raw_message[:300],
        category=category,
    )


class DoubaoProvider(SearchProvider):
    """火山引擎豆包联网搜索（web_search）。"""

    name = "doubao"
    base_url = DOUBAO_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置豆包搜索 API key", code="MISSING_KEY", retryable=False)
        search_query = _clip((parsed.cleaned or query or "").strip(), MAX_DOUBAO_QUERY_CHARS).strip()
        if not search_query:
            raise ProviderError("豆包搜索 query 不能为空", code="INVALID_QUERY", retryable=False)
        limit = max(1, min(MAX_DOUBAO_RESULTS, count))
        filters: dict[str, Any] = {"NeedUrl": True}
        if parsed.sites:
            filters["Sites"] = "|".join(parsed.sites[:MAX_DOUBAO_SITES])
        if parsed.exclude_sites:
            filters["BlockHosts"] = "|".join(parsed.exclude_sites[:MAX_DOUBAO_BLOCK_HOSTS])
        if need_content:
            filters["NeedContent"] = True
        body: dict[str, Any] = {
            "Query": search_query,
            "SearchType": "web",
            "Count": limit,
            "Filter": filters,
        }
        # 豆包 TimeRange 支持 OneDay/OneWeek/OneMonth/OneYear 或 YYYY-MM-DD..YYYY-MM-DD；
        # 绝对双边界精确映射，自定义相对/只有 after 时换算为具体日期范围，只有 before 无法构造起点则不下发。
        mapped_range = doubao_time_range(time_window(parsed, time_range))
        if mapped_range:
            body["TimeRange"] = mapped_range
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body=body,
            timeout=DEFAULT_PROVIDER_TIMEOUT,
        )
        if not isinstance(payload, dict):
            raise ProviderError("豆包搜索返回无效响应", code="INVALID_RESPONSE", retryable=True)
        metadata = payload.get("ResponseMetadata")
        error = metadata.get("Error") if isinstance(metadata, dict) else None
        if isinstance(error, dict) and error:
            _raise_doubao_error(error)
        result = payload.get("Result")
        if result is None and isinstance(metadata, dict):
            result = metadata.get("Result")
        if not isinstance(result, dict):
            raise ProviderError("豆包搜索返回无效响应", code="INVALID_RESPONSE", retryable=True)
        raw_items = result.get("WebResults")
        if raw_items is None:
            raw_items = []
        if not isinstance(raw_items, list):
            raise ProviderError("豆包搜索返回无效响应", code="INVALID_RESPONSE", retryable=True)
        rows: list[SearchResult] = []
        for item in raw_items:
            if len(rows) >= limit:
                break
            if not isinstance(item, dict):
                continue
            url = _text(item.get("Url"))
            if not url:
                continue
            summary_text = _plain_text(item.get("Summary"))
            snippet_text = _plain_text(item.get("Snippet"))
            summary = summary_text or snippet_text
            content = summary or _text(item.get("Content"))
            published_raw = _text(item.get("PublishTime"))
            if published_raw.startswith("1970-01-01"):
                published_raw = ""
            published_at, published_source = _published(published_raw, "doubao")
            rows.append(
                SearchResult(
                    title=_text(item.get("Title")) or url,
                    url=url,
                    snippet=snippet_text or summary_text,
                    summary=summary,
                    content=content,
                    provider=self.name,
                    provider_rank=len(rows),
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(item.get("SiteName")) or _text(item.get("Site")),
                )
            )
        # 豆包搜索成功响应即消耗共享免费额度；Fetch 不在本服务内，无法在此统计。
        record_quota_usage(self.name)
        return rows


def _anysearch_safe_message(value: object, key: str = "") -> str:
    """错误信息仅保留单行短文本，并抹掉可能被上游回显的 key / Bearer 凭据。"""
    text = value if isinstance(value, str) else ""
    if key:
        text = text.replace(key, "***")
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1***", text)
    return re.sub(r"\s+", " ", text).strip()[:300]


def _raise_anysearch_error(payload: dict[str, Any], key: str = "") -> None:
    raw_code = payload.get("code")
    provider_code = _clean_provider_code(raw_code)
    message = _anysearch_safe_message(payload.get("message"), key)
    request_id = _clean_provider_code(payload.get("request_id") or "")
    if provider_code in ANYSEARCH_AUTH_ERROR_CODES:
        status, category, retryable = 403, "auth", False
    elif provider_code in ANYSEARCH_QUOTA_ERROR_CODES:
        status, category, retryable = 402, "quota", False
    elif provider_code in ANYSEARCH_RATE_LIMIT_ERROR_CODES:
        status, category, retryable = 429, "rate_limit", True
    else:
        status, category, retryable = 502, "server_error", True
    detail = f"AnySearch 返回错误（{provider_code or 'unknown'}）"
    if message:
        detail += f": {message}"
    if request_id:
        detail += f" [request_id={request_id}]"
    error = ProviderError(
        detail,
        code=f"HTTP_{status}",
        retryable=retryable,
        status=status,
        provider_code=provider_code,
        provider_message=message,
        category=category,
        request_id=request_id,
    )
    raise error


class AnySearchProvider(SearchProvider):
    """AnySearch 聚合搜索；当前接口只返回标题、链接与摘要，不包含正文。"""

    name = "anysearch"
    base_url = ANYSEARCH_SEARCH_URL

    def search(
        self, query, parsed, count, language, time_range, need_content, intent="", api_key="", prefer_keyless=False
    ):
        mode, key = self._access_tier(api_key, prefer_keyless)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("AnySearch query 不能为空", code="INVALID_QUERY", retryable=False)
        limit = max(1, min(MAX_ANYSEARCH_RESULTS, count))
        # 官方接口仅承诺 query / max_results；language、time_range、站点过滤等参数不伪造。
        body: dict[str, Any] = {"query": search_query, "max_results": limit}
        headers = {"Content-Type": "application/json"}
        if mode == "authenticated":
            headers["Authorization"] = f"Bearer {key}"
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers=headers,
            json_body=body,
            timeout=DEFAULT_PROVIDER_TIMEOUT,
        )
        if not isinstance(payload, dict):
            raise ProviderError("AnySearch 返回无效响应", code="INVALID_RESPONSE", retryable=True)
        if payload.get("code") not in (0, "0"):
            # 匿名档不持有 key，错误信息净化只处理 Bearer；不冒充任何已配置 key。
            _raise_anysearch_error(payload, key if mode == "authenticated" else "")
        data = payload.get("data")
        raw_items = data.get("results") if isinstance(data, dict) else None
        if raw_items is None:
            raw_items = []
        if not isinstance(raw_items, list):
            raise ProviderError("AnySearch 返回无效响应", code="INVALID_RESPONSE", retryable=True)
        rows: list[SearchResult] = []
        for item in raw_items:
            if len(rows) >= limit:
                break
            if not isinstance(item, dict):
                continue
            url = _text(item.get("url"))
            if not url:
                continue
            snippet = _text(item.get("snippet"))
            rows.append(
                SearchResult(
                    title=_text(item.get("title")) or url,
                    url=url,
                    snippet=snippet,
                    summary=snippet,
                    content="",
                    provider=self.name,
                    provider_rank=len(rows),
                    access_mode=mode,
                )
            )
        # AnySearch 的匿名/认证成功调用都计入同一每日本地桶。
        record_quota_usage(self.name)
        return rows


_PROVIDER_CLASSES: dict[str, type[SearchProvider]] = {
    "deepseek": DeepSeekProvider,
    "tavily": TavilyProvider,
    "brave": BraveProvider,
    "exa": ExaProvider,
    "firecrawl": FirecrawlProvider,
    "yuanbao": YuanbaoProvider,
    "doubao": DoubaoProvider,
    "anysearch": AnySearchProvider,
}
PROVIDERS: dict[str, SearchProvider] = {name: _PROVIDER_CLASSES[name]() for name in EXTERNAL_PROVIDER_ORDER}


def provider_names() -> list[str]:
    return list(PROVIDER_NAMES)


def provider_status() -> list[dict[str, Any]]:
    searxng_meta = require_provider_meta(SEARXNG)
    return [
        {
            "name": SEARXNG,
            "available": True,
            "keyless": searxng_meta.keyless,
            "access_modes": list(searxng_meta.access_modes),
            "key_env": list(searxng_meta.key_envs),
            "base_url": effective_searxng_instance(),
        },
        *[PROVIDERS[name].status() for name in EXTERNAL_PROVIDER_ORDER],
    ]


def provider_health_status(health: ProviderHealthStore | None = None) -> list[dict[str, Any]]:
    """诊断用：第三方 provider 的配置、可用 key 数与冷却状态（绝不含 key 明文）。"""
    store = health if health is not None else get_provider_health_store()
    result: list[dict[str, Any]] = []
    for name in EXTERNAL_PROVIDER_ORDER:
        provider = PROVIDERS[name]
        info = provider.status()
        ids = [key_fingerprint(name, key) for key in provider.api_keys()]
        if not ids and provider.keyless_capable:
            # 未配置真实 key 时诊断的是匿名档健康：使用独立匿名指纹，不报 not_configured。
            ids = [anonymous_fingerprint(name)]
        info["health"] = (
            store.status(name, ids)
            if ids
            else {
                "provider": name,
                "state": "not_configured",
                "configured_keys": 0,
                "ready_keys": 0,
                "cooling_keys": 0,
                "keys": [],
            }
        )
        result.append(info)
    return result


def _configured_chain(value: str) -> list[str]:
    names: list[str] = []
    for raw in value.split(","):
        name = raw.strip().lower()
        if not name:
            continue
        alias = PROVIDER_ALIASES.get(name, name)
        if alias in PROVIDER_NAMES:
            names.append(alias)
    return names


def free_provider_chain() -> list[str]:
    """返回用户声明的免费优先清单（默认仅自托管 SearXNG）。

    这里只表示显式声明的顺序；resolve_chain('free') 还会自动追加 keyless-capable
    provider（匿名免费档），无需用户手工配置这些 provider。
    """
    config = load_provider_config(strict=False)
    if config.get("free_order") is not None:
        return list(config["free_order"])
    raw = os.environ.get("SMART3W_SEARCH_FREE_PROVIDERS", "")
    names = _configured_chain(raw) if raw.strip() else []
    return names or list(DEFAULT_FREE_PROVIDERS)


def _auto_chain(
    parsed: ParsedQuery,
    need_content: bool,
    engines: str,
    categories: str,
    time_range: str = "",
) -> list[str]:
    if engines.strip() or categories.strip():
        return [SEARXNG, *EXTERNAL_PROVIDER_ORDER]
    if parsed.sites or parsed.exclude_sites or parsed.language or parsed.after or parsed.before:
        chain = [*EXTERNAL_PROVIDER_ORDER, SEARXNG]
    elif need_content:
        chain = list(NEED_CONTENT_PROVIDER_ORDER)
    else:
        chain = [*EXTERNAL_PROVIDER_ORDER, SEARXNG]
    if time_window(parsed, time_range) is not None:
        # auto 且无显式引擎/分类约束时，把有时间过滤能力的 provider 排在前面（同档保持原顺序）。
        return rank_chain_by_time(chain, parsed, time_range)
    return chain


def resolve_chain(
    provider: str,
    fallback: str,
    parsed: ParsedQuery,
    *,
    need_content: bool = False,
    engines: str = "",
    categories: str = "",
    time_range: str = "",
) -> tuple[list[str], list[dict[str, str]]]:
    """返回 (可尝试链, 被跳过的 provider)。显式 provider 缺失 key 或已停用时跳过并记录。

    time_range 可选：auto 模式（未指定 engines/categories 时）和 free 模式在存在有效
    时间窗口时按时间能力稳定排序；free 模式按匿名档能力排序。keyless provider 无 key
    时 available() 仍为 True，不会被“未配置 API key”跳过。
    """
    config = load_provider_config(strict=False)
    requested = resolve_requested_provider(provider)
    fallback_value = fallback.strip() if isinstance(fallback, str) else ""
    if not fallback_value:
        fallback_value = os.environ.get("SMART3W_SEARCH_FALLBACKS", "searxng")
    fallback_names = _configured_chain(fallback_value)
    priority_order = effective_priority_order(config)
    if requested in ("", "auto"):
        chain = _auto_chain(parsed, need_content, engines, categories, time_range)
    elif requested == "free":
        # 免费优先模式：先用户声明的免费清单，再自动追加所有 keyless-capable provider
        # （free 路由会 prefer_keyless=True，因此即便已配置 key 也走匿名档），然后才按
        # 调用方 fallback 和 WebUI 顺序追加其余 provider；全程去重。
        chain = list(dict.fromkeys(free_provider_chain()))
        for name in EXTERNAL_PROVIDER_ORDER:
            if name in KEYLESS_PROVIDERS and name not in chain:
                chain.append(name)
        for name in (*fallback_names, *priority_order):
            if name not in chain:
                chain.append(name)
        if time_window(parsed, time_range) is not None:
            # free 模式对所有 keyless provider 只尝试匿名档；尤其 Exa 匿名 MCP 无日期参数，
            # 只能 approximate 后过滤，因此不能按它“有 key 时”的 exact 能力排序。
            free_modes = {name: ("anonymous" if name in KEYLESS_PROVIDERS else "authenticated") for name in chain}
            chain = rank_chain_by_time(chain, parsed, time_range, access_mode=free_modes)
    elif requested == "priority":
        # 按 WebUI 排序依次尝试；free 清单仍可叠加“免费优先”。
        chain = list(priority_order)
    else:
        chain = _configured_chain(requested) or [requested]
    for name in fallback_names:
        if name not in chain:
            chain.append(name)

    disabled = set(config.get("disabled", []))
    usable: list[str] = []
    skipped: list[dict[str, str]] = []
    for name in chain:
        if name not in PROVIDER_NAMES:
            skipped.append({"provider": name, "reason": "未知 provider"})
            continue
        if name in disabled:
            skipped.append({"provider": name, "reason": "已在 WebUI 停用"})
            continue
        if name == SEARXNG:
            if name not in usable:
                usable.append(name)
            continue
        provider_obj = PROVIDERS.get(name)
        if provider_obj is None:
            skipped.append({"provider": name, "reason": "未知 provider"})
            continue
        if not provider_obj.available():
            skipped.append({"provider": name, "reason": "未配置 API key"})
            continue
        if name not in usable:
            usable.append(name)
    return usable, skipped


def mask_api_key(value: str) -> str:
    """只展示少量首尾字符；短 key 完全不展示。"""
    if not value:
        return ""
    if len(value) < 9:
        return "********"
    if len(value) < 16:
        return f"{value[:2]}***{value[-2:]}"
    return f"{value[:4]}***{value[-4:]}"


def _provider_key_sources(name: str) -> list[tuple[str, str]]:
    """返回 (明文 key, 来源标签)，仅供服务端选择调用密钥，绝不能直接输出到 API 响应。"""
    provider = PROVIDERS.get(name)
    if provider is None:
        return []
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for env_name in (*provider.multi_key_envs, *provider.key_envs):
        raw = os.environ.get(env_name) or ""
        for part in re.split(r"[\r\n,;]+", raw):
            value = part.strip()
            if value and value not in seen:
                seen.add(value)
                items.append((value, f"环境变量 {env_name}"))
    config = load_provider_config(strict=False)
    for value in config.get("keys", {}).get(name, []):
        if isinstance(value, str) and value and value not in seen:
            seen.add(value)
            items.append((value, "WebUI 配置"))
    return items


def provider_key_entries(name: str, health: ProviderHealthStore | None = None) -> list[dict[str, Any]]:
    """WebUI 诊断用：每个 key 的指纹、掩码、来源与健康状态（不含明文）。"""
    if name == SEARXNG:
        return []
    if name not in PROVIDERS:
        raise ProviderError(f"未知 provider: {name}", code="UNKNOWN_PROVIDER", retryable=False)
    items = _provider_key_sources(name)
    store = health if health is not None else get_provider_health_store()
    ids = [key_fingerprint(name, key) for key, _ in items]
    if ids:
        health_status = store.status(name, ids)
        by_id = {str(entry.get("key_id") or ""): entry for entry in health_status.get("keys", [])}
    else:
        by_id = {}
    rows: list[dict[str, Any]] = []
    for key, label in items:
        fingerprint = key_fingerprint(name, key)
        source = "webui" if label == "WebUI 配置" else "env"
        rows.append(
            {
                "fingerprint": fingerprint,
                "masked": mask_api_key(key),
                "source": source,
                "source_label": label,
                "removable": source == "webui",
                "health": by_id.get(fingerprint, {"key_id": fingerprint, "status": "ready"}),
            }
        )
    return rows


def test_provider_connection(
    name: str,
    fingerprint: str = "",
    *,
    query: str = "OpenAI",
    health: ProviderHealthStore | None = None,
) -> dict[str, Any]:
    """真实发起一次隔离搜索验证 provider 是否可调用；绕过冷却但记录健康状态。"""
    if name not in PROVIDER_NAMES:
        raise ProviderError(f"未知 provider: {name}", code="UNKNOWN_PROVIDER", retryable=False)
    target_fingerprint = fingerprint.strip() if isinstance(fingerprint, str) else ""
    result: dict[str, Any] = {
        "provider": name,
        "success": False,
        "latency_ms": 0,
        "result_count": 0,
        "fingerprint": target_fingerprint,
        "access_mode": "",
        "category": "",
        "error_code": "",
        "status": 0,
        "message": "",
    }
    started = time.monotonic()

    def elapsed_ms() -> int:
        return max(0, int(round((time.monotonic() - started) * 1000)))

    if name == SEARXNG:
        if target_fingerprint:
            raise ProviderError("SearXNG 不使用 API Key", code="KEY_NOT_FOUND", retryable=False)
        result["access_mode"] = "anonymous"
        from smart3w_core import _search_searxng

        instance = effective_searxng_instance()
        try:
            data = _search_searxng(query, 3, instance=instance)
        except Exception:
            result.update(
                latency_ms=elapsed_ms(),
                category="unknown",
                error_code="INTERNAL_ERROR",
                message="SearXNG 调用出现内部错误",
            )
            return result
        result["latency_ms"] = elapsed_ms()
        if data.get("success"):
            result.update(
                success=True,
                result_count=int(data.get("result_count") or len(data.get("results") or [])),
                category="ok",
                status=200,
                message="调用成功",
            )
        else:
            raw_error = data.get("error") or data.get("log") or "SearXNG 请求失败"
            result.update(
                category="provider_error",
                error_code="SEARXNG_FAILED",
                message=str(raw_error)[:300],
            )
        return result

    provider = PROVIDERS[name]
    items = _provider_key_sources(name)
    anon_fp = anonymous_fingerprint(name)
    anonymous_target = bool(target_fingerprint) and target_fingerprint == anon_fp
    if anonymous_target and not provider.keyless_capable:
        raise ProviderError("找不到对应的 API Key", code="KEY_NOT_FOUND", retryable=False)
    if not items and not provider.keyless_capable:
        result.update(category="auth", error_code="MISSING_KEY", message="未配置 API Key")
        result["latency_ms"] = elapsed_ms()
        return result
    store = health if health is not None else get_provider_health_store()
    # 匿名档：显式传入匿名指纹（即使已有 keys），或 provider 支持 keyless 且没有任何 keys。
    # 匿名测试只调用 keyless 档，不携带/不消耗任何真实 key，健康记录写入独立匿名指纹。
    use_anonymous = anonymous_target or (not target_fingerprint and not items and provider.keyless_capable)
    if use_anonymous:
        result["fingerprint"] = anon_fp
        result["access_mode"] = "anonymous"
        try:
            rows = provider.search(query, parse_query(query), 3, "", "", False, prefer_keyless=True)
        except ProviderError as exc:
            info = store.record_failure(name, anon_fp, exc)
            result.update(
                latency_ms=elapsed_ms(),
                category=str(info.get("category") or classify_provider_error(exc)),
                error_code=exc.code,
                status=int(exc.status or 0),
                message=str(exc)[:300],
            )
            return result
        except Exception:
            result.update(
                latency_ms=elapsed_ms(),
                category="unknown",
                error_code="INTERNAL_ERROR",
                message="provider 调用出现内部错误",
            )
            return result
        store.record_success(name, anon_fp)
        result.update(
            latency_ms=elapsed_ms(),
            success=True,
            result_count=len(rows),
            category="ok",
            status=200,
            message="调用成功",
        )
        return result

    chosen: tuple[str, str] | None = None
    if target_fingerprint:
        for item in items:
            if key_fingerprint(name, item[0]) == target_fingerprint:
                chosen = item
                break
        if chosen is None:
            raise ProviderError("找不到对应的 API Key", code="KEY_NOT_FOUND", retryable=False)
    else:
        ids = [key_fingerprint(name, key) for key, _ in items]
        health_status = store.status(name, ids)
        cooling = {
            str(entry.get("key_id") or "")
            for entry in health_status.get("keys", [])
            if entry.get("status") == "cooling"
        }
        chosen = next(
            (item for item in items if key_fingerprint(name, item[0]) not in cooling),
            items[0],
        )
    raw_key, _label = chosen
    actual_fingerprint = key_fingerprint(name, raw_key)
    result["fingerprint"] = actual_fingerprint
    result["access_mode"] = "authenticated"
    try:
        rows = provider.search(query, parse_query(query), 3, "", "", False, api_key=raw_key)
    except ProviderError as exc:
        info = store.record_failure(name, actual_fingerprint, exc)
        result.update(
            latency_ms=elapsed_ms(),
            category=str(info.get("category") or classify_provider_error(exc)),
            error_code=exc.code,
            status=int(exc.status or 0),
            message=str(exc)[:300],
        )
        return result
    except Exception:
        result.update(
            latency_ms=elapsed_ms(),
            category="unknown",
            error_code="INTERNAL_ERROR",
            message="provider 调用出现内部错误",
        )
        return result
    store.record_success(name, actual_fingerprint)
    result.update(
        latency_ms=elapsed_ms(),
        success=True,
        result_count=len(rows),
        category="ok",
        status=200,
        message="调用成功",
    )
    return result


def _search_external_impl(
    name: str,
    query: str,
    parsed: ParsedQuery,
    count: int,
    language: str,
    time_range: str,
    need_content: bool,
    intent: str = "",
    health: ProviderHealthStore | None = None,
    prefer_keyless: bool = False,
) -> list[dict[str, Any]]:
    """调用第三方 provider 的单次搜索，返回带 access_mode 的结果字典。

    档位语义（严格不跨档）：
    - prefer_keyless=True 且 provider 为 dual-tier：只尝试匿名档，即使配置了 keys 也不用，
      不会用 keyed 配额绕过匿名限流；失败后不在本次调用内切换 keyed。
    - prefer_keyless=False：有配置 keys 时只走 keyed 多 key 健康轮换；keyed 的鉴权/配额/限流/
      风控失败都不会切到匿名档。没有 keys 且 keyless-capable 时自动走匿名档。
    - 匿名档的冷却与健康记录只使用 anonymous_fingerprint(name)，不占用/不冒充真实 key。
    - 显式 key 不在本函数参数中；provider.search 的显式 api_key 永远代表 authenticated。
    """
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ProviderError(f"未知 provider: {name}", code="UNKNOWN_PROVIDER", retryable=False)
    keys = provider.api_keys()
    store = health if health is not None else get_provider_health_store()
    if provider.keyless_capable and (prefer_keyless or not keys):
        # 免费/匿名模式：严格只用匿名档，绝不因匿名失败回退到任何真实 key。
        anon_id = anonymous_fingerprint(name)
        cooldown = store.cooldown_info(name, anon_id)
        if cooldown is not None:
            remaining = float(cooldown["retry_after_seconds"])
            error = ProviderError(
                f"{name} 匿名免费档冷却中，约 {max(1, int(remaining + 0.999))} 秒后重试",
                code="PROVIDER_COOLDOWN",
                retryable=True,
                retry_after=remaining,
                category=str(cooldown["category"]),
            )
            error.health = {
                "category": str(cooldown["category"]),
                "cooldown_seconds": remaining,
                "cooldown_until": cooldown.get("cooldown_until"),
            }
            raise error
        try:
            rows = provider.search(
                query,
                parsed,
                count,
                language,
                time_range,
                need_content,
                intent=intent,
                prefer_keyless=True,
            )
        except ProviderError as exc:
            info = store.record_failure(name, anon_id, exc)
            exc.category = str(info["category"])
            exc.health = info
            raise
        store.record_success(name, anon_id)
        anonymous_rows: list[dict[str, Any]] = []
        for row in rows:
            item = row.to_dict()
            item["access_mode"] = "anonymous"
            anonymous_rows.append(item)
        return anonymous_rows
    if not keys:
        # 保留各 provider 原有的缺少 key 报错；正常调用链已在 resolve_chain 过滤。
        return [
            row.to_dict()
            for row in provider.search(query, parsed, count, language, time_range, need_content, intent=intent)
        ]
    key_ids = [key_fingerprint(name, key) for key in keys]
    key_by_id = dict(zip(key_ids, keys))
    ready = store.candidate_keys(name, key_ids)
    if not ready:
        cooldown = store.cooling_summary(name, key_ids) or {
            "category": "rate_limit",
            "retry_after_seconds": 1.0,
            "cooldown_until": None,
        }
        remaining = float(cooldown["retry_after_seconds"])
        error = ProviderError(
            f"{name} 所有 API key 均在冷却中，约 {max(1, int(remaining + 0.999))} 秒后重试",
            code="PROVIDER_COOLDOWN",
            retryable=True,
            retry_after=remaining,
            category=str(cooldown["category"]),
        )
        error.health = {
            "category": str(cooldown["category"]),
            "cooldown_seconds": remaining,
            "cooldown_until": cooldown.get("cooldown_until"),
        }
        raise error

    last_error: ProviderError | None = None
    for key_id in ready:
        try:
            rows = provider.search(
                query,
                parsed,
                count,
                language,
                time_range,
                need_content,
                intent=intent,
                api_key=key_by_id[key_id],
            )
        except ProviderError as exc:
            info = store.record_failure(name, key_id, exc)
            category = str(info["category"])
            exc.category = category
            exc.health = info
            last_error = exc
            if category in KEY_SCOPED_CATEGORIES:
                # 鉴权/额度/限流/风控可能是单 key 问题：同一请求立即换下一个健康 key。
                continue
            raise
        store.record_success(name, key_id)
        keyed_rows: list[dict[str, Any]] = []
        for row in rows:
            item = row.to_dict()
            item["access_mode"] = "authenticated"
            keyed_rows.append(item)
        return keyed_rows
    if last_error is not None:
        raise last_error
    raise ProviderError(f"{name} 没有可用的 API key", code="MISSING_KEY", retryable=False, category="auth")


def search_external(
    name: str,
    query: str,
    parsed: ParsedQuery,
    count: int,
    language: str,
    time_range: str,
    need_content: bool,
    intent: str = "",
    health: ProviderHealthStore | None = None,
    prefer_keyless: bool = False,
) -> list[dict[str, Any]]:
    """按 provider 单次尝试超时调用搜索；档位与多 key 轮换语义见 _search_external_impl。"""
    if _PROVIDER_ATTEMPT_DEADLINE.get() is not None:
        return _search_external_impl(
            name,
            query,
            parsed,
            count,
            language,
            time_range,
            need_content,
            intent=intent,
            health=health,
            prefer_keyless=prefer_keyless,
        )
    with provider_attempt_budget(name):
        return _search_external_impl(
            name,
            query,
            parsed,
            count,
            language,
            time_range,
            need_content,
            intent=intent,
            health=health,
            prefer_keyless=prefer_keyless,
        )
