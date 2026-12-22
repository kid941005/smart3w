"""搜索 provider 的官方只读额度/余额查询（供 WebUI 调用，不用于 MCP 搜索工具）。

设计约束：
- 只访问下列固定官方端点，只读查询，不发起搜索请求，不消耗搜索额度。
- 不把本地调用次数、缓存或估算伪装成官方“剩余免费额度”；官方响应没有的字段返回 null。
- 绝不回显 API Key：结果只含掩码、不可逆指纹、来源标签与错误分类；上游错误正文不回显。
- 不支持自动查询的 provider 返回 status=unsupported 与官方文档/所需权限/口径说明，不发起网络请求。
- Tavily 使用 GET /usage（Bearer 搜索 Key）；Firecrawl 使用 GET /v2/team/credit-usage；
  DeepSeek 使用 GET /user/balance；Brave/Exa 需独立管理凭据，SearXNG/豆包/AnySearch 无公开实时查询接口。

公开接口：
- PROVIDER_USAGE_META: provider -> label/status/supported/kind/unit/reason_code/docs_url/console_url/
  summary/note/quota_note。status 为 supported|unsupported；quota_note 是官方文档口径而非实时余额。
- usage_providers() -> 已知 provider 与运行中已注册 provider 的有序去重列表。
- query_provider_usage(name, *, timeout=10.0, transport=None) -> 单 provider 结果。
- query_all_usage(names=None, *, timeout=10.0, transport=None) -> {checked_at, providers, counts}；
  names=None 查询全部，否则按传入顺序去重查询；counts 含 total/ok/partial/error/missing_key/unsupported。

结果字段：
provider, label, status, supported, kind, summary, remaining, limit, used, unit, percent_used,
checked_at, docs_url, console_url, note, quota_note, reason_code, keys, key_count, ok_count, error_count。
- status: ok（全部 Key 成功）| partial（部分 Key 失败）| error | missing_key | unsupported。
- kind: free_quota（Tavily，单位 次）| credits（Firecrawl，单位 credits）| account_balance（DeepSeek，单位 币种）|
  unavailable（不支持自动查询）。
- remaining/limit/used/percent_used: 仅官方响应/由其直接推导；不能确定时为 null；percent_used 在 limit<=0 时为 null。
- multi-key：同一 provider 的多个 Key 逐个查询。全部成功才聚合；仅同 unit（含 DeepSeek 同币种）时对数值求和，
  否则返回 null 并保留各 Key 明细。部分失败时顶层数值为 null，不掩盖失败。多 Key 合计是算术合计，
  不保证上游按账号去重（不同 Key 可能归属同一账号）。
- keys[]: fingerprint, masked, source(env|webui), source_label, removable, status(ok|error|unsupported),
  kind, summary, remaining, limit, used, unit, percent_used, details, category, error_code, http_status, retryable。
  category 沿用 provider 健康分类（auth/quota/rate_limit/server_error/timeout/network/invalid_response/
  client_error/unknown）；error_code 为 TIMEOUT/NETWORK_ERROR/INVALID_JSON/RESPONSE_TOO_LARGE/
  INVALID_RESPONSE/HTTP_<status>/PROVIDER_ERROR/INTERNAL_ERROR 等安全代码。
- details 按官方字段名保留已解析的安全子集：
  Tavily: current_plan, key_usage, key_limit, key_search_usage, plan_usage, plan_limit, paygo_usage,
    paygo_limit, search_usage, limit_source, usage_source。
  Firecrawl: remaining_credits, plan_credits, billing_period_start, billing_period_end。
  DeepSeek: is_available, balance_infos[{currency, total_balance, granted_balance, topped_up_balance}]。
- 错误只返回安全分类与固定说明，不包含上游响应正文或异常文本。

HTTP 行为：固定 HTTPS endpoint、GET、Bearer 鉴权、禁止重定向、trust_env=False、响应上限 1 MiB。
仅在未注入 transport 时解析 SMART3W 代理，避免 MockTransport/测试 transport 被真实代理绕过。
安全密钥来源延迟复用 smart3w_search_providers._provider_key_sources；未注册的已知 provider
（doubao/anysearch）或私有接口不可用时回退到受控环境变量/配置读取并去重。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import httpx

__all__ = [
    "PROVIDER_USAGE_META",
    "usage_providers",
    "query_provider_usage",
    "query_all_usage",
]

_DEFAULT_TIMEOUT = 10.0
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_BALANCE_ENTRIES = 32

_ENDPOINTS: dict[str, str] = {
    "tavily": "https://api.tavily.com/usage",
    "firecrawl": "https://api.firecrawl.dev/v2/team/credit-usage",
    "deepseek": "https://api.deepseek.com/user/balance",
}

_ALIASES: dict[str, str] = {
    "searx": "searxng",
    "searxng": "searxng",
    "deepseek-search": "deepseek",
    "deepseek_search": "deepseek",
    "brave-search": "brave",
    "brave_search": "brave",
    "brave-search-api": "brave",
    "exa-search": "exa",
    "exa_search": "exa",
    "firecrawl-search": "firecrawl",
    "firecrawl_search": "firecrawl",
    "yuanbao-search": "yuanbao",
    "yuanbao_search": "yuanbao",
    "tencent-yuanbao": "yuanbao",
    "tencent_yuanbao": "yuanbao",
    "doubao-search": "doubao",
    "doubao_search": "doubao",
    "volcengine": "doubao",
    "volcengine-search": "doubao",
    "volcengine-search-api": "doubao",
    "volcengine-doubao": "doubao",
    "any-search": "anysearch",
    "any_search": "anysearch",
}

_KEY_ENV_CANDIDATES: dict[str, tuple[str, ...]] = {
    "deepseek": (
        "SMART3W_DEEPSEEK_API_KEY",
        "DEEPSEEK_API_KEY",
        "SMART3W_DEEPSEEK_API_KEYS",
        "DEEPSEEK_API_KEYS",
    ),
    "tavily": (
        "SMART3W_TAVILY_API_KEY",
        "TAVILY_API_KEY",
        "SMART3W_TAVILY_API_KEYS",
        "TAVILY_API_KEYS",
    ),
    "brave": (
        "SMART3W_BRAVE_API_KEY",
        "BRAVE_SEARCH_API_KEY",
        "BRAVE_API_KEY",
        "SMART3W_BRAVE_API_KEYS",
        "BRAVE_SEARCH_API_KEYS",
        "BRAVE_API_KEYS",
    ),
    "exa": (
        "SMART3W_EXA_API_KEY",
        "EXA_API_KEY",
        "SMART3W_EXA_API_KEYS",
        "EXA_API_KEYS",
    ),
    "firecrawl": (
        "SMART3W_FIRECRAWL_API_KEY",
        "FIRECRAWL_API_KEY",
        "SMART3W_FIRECRAWL_API_KEYS",
        "FIRECRAWL_API_KEYS",
    ),
    "yuanbao": (
        "SMART3W_YUANBAO_API_KEY",
        "YUANBAO_API_KEY",
        "YUANBAO_SEARCH_API_KEY",
        "TENCENT_YUANBAO_API_KEY",
        "SMART3W_YUANBAO_API_KEYS",
        "YUANBAO_API_KEYS",
        "YUANBAO_SEARCH_API_KEYS",
        "TENCENT_YUANBAO_API_KEYS",
    ),
    "doubao": (
        "SMART3W_DOUBAO_API_KEY",
        "DOUBAO_API_KEY",
        "DOUBAO_SEARCH_API_KEY",
        "VOLCENGINE_SEARCH_API_KEY",
        "VOLCENGINE_API_KEY",
        "SMART3W_DOUBAO_API_KEYS",
        "DOUBAO_API_KEYS",
        "DOUBAO_SEARCH_API_KEYS",
        "VOLCENGINE_SEARCH_API_KEYS",
        "VOLCENGINE_API_KEYS",
    ),
    "anysearch": (
        "SMART3W_ANYSEARCH_API_KEY",
        "ANYSEARCH_API_KEY",
        "ANY_SEARCH_API_KEY",
        "ANYSEARCH_SEARCH_API_KEY",
        "SMART3W_ANYSEARCH_API_KEYS",
        "ANYSEARCH_API_KEYS",
        "ANY_SEARCH_API_KEYS",
        "ANYSEARCH_SEARCH_API_KEYS",
    ),
}

PROVIDER_USAGE_META: dict[str, dict[str, Any]] = {
    "searxng": {
        "label": "SearXNG",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "no_endpoint",
        "docs_url": "https://docs.searxng.org/",
        "console_url": "",
        "summary": "不支持自动查询：SearXNG 为自建/自托管搜索，没有官方额度或余额查询接口。",
        "note": "SearXNG 本身不统计也不限制月度搜索额度；实际配额取决于你的实例、上游引擎或自建限流配置。",
        "quota_note": "",
    },
    "deepseek": {
        "label": "DeepSeek",
        "status": "supported",
        "supported": True,
        "kind": "account_balance",
        "unit": None,
        "reason_code": "",
        "docs_url": "https://api-docs.deepseek.com/zh-cn/api/get-user-balance/",
        "console_url": "https://platform.deepseek.com/usage",
        "summary": "",
        "note": "来源为 DeepSeek 官方 /user/balance 只读接口，不消耗搜索额度；返回账户余额/赠金（逐币种），不是每月免费搜索次数。",
        "quota_note": "",
    },
    "tavily": {
        "label": "Tavily",
        "status": "supported",
        "supported": True,
        "kind": "free_quota",
        "unit": "次",
        "reason_code": "",
        "docs_url": "https://docs.tavily.com/documentation/api-reference/endpoint/usage",
        "console_url": "https://app.tavily.com/",
        "summary": "",
        "note": "来源为 Tavily 官方 /usage 只读接口，不消耗搜索额度；展示当前 Key/账户套餐的官方用量与上限（是否免费及额度以官方响应/控制台为准）。key.limit 为空时回退 account.plan_limit/plan_usage。",
        "quota_note": "",
    },
    "brave": {
        "label": "Brave Search",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "admin_key_required",
        "docs_url": "https://api-dashboard.search.brave.com/documentation/guides/admin-api",
        "console_url": "https://api-dashboard.search.brave.com/",
        "summary": "不支持用普通搜索 Key 查询 Brave 用量：需要独立 Admin API Key（usage:read 权限）或到官方控制台查看。",
        "note": "Brave 官方 Admin API（/admin/v1/usage）只接受带 usage:read 权限的独立 Admin Key（bsk_admin_... 或 X-Admin-Key）；普通搜索 API Key 无此权限。请在 Brave API 控制台查看用量，或配置独立 Admin Key；Smart3W 不会用搜索 Key 发起查询，也不会将本地搜索次数记为官方余额。",
        "quota_note": "",
    },
    "exa": {
        "label": "Exa",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "team_management_required",
        "docs_url": "https://exa.ai/docs/reference/team-management/get-api-key-usage",
        "console_url": "https://dashboard.exa.ai/",
        "summary": "不支持用普通 Exa 搜索 Key 查询用量：需要 Team Management 权限及服务账号凭据，或到 Exa Dashboard 查看。",
        "note": "Exa 官方 Team Management 接口（GET /team-management/api-keys/{id}/usage）要求团队开通 Team Management、具备管理权限与服务账号凭据，并需要具体 API Key ID；普通搜索 Key 不能用于查询用量。请到 Exa Dashboard 查看，或联系 Exa 开通后再用团队管理 API。",
        "quota_note": "",
    },
    "firecrawl": {
        "label": "Firecrawl",
        "status": "supported",
        "supported": True,
        "kind": "credits",
        "unit": "credits",
        "reason_code": "",
        "docs_url": "https://docs.firecrawl.dev/api-reference/endpoint/credit-usage",
        "console_url": "https://www.firecrawl.dev/",
        "summary": "",
        "note": "来源为 Firecrawl 官方 /v2/team/credit-usage 只读接口，不消耗搜索额度；返回团队账户 credits 余额与套餐上限，可能与抓取/抽取等功能共用，不等同于纯免费搜索额度。",
        "quota_note": "",
    },
    "yuanbao": {
        "label": "腾讯元宝搜索",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "cloud_credentials_required",
        "docs_url": "https://cloud.tencent.com/document/product/1806/121794",
        "console_url": "https://console.cloud.tencent.com/",
        "summary": "不支持用普通搜索 Key 查询元宝搜索免费额度余量：GetFreeQuota 需要腾讯云 TC3 SecretId/SecretKey 签名与云 API 权限，不等于搜索 API Key。",
        "note": "腾讯云 GetFreeQuota 等云 API 需要用 TC3 SecretId/SecretKey 签名并具备相应查询权限，不能用元宝搜索服务 API Key 直接查询。请到腾讯云控制台（元宝搜索概览/账单）查看用量；Smart3W 不会把本地调用次数当作官方余量。",
        "quota_note": "官方文档口径（非实时余额，以官方最新规则为准）：每个腾讯云账号（UIN）每自然月 2,000 次免费额度。",
    },
    "doubao": {
        "label": "豆包搜索",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "no_endpoint",
        "docs_url": "https://docs.volcengine.com/docs/networked-search/networked-search?lang=zh",
        "console_url": "https://console.volcengine.com/",
        "summary": "不支持用搜索 API Key 自动查询豆包搜索实时余量：官方没有公开的用量查询端点，仅可在控制台数据管理/账单查看。",
        "note": "豆包搜索 API Key 不能调用公开的实时额度或账单接口；请到火山引擎控制台（豆包搜索数据管理/账单）查看实际用量。Smart3W 不会把本地调用次数伪装成官方剩余免费额度。",
        "quota_note": "官方文档口径（非实时余额，以官方最新规则为准）：每个火山引擎账号每月可享 500 次免费联网搜索，免费额度由账号共享；实际余量以控制台数据管理/账单为准。",
    },
    "anysearch": {
        "label": "AnySearch",
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": "no_endpoint",
        "docs_url": "https://www.anysearch.com/docs/usage-and-rate-limits",
        "console_url": "https://www.anysearch.com/console",
        "summary": "不支持用 AnySearch API Key 自动查询实时余量：官方额度仅在其 Console 可见，没有公开的官方用量查询 API。",
        "note": "请到 AnySearch Console 查看套餐与实时用量；Smart3W 不会把本地调用次数当作官方剩余额度。下方免费规则来自官方文档，仅供理解套餐，不是实时余额。",
        "quota_note": "官方文档口径（非实时余额，以官方最新规则为准）：keyless 20 次/天，Free 1,000 次/天，Student/Developer 2,000 次/天；套餐资格与实际余量以 Console 为准。",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_text(value: Any, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _registered_provider_names() -> list[str]:
    try:
        from smart3w_search_providers import PROVIDERS
    except Exception:
        return []
    if not isinstance(PROVIDERS, dict):
        return []
    return [name for name in PROVIDERS if isinstance(name, str) and name]


def _canonical_provider(name: Any) -> str:
    if not isinstance(name, str):
        return ""
    cleaned = name.strip().lower()[:64]
    if not cleaned:
        return ""
    alias = _ALIASES.get(cleaned)
    if alias:
        return alias
    if cleaned in PROVIDER_USAGE_META:
        return cleaned
    for registered in _registered_provider_names():
        if registered.lower() == cleaned:
            return registered
    return cleaned


def _unsupported_meta(provider: str) -> dict[str, Any]:
    registered = bool(provider) and provider in _registered_provider_names()
    if registered:
        label = provider
        reason_code = "no_endpoint"
        summary = f"暂未接入 {label} 的官方用量/余额查询接口。"
        note = "Smart3W 仅对已确认的官方只读用量接口发起查询，不会以本地调用次数代替官方额度；请到该服务的官方控制台查看用量。"
    else:
        label = "未知 provider"
        reason_code = "unknown_provider"
        summary = "不支持查询该 provider 的官方用量：未接入官方只读用量接口。"
        note = "Smart3W 仅对已确认的官方只读用量接口发起查询，不会以本地调用次数代替官方额度；请确认 provider 名称或到对应官方控制台查看用量。"
    return {
        "label": label,
        "status": "unsupported",
        "supported": False,
        "kind": "unavailable",
        "unit": None,
        "reason_code": reason_code,
        "docs_url": "",
        "console_url": "",
        "summary": summary,
        "note": note,
        "quota_note": "",
    }


def _resolve_meta(provider: str) -> dict[str, Any]:
    meta = PROVIDER_USAGE_META.get(provider)
    if meta is not None:
        return meta
    return _unsupported_meta(provider)


def usage_providers() -> list[str]:
    """已知搜索方式 + 当前已注册 provider 的有序去重列表。"""
    names = list(PROVIDER_USAGE_META)
    for registered in _registered_provider_names():
        canonical = _canonical_provider(registered)
        if canonical and canonical not in names:
            names.append(canonical)
    return names


def _split_env_keys(raw: str) -> list[str]:
    keys: list[str] = []
    for part in re.split(r"[\r\n,;]+", raw):
        value = part.strip()
        if value:
            keys.append(value)
    return keys


def _fallback_key_sources(provider: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for env_name in _KEY_ENV_CANDIDATES.get(provider, ()):
        raw = os.environ.get(env_name) or ""
        for key in _split_env_keys(raw):
            if key not in seen:
                seen.add(key)
                items.append((key, f"环境变量 {env_name}"))
    try:
        from smart3w_provider_config import load_provider_config

        config = load_provider_config(strict=False)
        raw_webui_keys = config.get("keys", {}).get(provider, []) if isinstance(config, dict) else []
    except Exception:
        raw_webui_keys = []
    if isinstance(raw_webui_keys, list):
        for value in raw_webui_keys:
            if not isinstance(value, str):
                continue
            key = value.strip()
            if key and key not in seen:
                seen.add(key)
                items.append((key, "WebUI 配置"))
    return items


def _sanitize_sources(raw_items: Any) -> list[tuple[str, str]]:
    if not isinstance(raw_items, list):
        return []
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in raw_items:
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            continue
        raw_key, raw_label = entry
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        label = _safe_text(raw_label, 120) or "环境变量"
        items.append((key, label))
    return items


def _key_sources(provider: str) -> list[tuple[str, str]]:
    """延迟读取现有密钥来源并去重；不把明文写进日志或结果。"""
    if provider == "searxng":
        return []
    try:
        import smart3w_search_providers as sp
    except Exception:
        return _fallback_key_sources(provider)
    fn = getattr(sp, "_provider_key_sources", None)
    if callable(fn):
        providers = getattr(sp, "PROVIDERS", None)
        registered = isinstance(providers, dict) and provider in providers
        try:
            raw_items = fn(provider)
        except Exception:
            raw_items = None
        if registered and isinstance(raw_items, list):
            return _sanitize_sources(raw_items)
        if not registered and isinstance(raw_items, list) and raw_items:
            return _sanitize_sources(raw_items)
    return _fallback_key_sources(provider)


def _fingerprint(provider: str, key: str) -> str:
    try:
        from smart3w_provider_health import key_fingerprint

        value = key_fingerprint(provider, key)
        if isinstance(value, str) and len(value) == 16:
            return value
    except Exception:
        pass
    return hashlib.sha256(f"smart3w:{provider}:{key}".encode("utf-8")).hexdigest()[:16]


def _mask_key(key: str) -> str:
    try:
        from smart3w_search_providers import mask_api_key

        value = mask_api_key(key)
        if isinstance(value, str) and key not in value:
            return value
    except Exception:
        pass
    if len(key) < 9:
        return "********"
    if len(key) < 16:
        return f"{key[:2]}***{key[-2:]}"
    return f"{key[:4]}***{key[-4:]}"


def _identity(provider: str, key: str, label: str) -> dict[str, Any]:
    is_webui = label == "WebUI 配置"
    return {
        "fingerprint": _fingerprint(provider, key),
        "masked": _mask_key(key),
        "source": "webui" if is_webui else "env",
        "source_label": label,
        "removable": is_webui,
    }


def _make_key_entry(
    provider: str,
    meta: dict[str, Any],
    key: str,
    label: str,
    *,
    status: str,
    summary: str,
    kind: str | None = None,
    remaining: Any = None,
    limit: Any = None,
    used: Any = None,
    unit: str | None = None,
    percent_used: float | None = None,
    details: dict[str, Any] | None = None,
    category: str = "",
    error_code: str = "",
    http_status: int | None = None,
    retryable: bool = False,
) -> dict[str, Any]:
    entry = _identity(provider, key, label)
    entry.update(
        {
            "status": status,
            "kind": kind if kind is not None else meta.get("kind", "unavailable"),
            "summary": summary,
            "remaining": remaining,
            "limit": limit,
            "used": used,
            "unit": unit,
            "percent_used": percent_used,
            "details": details if isinstance(details, dict) else {},
            "category": category,
            "error_code": error_code,
            "http_status": http_status,
            "retryable": bool(retryable),
        }
    )
    return entry


def _base_result(provider: str, meta: dict[str, Any], checked_at: str) -> dict[str, Any]:
    supported = bool(meta.get("supported"))
    return {
        "provider": provider,
        "label": meta.get("label", provider),
        "status": "unsupported",
        "supported": supported,
        "kind": meta.get("kind", "unavailable") if supported else "unavailable",
        "summary": meta.get("summary", ""),
        "remaining": None,
        "limit": None,
        "used": None,
        "unit": meta.get("unit") if supported else None,
        "percent_used": None,
        "checked_at": checked_at,
        "docs_url": meta.get("docs_url", ""),
        "console_url": meta.get("console_url", ""),
        "note": meta.get("note", ""),
        "quota_note": meta.get("quota_note", ""),
        "reason_code": meta.get("reason_code", ""),
        "keys": [],
        "key_count": 0,
        "ok_count": 0,
        "error_count": 0,
    }


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed_float = float(text)
        except ValueError:
            return None
        if not math.isfinite(parsed_float):
            return None
        if text.lstrip("+-").isdigit():
            try:
                return int(text)
            except ValueError:
                pass
        if parsed_float.is_integer():
            return int(parsed_float)
        return parsed_float
    return None


def _fmt_number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if isinstance(value, int):
        return str(value)
    if value.is_integer():
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _percent_used(used: Any, limit: Any) -> float | None:
    if isinstance(used, bool) or isinstance(limit, bool):
        return None
    if not isinstance(used, (int, float)) or not isinstance(limit, (int, float)):
        return None
    if limit <= 0:
        return None
    return round((used / limit) * 100.0, 2)


def _response_error(
    error_code: str,
    summary: str,
    *,
    http_status: int | None = None,
    retryable: bool = False,
) -> dict[str, Any]:
    return {
        "category": "invalid_response",
        "error_code": error_code,
        "summary": summary,
        "http_status": http_status,
        "retryable": retryable,
    }


def _http_error(status: int) -> dict[str, Any]:
    error_code = f"HTTP_{status}"
    if status in (401, 403):
        category = "auth"
        if status == 401:
            summary = "认证失败（HTTP 401），请检查该 Key 是否有效"
        else:
            summary = "无权访问官方用量接口（HTTP 403），请确认该 Key 是否具备权限"
        retryable = False
    elif status == 402:
        category = "quota"
        summary = "官方用量接口提示额度或套餐受限（HTTP 402）"
        retryable = False
    elif status == 429:
        category = "rate_limit"
        summary = "官方用量接口限流（HTTP 429），请稍后再试"
        retryable = True
    elif status in (408, 504):
        category = "timeout"
        summary = f"官方用量接口响应超时（HTTP {status}），请稍后再试"
        retryable = True
    elif 500 <= status <= 599:
        category = "server_error"
        summary = f"官方用量服务暂时不可用（HTTP {status}），请稍后再试"
        retryable = True
    elif 300 <= status <= 399:
        category = "client_error"
        summary = f"官方用量接口返回重定向（HTTP {status}），已拒绝跟随"
        retryable = False
    elif status == 404:
        category = "client_error"
        summary = "官方用量接口不可用（HTTP 404）"
        retryable = False
    else:
        category = "client_error"
        summary = f"官方用量查询失败（HTTP {status}）"
        retryable = False
    return {
        "category": category,
        "error_code": error_code,
        "summary": summary,
        "http_status": status,
        "retryable": retryable,
    }


def _coerce_timeout(timeout: Any) -> float:
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return _DEFAULT_TIMEOUT
    if not math.isfinite(value) or value <= 0:
        return _DEFAULT_TIMEOUT
    return value


def _proxy_for_url(url: str) -> str | None:
    try:
        from smart3w_url_utils import proxy_for_url

        proxy = proxy_for_url(url)
    except Exception:
        return None
    return proxy if isinstance(proxy, str) and proxy else None


def _fetch_json(
    url: str, key: str, *, timeout: Any, transport: httpx.BaseTransport | None
) -> tuple[Any | None, dict[str, Any] | None]:
    kwargs: dict[str, Any] = {
        "timeout": _coerce_timeout(timeout),
        "follow_redirects": False,
        "trust_env": False,
    }
    if transport is not None:
        kwargs["transport"] = transport
    else:
        proxy = _proxy_for_url(url)
        if proxy:
            kwargs["proxy"] = proxy
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    try:
        with httpx.Client(**kwargs) as client:
            with client.stream("GET", url, headers=headers) as response:
                status = int(response.status_code)
                if status < 200 or status >= 300:
                    return None, _http_error(status)
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > _MAX_RESPONSE_BYTES:
                        return None, _response_error(
                            "RESPONSE_TOO_LARGE",
                            "官方用量响应超过大小上限",
                            http_status=status,
                        )
                    chunks.append(chunk)
                body = b"".join(chunks)
    except httpx.TimeoutException:
        return None, {
            "category": "timeout",
            "error_code": "TIMEOUT",
            "summary": "官方用量查询超时，请稍后重试",
            "http_status": None,
            "retryable": True,
        }
    except httpx.HTTPError:
        return None, {
            "category": "network",
            "error_code": "NETWORK_ERROR",
            "summary": "网络错误，无法连接官方用量接口",
            "http_status": None,
            "retryable": True,
        }
    except Exception:
        return None, {
            "category": "unknown",
            "error_code": "INTERNAL_ERROR",
            "summary": "用量查询内部错误",
            "http_status": None,
            "retryable": False,
        }
    if not body.strip():
        return None, _response_error("INVALID_JSON", "官方用量响应为空或不是合法 JSON", http_status=status)
    try:
        payload = json.loads(body)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None, _response_error("INVALID_JSON", "官方用量响应不是合法 JSON", http_status=status)
    return payload, None


def _parse_tavily(payload: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(payload, dict):
        return None, _response_error("INVALID_RESPONSE", "Tavily 官方响应格式不是 JSON 对象", http_status=200)
    key_info = payload.get("key")
    account = payload.get("account")
    key_info = key_info if isinstance(key_info, dict) else {}
    account = account if isinstance(account, dict) else {}
    key_usage = _number(key_info.get("usage"))
    key_limit = _number(key_info.get("limit"))
    key_search_usage = _number(key_info.get("search_usage"))
    plan_usage = _number(account.get("plan_usage"))
    plan_limit = _number(account.get("plan_limit"))
    paygo_usage = _number(account.get("paygo_usage"))
    paygo_limit = _number(account.get("paygo_limit"))
    search_usage = _number(account.get("search_usage"))
    current_plan = _safe_text(account.get("current_plan"), 80) or None
    recognized = any(
        value is not None
        for value in (
            key_usage,
            key_limit,
            key_search_usage,
            plan_usage,
            plan_limit,
            paygo_usage,
            paygo_limit,
            search_usage,
        )
    )
    if not recognized:
        return None, _response_error("INVALID_RESPONSE", "Tavily 官方响应缺少可识别的用量字段", http_status=200)
    limit_source = ""
    usage_source = ""
    limit: int | float | None = None
    used: int | float | None = None
    if key_limit is not None:
        limit = key_limit
        limit_source = "key.limit"
        if key_usage is not None:
            used, usage_source = key_usage, "key.usage"
        elif plan_usage is not None:
            used, usage_source = plan_usage, "account.plan_usage"
        elif search_usage is not None:
            used, usage_source = search_usage, "account.search_usage"
        elif key_search_usage is not None:
            used, usage_source = key_search_usage, "key.search_usage"
    elif plan_limit is not None:
        limit = plan_limit
        limit_source = "account.plan_limit"
        if plan_usage is not None:
            used, usage_source = plan_usage, "account.plan_usage"
        elif search_usage is not None:
            used, usage_source = search_usage, "account.search_usage"
        elif key_usage is not None:
            used, usage_source = key_usage, "key.usage"
        elif key_search_usage is not None:
            used, usage_source = key_search_usage, "key.search_usage"
    else:
        if key_usage is not None:
            used, usage_source = key_usage, "key.usage"
        elif plan_usage is not None:
            used, usage_source = plan_usage, "account.plan_usage"
        elif search_usage is not None:
            used, usage_source = search_usage, "account.search_usage"
        elif key_search_usage is not None:
            used, usage_source = key_search_usage, "key.search_usage"
    remaining = limit - used if limit is not None and used is not None else None
    unit = "次"
    if used is not None and limit is not None:
        summary = (
            f"官方用量：已用 {_fmt_number(used)} / 上限 {_fmt_number(limit)} {unit}，"
            f"剩余 {_fmt_number(remaining)} {unit}"
        )
        summary = "".join(summary)
    elif used is not None:
        summary = f"官方已用 {_fmt_number(used)} {unit}，上限未在响应中提供"
    elif limit is not None:
        summary = f"官方上限 {_fmt_number(limit)} {unit}，已用未在响应中提供"
    else:
        summary = "官方响应未提供计划用量或上限，仅保留计费字段明细"
    details = {
        "current_plan": current_plan,
        "key_usage": key_usage,
        "key_limit": key_limit,
        "key_search_usage": key_search_usage,
        "plan_usage": plan_usage,
        "plan_limit": plan_limit,
        "paygo_usage": paygo_usage,
        "paygo_limit": paygo_limit,
        "search_usage": search_usage,
        "limit_source": limit_source,
        "usage_source": usage_source,
    }
    fields = {
        "kind": "free_quota",
        "remaining": remaining,
        "limit": limit,
        "used": used,
        "unit": unit,
        "percent_used": _percent_used(used, limit),
        "details": details,
        "summary": summary,
    }
    return fields, None


def _firecrawl_app_error(payload: dict[str, Any]) -> dict[str, Any]:
    category = "unknown"
    try:
        from smart3w_provider_health import classify_provider_error

        provider_code = _safe_text(payload.get("errorCode") or payload.get("code"), 80)
        provider_message = _safe_text(payload.get("error") or payload.get("message"), 500)
        view = SimpleNamespace(
            code="PROVIDER_ERROR",
            status=200,
            provider_code=provider_code,
            provider_message=provider_message,
            category="",
        )
        classified = classify_provider_error(view)
        if isinstance(classified, str) and classified:
            category = classified
    except Exception:
        category = "unknown"
    if category == "quota":
        summary = "Firecrawl 官方接口返回配额或套餐受限"
    elif category == "bot_wall":
        summary = "Firecrawl 官方接口要求人机验证"
    else:
        summary = "Firecrawl 官方接口返回失败（success=false）"
    return {
        "category": category,
        "error_code": "PROVIDER_ERROR",
        "summary": summary,
        "http_status": 200,
        "retryable": False,
    }


def _parse_firecrawl(payload: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(payload, dict):
        return None, _response_error("INVALID_RESPONSE", "Firecrawl 官方响应格式不是 JSON 对象", http_status=200)
    raw_success = payload.get("success")
    if raw_success is False or (isinstance(raw_success, str) and raw_success.strip().lower() == "false"):
        return None, _firecrawl_app_error(payload)
    raw_data = payload.get("data")
    if raw_data is not None and not isinstance(raw_data, dict):
        return None, _response_error("INVALID_RESPONSE", "Firecrawl 官方响应的 data 字段格式无效", http_status=200)
    container = raw_data if isinstance(raw_data, dict) else {}

    def pick_number(*names: str) -> int | float | None:
        for source in (container, payload):
            for name in names:
                if name in source and source[name] is not None:
                    number = _number(source[name])
                    if number is not None:
                        return number
        return None

    def pick_text(*names: str) -> str | None:
        for source in (container, payload):
            for name in names:
                value = source.get(name)
                if isinstance(value, str) and value.strip():
                    return _safe_text(value, 64)
        return None

    remaining = pick_number("remainingCredits", "remaining_credits")
    limit = pick_number("planCredits", "plan_credits")
    period_start = pick_text("billingPeriodStart", "billing_period_start")
    period_end = pick_text("billingPeriodEnd", "billing_period_end")
    if remaining is None and limit is None:
        return None, _response_error("INVALID_RESPONSE", "Firecrawl 官方响应缺少 credits 字段", http_status=200)
    used = limit - remaining if limit is not None and remaining is not None else None
    unit = "credits"
    if remaining is not None and limit is not None:
        summary = (
            f"官方 credits：剩余 {_fmt_number(remaining)} / 上限 {_fmt_number(limit)} credits"
            f"（已用 {_fmt_number(used)} credits）"
        )
    elif remaining is not None:
        summary = f"官方剩余 {_fmt_number(remaining)} credits，套餐上限未在响应中提供"
    else:
        summary = f"官方套餐上限 {_fmt_number(limit)} credits，剩余未在响应中提供"
    fields = {
        "kind": "credits",
        "remaining": remaining,
        "limit": limit,
        "used": used,
        "unit": unit,
        "percent_used": _percent_used(used, limit),
        "details": {
            "remaining_credits": remaining,
            "plan_credits": limit,
            "billing_period_start": period_start,
            "billing_period_end": period_end,
        },
        "summary": summary,
    }
    return fields, None


def _parse_deepseek(payload: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(payload, dict):
        return None, _response_error("INVALID_RESPONSE", "DeepSeek 官方响应格式不是 JSON 对象", http_status=200)
    raw_available = payload.get("is_available")
    is_available = raw_available if isinstance(raw_available, bool) else None
    raw_infos = payload.get("balance_infos")
    if raw_infos is not None and not isinstance(raw_infos, list):
        return None, _response_error("INVALID_RESPONSE", "DeepSeek 官方响应的 balance_infos 格式无效", http_status=200)
    infos = raw_infos if isinstance(raw_infos, list) else []
    balances: list[dict[str, Any]] = []
    for item in infos:
        if not isinstance(item, dict):
            continue
        currency_raw = item.get("currency")
        currency = _safe_text(currency_raw, 16)
        if not currency:
            continue
        total = _number(item.get("total_balance"))
        granted = _number(item.get("granted_balance"))
        topped = _number(item.get("topped_up_balance"))
        if total is None and granted is None and topped is None:
            continue
        balances.append(
            {
                "currency": currency,
                "total_balance": total,
                "granted_balance": granted,
                "topped_up_balance": topped,
            }
        )
        if len(balances) > _MAX_BALANCE_ENTRIES:
            return None, _response_error("INVALID_RESPONSE", "DeepSeek 官方响应包含过多余额条目", http_status=200)
    if is_available is None and not balances:
        return None, _response_error("INVALID_RESPONSE", "DeepSeek 官方响应缺少余额字段", http_status=200)
    totals_by_currency: dict[str, list[int | float | None]] = {}
    for balance in balances:
        totals_by_currency.setdefault(balance["currency"], []).append(balance["total_balance"])
    unit: str | None = None
    remaining: int | float | None = None
    if len(totals_by_currency) == 1:
        unit, values = next(iter(totals_by_currency.items()))
        if values and all(value is not None for value in values):
            remaining = sum(value for value in values if value is not None)
    parts: list[str] = []
    for balance in balances:
        pieces: list[str] = []
        if balance["total_balance"] is not None:
            pieces.append(f"总余额 {_fmt_number(balance['total_balance'])}")
        if balance["granted_balance"] is not None:
            pieces.append(f"赠金 {_fmt_number(balance['granted_balance'])}")
        if balance["topped_up_balance"] is not None:
            pieces.append(f"充值 {_fmt_number(balance['topped_up_balance'])}")
        if pieces:
            parts.append(f"{balance['currency']} " + "、".join(pieces))
    if parts:
        summary = "官方账户余额：" + "；".join(parts[:8])
        if len(parts) > 8:
            summary += f"；另有 {len(parts) - 8} 个币种见明细"
    elif is_available is True:
        summary = "官方标记账户可用（is_available=true），但未返回各币种余额明细"
    else:
        summary = "官方响应未返回各币种余额明细"
    if is_available is False:
        summary = "官方标记账户当前不可用（is_available=false）；" + summary
    fields = {
        "kind": "account_balance",
        "remaining": remaining,
        "limit": None,
        "used": None,
        "unit": unit,
        "percent_used": None,
        "details": {"is_available": is_available, "balance_infos": balances},
        "summary": summary,
    }
    return fields, None


_PARSERS = {
    "tavily": _parse_tavily,
    "firecrawl": _parse_firecrawl,
    "deepseek": _parse_deepseek,
}


def _internal_error() -> dict[str, Any]:
    return {
        "category": "unknown",
        "error_code": "INTERNAL_ERROR",
        "summary": "用量查询内部错误",
        "http_status": None,
        "retryable": False,
    }


def _error_key_entry(
    provider: str, meta: dict[str, Any], key: str, label: str, error: dict[str, Any]
) -> dict[str, Any]:
    return _make_key_entry(
        provider,
        meta,
        key,
        label,
        status="error",
        summary=str(error.get("summary") or "官方用量查询失败"),
        remaining=None,
        limit=None,
        used=None,
        unit=None,
        percent_used=None,
        details={},
        category=str(error.get("category") or "unknown"),
        error_code=str(error.get("error_code") or "INTERNAL_ERROR"),
        http_status=error.get("http_status") if isinstance(error.get("http_status"), int) else None,
        retryable=bool(error.get("retryable")),
    )


def _query_one(
    provider: str, meta: dict[str, Any], key: str, label: str, timeout: Any, transport: httpx.BaseTransport | None
) -> dict[str, Any]:
    url = _ENDPOINTS[provider]
    parser = _PARSERS[provider]
    try:
        payload, error = _fetch_json(url, key, timeout=timeout, transport=transport)
        if error is not None:
            return _error_key_entry(provider, meta, key, label, error)
        fields, parse_error = parser(payload)
        if parse_error is not None or fields is None:
            return _error_key_entry(provider, meta, key, label, parse_error or _internal_error())
        return _make_key_entry(
            provider,
            meta,
            key,
            label,
            status="ok",
            summary=str(fields.get("summary") or "已获取官方用量"),
            kind=str(fields.get("kind") or meta.get("kind", "unavailable")),
            remaining=fields.get("remaining"),
            limit=fields.get("limit"),
            used=fields.get("used"),
            unit=fields.get("unit"),
            percent_used=fields.get("percent_used"),
            details=fields.get("details") if isinstance(fields.get("details"), dict) else {},
        )
    except Exception:
        return _error_key_entry(provider, meta, key, label, _internal_error())


def _apply_aggregate(result: dict[str, Any], entries: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    count = len(entries)
    if count == 1:
        entry = entries[0]
        for field in ("remaining", "limit", "used", "unit", "percent_used"):
            result[field] = entry[field]
        result["summary"] = entry["summary"]
        return
    units = {entry["unit"] for entry in entries}
    common_unit = next(iter(units)) if len(units) == 1 else None
    if not common_unit:
        result["summary"] = f"已查询 {count} 个 Key；各 Key 币种/单位不一致或缺失，未合并数值，请查看各 Key 明细"
        return
    result["unit"] = common_unit

    def sum_all(field: str) -> int | float | None:
        values = [entry[field] for entry in entries]
        if any(value is None for value in values):
            return None
        return sum(values)

    remaining = sum_all("remaining")
    limit = sum_all("limit")
    used = sum_all("used")
    result["remaining"] = remaining
    result["limit"] = limit
    result["used"] = used
    result["percent_used"] = _percent_used(used, limit)
    unit = common_unit
    if remaining is not None and limit is not None and used is not None:
        result["summary"] = (
            f"{count} 个 Key 合计：剩余 {_fmt_number(remaining)} {unit} / 上限 {_fmt_number(limit)} {unit}"
            f"（已用 {_fmt_number(used)} {unit}）"
        )
    elif remaining is not None and used is not None:
        result["summary"] = (
            f"{count} 个 Key 合计：剩余 {_fmt_number(remaining)} {unit}（已用 {_fmt_number(used)} {unit}）"
        )
    elif remaining is not None and limit is not None:
        result["summary"] = (
            f"{count} 个 Key 合计：剩余 {_fmt_number(remaining)} {unit} / 上限 {_fmt_number(limit)} {unit}"
        )
    elif remaining is not None and meta.get("kind") == "account_balance":
        result["summary"] = f"{count} 个 Key 合计：账户余额 {_fmt_number(remaining)} {unit}"
    elif remaining is not None:
        result["summary"] = f"{count} 个 Key 合计：剩余 {_fmt_number(remaining)} {unit}"
    elif limit is not None and used is not None:
        result["summary"] = (
            f"{count} 个 Key 合计：已用 {_fmt_number(used)} / 上限 {_fmt_number(limit)} {unit}"
        )
    elif limit is not None:
        result["summary"] = f"{count} 个 Key 合计：上限 {_fmt_number(limit)} {unit}"
    elif used is not None:
        result["summary"] = f"{count} 个 Key 合计：已用 {_fmt_number(used)} {unit}"
    else:
        result["summary"] = f"已查询 {count} 个 Key；可合并的数值缺失，请查看各 Key 明细"


def query_provider_usage(
    name: str, *, timeout: float = 10.0, transport: httpx.BaseTransport | None = None
) -> dict[str, Any]:
    """查询单个 provider 的官方只读用量；永不抛网络异常，也不返回明文 Key。"""
    checked_at = _now_iso()
    canonical = _canonical_provider(name)
    provider = canonical or "unknown"
    meta = _resolve_meta(provider)
    result = _base_result(provider, meta, checked_at)
    if not meta.get("supported"):
        try:
            sources = _key_sources(provider)
        except Exception:
            sources = []
        key_entries = [
            _make_key_entry(
                provider,
                meta,
                key,
                label,
                status="unsupported",
                summary="不支持自动查询官方用量（已配置密钥，未发起请求）",
                kind="unavailable",
                unit=None,
                details={},
            )
            for key, label in sources
        ]
        result["keys"] = key_entries
        result["key_count"] = len(key_entries)
        result["status"] = "unsupported"
        result["summary"] = meta.get("summary", "")
        result["reason_code"] = meta.get("reason_code", "no_endpoint")
        return result
    if provider not in _ENDPOINTS:
        result["status"] = "unsupported"
        result["supported"] = False
        result["reason_code"] = "no_endpoint"
        result["summary"] = "该 provider 暂无已接入的官方用量查询接口。"
        result["kind"] = "unavailable"
        result["unit"] = None
        return result
    try:
        sources = _key_sources(provider)
    except Exception:
        sources = []
    if not sources:
        result["status"] = "missing_key"
        result["reason_code"] = "missing_key"
        result["summary"] = f"未配置 {meta.get('label', provider)} API Key，无法查询官方用量"
        return result
    entries: list[dict[str, Any]] = []
    for key, label in sources:
        entries.append(_query_one(provider, meta, key, label, timeout, transport))
    result["keys"] = entries
    result["key_count"] = len(entries)
    ok_entries = [entry for entry in entries if entry.get("status") == "ok"]
    result["ok_count"] = len(ok_entries)
    result["error_count"] = len(entries) - len(ok_entries)
    if not ok_entries:
        result["status"] = "error"
        result["unit"] = None
        if len(entries) == 1:
            result["summary"] = entries[0]["summary"]
        else:
            result["summary"] = f"{len(entries)} 个 Key 查询全部失败：{entries[0]['summary']}"
        return result
    if len(ok_entries) == len(entries):
        result["status"] = "ok"
        _apply_aggregate(result, entries, meta)
        return result
    result["status"] = "partial"
    result["unit"] = None
    result["summary"] = (
        f"已查询 {len(entries)} 个 Key：{len(ok_entries)} 个成功，{len(entries) - len(ok_entries)} 个失败；"
        "未合并数值，请查看各 Key 明细"
    )
    return result


def query_all_usage(
    names: list[str] | None = None,
    *,
    timeout: float = 10.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """按顺序查询多个 provider；去重、不掩盖单项失败，返回 JSON 可序列化汇总。"""
    if names is None:
        raw_names: list[Any] = list(usage_providers())
    elif isinstance(names, str):
        raw_names = [names]
    else:
        raw_names = list(names)
    selected: list[str] = []
    seen: set[str] = set()
    for raw in raw_names:
        canonical = _canonical_provider(raw) or "unknown"
        if canonical in seen:
            continue
        seen.add(canonical)
        selected.append(canonical)
    results: list[dict[str, Any]] = []
    counts = {"total": 0, "ok": 0, "partial": 0, "error": 0, "missing_key": 0, "unsupported": 0}
    for provider in selected:
        try:
            result = query_provider_usage(provider, timeout=timeout, transport=transport)
        except Exception:
            meta = _resolve_meta(provider)
            result = _base_result(provider, meta, _now_iso())
            result["status"] = "error" if meta.get("supported") else "unsupported"
            result["summary"] = "用量查询内部错误" if meta.get("supported") else meta.get("summary", "")
            if meta.get("supported"):
                result["reason_code"] = "internal_error"
                result["unit"] = None
        results.append(result)
        counts["total"] += 1
        status = result.get("status")
        if isinstance(status, str) and status in counts and status != "total":
            counts[status] += 1
    return {"checked_at": _now_iso(), "providers": results, "counts": counts}
