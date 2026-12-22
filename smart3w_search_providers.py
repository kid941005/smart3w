"""第三方搜索 provider 抽象。

统一 SearXNG 之外的 DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch 搜索接入。
所有 endpoint 固定；API key 来自环境变量与 WebUI 保存的 provider 配置，provider 失败由核心层决定是否 fallback。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
    ProviderHealthStore,
    classify_provider_error,
    get_provider_health_store,
    key_fingerprint,
    parse_retry_after,
)
from smart3w_query import ParsedQuery, parse_query
from smart3w_url_utils import proxy_for_url

DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
EXA_SEARCH_URL = "https://api.exa.ai/search"
FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"
YUANBAO_SEARCH_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
DOUBAO_SEARCH_URL = "https://open.feedcoopapi.com/search_api/web_search"
ANYSEARCH_SEARCH_URL = "https://api.anysearch.com/v1/search"
EXA_SNIPPET_TEXT_CHARS = 1_500
MAX_PROVIDER_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_PROVIDER_TIMEOUT = 20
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
ANYSEARCH_AUTH_ERROR_CODES = frozenset(
    {"401", "403", "unauthorized", "forbidden", "invalid_api_key", "authentication_error"}
)
ANYSEARCH_QUOTA_ERROR_CODES = frozenset(
    {"402", "quota_exceeded", "insufficient_quota", "insufficient_balance", "payment_required"}
)
ANYSEARCH_RATE_LIMIT_ERROR_CODES = frozenset(
    {"429", "rate_limit", "rate_limit_exceeded", "too_many_requests"}
)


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
    # 与抓取路径共用同一套选择逻辑：SMART3W_PROXY_URL 优先于标准代理变量，
    # NO_PROXY 命中则直连。关闭 trust_env 避免 httpx 重复解析方括号 IPv6 的 NO_PROXY。
    proxy = proxy_for_url(url)
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            proxy=proxy,
        ) as client:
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


class ExaProvider(SearchProvider):
    name = "exa"
    key_envs = ("SMART3W_EXA_API_KEY", "EXA_API_KEY")
    multi_key_envs = ("SMART3W_EXA_API_KEYS", "EXA_API_KEYS")
    base_url = EXA_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 Exa API key", code="MISSING_KEY", retryable=False)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("Exa query 不能为空", code="INVALID_QUERY", retryable=False)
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
        if parsed.after:
            body["startPublishedDate"] = (
                parsed.after.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            )
        elif time_range in DEEPSEEK_TIME_RANGE_DAYS:
            start = datetime.now(timezone.utc) - timedelta(days=DEEPSEEK_TIME_RANGE_DAYS[time_range])
            body["startPublishedDate"] = start.isoformat(timespec="seconds").replace("+00:00", "Z")
        if parsed.before:
            body["endPublishedDate"] = (
                parsed.before.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            )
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
                    published_at=published_at,
                    published_at_source=published_source,
                    site_name=_text(item.get("author")),
                )
            )
        return rows


class FirecrawlProvider(SearchProvider):
    name = "firecrawl"
    key_envs = ("SMART3W_FIRECRAWL_API_KEY", "FIRECRAWL_API_KEY")
    multi_key_envs = ("SMART3W_FIRECRAWL_API_KEYS", "FIRECRAWL_API_KEYS")
    base_url = FIRECRAWL_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 Firecrawl API key", code="MISSING_KEY", retryable=False)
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
        tbs = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}.get(time_range)
        if tbs:
            body["tbs"] = tbs
        if need_content:
            body["scrapeOptions"] = {"formats": [{"type": "markdown"}]}
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body=body,
        )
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
    key_envs = (
        "SMART3W_YUANBAO_API_KEY",
        "YUANBAO_API_KEY",
        "YUANBAO_SEARCH_API_KEY",
        "TENCENT_YUANBAO_API_KEY",
    )
    multi_key_envs = (
        "SMART3W_YUANBAO_API_KEYS",
        "YUANBAO_API_KEYS",
        "YUANBAO_SEARCH_API_KEYS",
        "TENCENT_YUANBAO_API_KEYS",
    )
    base_url = YUANBAO_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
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
        freshness = {"day": "d1", "week": "d7", "month": "m1", "year": "y1"}.get(time_range)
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
    key_envs = (
        "SMART3W_DOUBAO_API_KEY",
        "DOUBAO_API_KEY",
        "DOUBAO_SEARCH_API_KEY",
        "VOLCENGINE_SEARCH_API_KEY",
        "VOLCENGINE_API_KEY",
    )
    multi_key_envs = (
        "SMART3W_DOUBAO_API_KEYS",
        "DOUBAO_API_KEYS",
        "DOUBAO_SEARCH_API_KEYS",
        "VOLCENGINE_SEARCH_API_KEYS",
        "VOLCENGINE_API_KEYS",
    )
    base_url = DOUBAO_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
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
        # 豆包 TimeRange 支持 OneDay/OneWeek/OneMonth/OneYear 或 YYYY-MM-DD..YYYY-MM-DD。
        if parsed.after and parsed.before:
            body["TimeRange"] = (
                f"{parsed.after.astimezone(timezone.utc):%Y-%m-%d}.."
                f"{parsed.before.astimezone(timezone.utc):%Y-%m-%d}"
            )
        else:
            mapped_range = DOUBAO_TIME_RANGES.get((time_range or "").strip().lower())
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
    key_envs = (
        "SMART3W_ANYSEARCH_API_KEY",
        "ANYSEARCH_API_KEY",
        "ANY_SEARCH_API_KEY",
        "ANYSEARCH_SEARCH_API_KEY",
    )
    multi_key_envs = (
        "SMART3W_ANYSEARCH_API_KEYS",
        "ANYSEARCH_API_KEYS",
        "ANY_SEARCH_API_KEYS",
        "ANYSEARCH_SEARCH_API_KEYS",
    )
    base_url = ANYSEARCH_SEARCH_URL

    def search(self, query, parsed, count, language, time_range, need_content, intent="", api_key=""):
        key = api_key or self.api_key()
        if not key:
            raise ProviderError("未配置 AnySearch API key", code="MISSING_KEY", retryable=False)
        search_query = (parsed.cleaned or query or "").strip()
        if not search_query:
            raise ProviderError("AnySearch query 不能为空", code="INVALID_QUERY", retryable=False)
        limit = max(1, min(MAX_ANYSEARCH_RESULTS, count))
        # 官方接口仅承诺 query / max_results；language、time_range、站点过滤等参数不伪造。
        body: dict[str, Any] = {"query": search_query, "max_results": limit}
        _, payload = _request_json(
            "POST",
            self.base_url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body=body,
            timeout=DEFAULT_PROVIDER_TIMEOUT,
        )
        if not isinstance(payload, dict):
            raise ProviderError("AnySearch 返回无效响应", code="INVALID_RESPONSE", retryable=True)
        if payload.get("code") not in (0, "0"):
            _raise_anysearch_error(payload, key)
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
                )
            )
        return rows


PROVIDERS: dict[str, SearchProvider] = {
    "deepseek": DeepSeekProvider(),
    "tavily": TavilyProvider(),
    "brave": BraveProvider(),
    "exa": ExaProvider(),
    "firecrawl": FirecrawlProvider(),
    "yuanbao": YuanbaoProvider(),
    "doubao": DoubaoProvider(),
    "anysearch": AnySearchProvider(),
}


def provider_names() -> list[str]:
    return list(PROVIDER_NAMES)


def provider_status() -> list[dict[str, Any]]:
    return [
        {"name": "searxng", "available": True, "key_env": [], "base_url": effective_searxng_instance()},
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
        alias = PROVIDER_ALIASES.get(name, name)
        if alias in PROVIDER_NAMES:
            names.append(alias)
    return names


def free_provider_chain() -> list[str]:
    """免费优先清单：WebUI 保存值优先；否则读取环境变量；默认仅自托管 SearXNG。"""
    config = load_provider_config(strict=False)
    if config.get("free_order") is not None:
        return list(config["free_order"])
    raw = os.environ.get("SMART3W_SEARCH_FREE_PROVIDERS", "")
    names = _configured_chain(raw) if raw.strip() else []
    return names or list(DEFAULT_FREE_PROVIDERS)


def _auto_chain(parsed: ParsedQuery, need_content: bool, engines: str, categories: str) -> list[str]:
    if engines.strip() or categories.strip():
        return ["searxng", *EXTERNAL_PROVIDER_ORDER]
    if parsed.sites or parsed.exclude_sites or parsed.language or parsed.after or parsed.before:
        return [*EXTERNAL_PROVIDER_ORDER, "searxng"]
    if need_content:
        return [
            "deepseek",
            "tavily",
            "exa",
            "firecrawl",
            "yuanbao",
            "doubao",
            "anysearch",
            "searxng",
            "brave",
        ]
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
    """返回 (可尝试链, 被跳过的 provider)。显式 provider 缺失 key 或已停用时跳过并记录。"""
    config = load_provider_config(strict=False)
    requested = resolve_requested_provider(provider)
    fallback_value = fallback.strip() if isinstance(fallback, str) else ""
    if not fallback_value:
        fallback_value = os.environ.get("SMART3W_SEARCH_FALLBACKS", "searxng")
    fallback_names = _configured_chain(fallback_value)
    priority_order = effective_priority_order(config)
    if requested in ("", "auto"):
        chain = _auto_chain(parsed, need_content, engines, categories)
    elif requested == "free":
        # 免费优先模式：先免费清单，再按调用方的 fallback，最后按 WebUI 顺序追加其余 provider。
        chain = free_provider_chain()
        for name in (*fallback_names, *priority_order):
            if name not in chain:
                chain.append(name)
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


def provider_key_entries(
    name: str, health: ProviderHealthStore | None = None
) -> list[dict[str, Any]]:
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
    if not items:
        result.update(category="auth", error_code="MISSING_KEY", message="未配置 API Key")
        result["latency_ms"] = elapsed_ms()
        return result
    store = health if health is not None else get_provider_health_store()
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
