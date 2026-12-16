"""第三方搜索 provider 抽象。

统一 SearXNG 之外的 DeepSeek / Tavily / Brave Search 接入。所有 endpoint
固定，API key 只从环境变量读取；provider 失败由核心层决定是否 fallback。
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from smart3w_dates import normalize_published_at
from smart3w_provider_health import (
    KEY_SCOPED_CATEGORIES,
    ProviderHealthStore,
    get_provider_health_store,
    key_fingerprint,
    parse_retry_after,
)
from smart3w_query import ParsedQuery

DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
MAX_PROVIDER_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_PROVIDER_TIMEOUT = 20
MAX_RESULT_TITLE_CHARS = 500
MAX_RESULT_SNIPPET_CHARS = 1_000
MAX_RESULT_SUMMARY_CHARS = 2_000
MAX_RESULT_CONTENT_CHARS = 20_000
MAX_DEEPSEEK_QUERY_CHARS = 128
DEEPSEEK_TIME_RANGE_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}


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

    def available(self) -> bool:
        return bool(self.api_key())

    def api_key(self) -> str:
        keys = self.api_keys()
        return keys[0] if keys else ""

    def api_keys(self) -> list[str]:
        """读取并去重多个 key；复数环境变量优先，支持逗号/分号/换行分隔。"""
        keys: list[str] = []
        for env_name in (*self.multi_key_envs, *self.key_envs):
            raw = os.environ.get(env_name) or ""
            for part in re.split(r"[\r\n,;]+", raw):
                value = part.strip()
                if value and value not in keys:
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
    ) -> list[SearchResult]:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available(),
            "key_env": list(self.key_envs),
            "multi_key_env": list(self.multi_key_envs),
            "key_count": len(self.api_keys()),
            "base_url": self.base_url,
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
        if isinstance(error, dict):
            code = _clean_provider_code(error.get("code") or error.get("type") or error.get("status") or error.get("error_code"))
            message = error.get("message") or error.get("detail") or error.get("msg") or ""
        elif isinstance(error, str):
            code = _clean_provider_code(error if len(error) <= 64 and " " not in error else "")
            message = error
        if not code:
            code = _clean_provider_code(payload.get("code") or payload.get("error_code") or payload.get("errorCode"))
        if not message:
            message = payload.get("message") or payload.get("detail") or payload.get("msg") or ""
        if not isinstance(message, str):
            message = json.dumps(message, ensure_ascii=False)[:400] if isinstance(message, (dict, list)) else str(message)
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


def _request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = DEFAULT_PROVIDER_TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    """请求固定 provider endpoint，流式读取并限制响应大小。"""
    chunks: list[bytes] = []
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=True) as client:
            with client.stream(method, url, headers=headers, params=params, json=json_body) as response:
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
        raise ProviderError("provider 请求超时", code="TIMEOUT", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise ProviderError("provider 网络错误", code="NETWORK_ERROR", retryable=True) from exc

    try:
        payload = json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ProviderError("provider 返回非法 JSON", code="INVALID_JSON", retryable=True) from exc
    if not isinstance(payload, dict):
        raise ProviderError("provider 返回非对象 JSON", code="INVALID_JSON", retryable=True)
    return status, payload


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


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
    days = DEEPSEEK_TIME_RANGE_DAYS.get((time_range or "").strip().lower())
    if not days:
        return ""
    current = now or datetime.now(timezone.utc)
    return (current - timedelta(days=days)).date().isoformat()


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
    key_envs = ("SMART3W_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY")
    multi_key_envs = ("SMART3W_DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEYS")
    base_url = DEEPSEEK_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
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
    key_envs = ("SMART3W_TAVILY_API_KEY", "TAVILY_API_KEY")
    multi_key_envs = ("SMART3W_TAVILY_API_KEYS", "TAVILY_API_KEYS")
    base_url = TAVILY_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 Tavily API key", code="MISSING_KEY", retryable=False)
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
                    published_at=published_at,
                    published_at_source=published_source,
                )
            )
        return rows


class BraveProvider(SearchProvider):
    name = "brave"
    key_envs = ("SMART3W_BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY", "BRAVE_API_KEY")
    multi_key_envs = ("SMART3W_BRAVE_API_KEYS", "BRAVE_SEARCH_API_KEYS", "BRAVE_API_KEYS")
    base_url = BRAVE_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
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
        freshness = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}.get(time_range)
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


PROVIDERS: dict[str, SearchProvider] = {
    "deepseek": DeepSeekProvider(),
    "tavily": TavilyProvider(),
    "brave": BraveProvider(),
}
EXTERNAL_PROVIDER_ORDER = ("deepseek", "tavily", "brave")


def provider_names() -> list[str]:
    return ["searxng", *EXTERNAL_PROVIDER_ORDER]


def provider_status() -> list[dict[str, Any]]:
    return [
        {"name": "searxng", "available": True, "key_env": [], "base_url": "配置的 SEARXNG_INSTANCE"},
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
        info["health"] = store.status(name, ids) if ids else {
            "provider": name,
            "state": "not_configured",
            "configured_keys": 0,
            "ready_keys": 0,
            "cooling_keys": 0,
            "keys": [],
        }
        result.append(info)
    return result


def _configured_chain(value: str) -> list[str]:
    names: list[str] = []
    for raw in value.split(","):
        name = raw.strip().lower()
        if not name:
            continue
        alias = {"searx": "searxng", "brave-search": "brave", "deepseek-search": "deepseek"}.get(name, name)
        if alias in provider_names() or alias == "searxng":
            names.append(alias)
    return names


def _auto_chain(parsed: ParsedQuery, need_content: bool, engines: str, categories: str) -> list[str]:
    if engines.strip() or categories.strip():
        return ["searxng", *EXTERNAL_PROVIDER_ORDER]
    if parsed.sites or parsed.exclude_sites or parsed.language or parsed.after or parsed.before:
        return [*EXTERNAL_PROVIDER_ORDER, "searxng"]
    if need_content:
        return ["deepseek", "tavily", "searxng", "brave"]
    return [*EXTERNAL_PROVIDER_ORDER, "searxng"]


def resolve_chain(
    provider: str,
    fallback: str,
    parsed: ParsedQuery,
    *,
    need_content: bool = False,
    engines: str = "",
    categories: str = "",
) -> tuple[list[str], list[dict[str, str]]]:
    """返回 (可尝试链, 被跳过的 provider)。显式 provider 缺失 key 时也跳过并记录。"""
    requested = (provider or os.environ.get("SMART3W_SEARCH_PROVIDER") or "searxng").strip().lower()
    if requested in ("", "auto"):
        chain = _auto_chain(parsed, need_content, engines, categories)
    else:
        chain = _configured_chain(requested) or [requested]
    fallback_value = fallback.strip() if isinstance(fallback, str) else ""
    if not fallback_value:
        fallback_value = os.environ.get("SMART3W_SEARCH_FALLBACKS", "searxng")
    for name in _configured_chain(fallback_value):
        if name not in chain:
            chain.append(name)

    usable: list[str] = []
    skipped: list[dict[str, str]] = []
    for name in chain:
        if name == "searxng":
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
) -> list[dict[str, Any]]:
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ProviderError(f"未知 provider: {name}", code="UNKNOWN_PROVIDER", retryable=False)
    keys = provider.api_keys()
    if not keys:
        # 保留各 provider 原有的缺少 key 报错；正常调用链已在 resolve_chain 过滤。
        return [
            row.to_dict()
            for row in provider.search(
                query, parsed, count, language, time_range, need_content, intent=intent
            )
        ]
    store = health if health is not None else get_provider_health_store()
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
        return [row.to_dict() for row in rows]
    if last_error is not None:
        raise last_error
    raise ProviderError(f"{name} 没有可用的 API key", code="MISSING_KEY", retryable=False, category="auth")
