"""搜索结果统一契约与轻量重排。

这里不访问网络，只使用结果自身的 url/title/snippet/content/published_at/
engines 字段计算 relevance、authority、freshness、engine consensus，并做
近重复合并与来源多样性选择。评分口径对齐 DeepSeek Search 的 0-3 分。
"""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timezone
from difflib import SequenceMatcher

from smart3w_query import ParsedQuery, matches_result

# 0.45 相关性 + 0.25 权威性 + 0.15 时效性 + 0.15 引擎共识，最终映射到 0-3。
WEIGHT_RELEVANCE = 0.45
WEIGHT_AUTHORITY = 0.25
WEIGHT_FRESHNESS = 0.15
WEIGHT_CONSENSUS = 0.15

_AUTHORITY_4_DOMAINS = {
    "w3.org", "ietf.org", "rfc-editor.org", "who.int", "un.org", "worldbank.org",
    "docs.python.org", "developer.mozilla.org", "docs.microsoft.com", "learn.microsoft.com",
    "cloud.google.com", "aws.amazon.com", "kubernetes.io", "rust-lang.org", "go.dev",
    "deepseek.com", "openai.com", "anthropic.com",
}
_AUTHORITY_3_DOMAINS = {
    "wikipedia.org", "github.com", "stackoverflow.com", "arxiv.org", "nature.com",
    "science.org", "ieee.org", "acm.org", "reuters.com", "apnews.com", "bbc.com",
    "bbc.co.uk", "nytimes.com", "wsj.com", "bloomberg.com", "ft.com", "economist.com",
    "nih.gov", "cdc.gov", "europa.eu",
}
_AUTHORITY_2_DOMAINS = {
    "medium.com", "dev.to", "csdn.net", "zhihu.com", "juejin.cn", "infoq.com",
    "thenewstack.io", "techcrunch.com", "theverge.com", "arstechnica.com",
    "36kr.com", "sspai.com", "oschina.net",
}
_OFFICIAL_TLDS = (".gov", ".gov.cn", ".edu", ".edu.cn", ".mil", ".int")

_ASCII_WORD_RE = re.compile(r"[a-z0-9][a-z0-9.+#_-]*")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_WS_RE = re.compile(r"\s+")


def domain_of(url: str) -> str:
    """返回小写主机名（去 www.）；非法 URL 返回空字符串。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def authority_score(url: str) -> int:
    """域名权威分层 0-4；规则透明、可审计，不依赖外部服务。"""
    host = domain_of(url)
    if not host:
        return 0
    if host in _AUTHORITY_4_DOMAINS or host.endswith(_OFFICIAL_TLDS):
        return 4
    for suffix in _AUTHORITY_4_DOMAINS:
        if host.endswith("." + suffix):
            return 4
    if host in _AUTHORITY_3_DOMAINS:
        return 3
    for suffix in _AUTHORITY_3_DOMAINS:
        if host.endswith("." + suffix):
            return 3
    if host in _AUTHORITY_2_DOMAINS:
        return 2
    for suffix in _AUTHORITY_2_DOMAINS:
        if host.endswith("." + suffix):
            return 2
    return 1


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def freshness_score(published_at: object, now: datetime | None = None) -> float:
    """按 180 天半衰期计算 0-1 时效分；无发布时间返回 0.5 中性值。"""
    published = _parse_datetime(published_at)
    if published is None:
        return 0.5
    current = now or datetime.now(timezone.utc)
    age_days = max(0.0, (current - published).total_seconds() / 86400.0)
    return float(0.5 ** (age_days / 180.0))


def _terms(text: str) -> set[str]:
    value = text.casefold()
    terms = set(_ASCII_WORD_RE.findall(value))
    for run in _CJK_RUN_RE.findall(value):
        if len(run) <= 2:
            terms.add(run)
        else:
            terms.update(run[i : i + 2] for i in range(len(run) - 1))
    return {term for term in terms if term}


def _coverage(query_terms: set[str], text_terms: set[str]) -> float:
    if not query_terms:
        return 0.0
    if not text_terms:
        return 0.0
    return len(query_terms & text_terms) / len(query_terms)


def relevance_score(query: str, intent: str, result: dict) -> float:
    """查询词覆盖度 0-1；intent 单独权重 20%，避免长问题稀释关键词。"""
    query_terms = _terms(query)
    intent_terms = _terms(intent)
    haystack = " ".join(
        str(result.get(key) or "")
        for key in ("title", "snippet", "summary", "content")
    )
    doc_terms = _terms(haystack)
    query_part = _coverage(query_terms, doc_terms)
    if intent_terms:
        return 0.8 * query_part + 0.2 * _coverage(intent_terms, doc_terms)
    return query_part


def consensus_score(result: dict) -> float:
    """多个引擎同时返回同一 URL 时加分；单引擎封顶 1/3。"""
    engines = result.get("engines")
    count = len(engines) if isinstance(engines, list) else 0
    return min(1.0, count / 3.0)


_PROVIDER_SCORE_SCALES = {"deepseek": 3.0, "tavily": 1.0}


def _provider_quality(provider: str, score: float) -> str:
    if provider == "deepseek":
        if score >= 1.5:
            return "high"
        if score >= 0.75:
            return "medium"
        return "low"
    if provider == "tavily":
        if score >= 0.6:
            return "high"
        if score >= 0.3:
            return "medium"
        return "low"
    return ""


def _provider_signal(result: dict) -> tuple[str, float, float] | None:
    """返回 (provider, 原始分, 归一化 0-1 信号)；未知 provider/分数时返回 None。"""
    provider = str(result.get("provider") or "").strip().lower()
    scale = _PROVIDER_SCORE_SCALES.get(provider)
    if scale is None:
        return None
    raw = result.get("provider_score")
    if raw is None:
        raw = result.get("score")
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return provider, value, max(0.0, min(1.0, value / scale))


def summarize(result: dict, max_chars: int = 800) -> str:
    """优先使用 provider 摘要；否则用正文/片段生成短摘要，不额外抓取。"""
    for key in ("summary", "content", "snippet"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            text = _WS_RE.sub(" ", value).strip()
            return text[:max_chars]
    return ""


def rank_result(result: dict, query: str, intent: str = "", now: datetime | None = None) -> dict:
    """原地补齐统一字段并计算 rerank_score（0-3），返回同一对象。"""
    authority = result.get("authority")
    if not isinstance(authority, int) or isinstance(authority, bool) or authority < 0 or authority > 4:
        authority = authority_score(str(result.get("url") or ""))
    result["authority"] = authority
    result["freshness"] = round(freshness_score(result.get("published_at"), now), 4)
    result["relevance"] = round(relevance_score(query, intent, result), 4)
    consensus = consensus_score(result)
    result["consensus"] = round(consensus, 4)
    provider_info = _provider_signal(result)
    if provider_info is not None:
        provider, provider_score, provider_signal = provider_info
        result["provider_score"] = round(provider_score, 4)
        result["provider_signal"] = round(provider_signal, 4)
        result["quality"] = _provider_quality(provider, provider_score)
    result["rerank_score"] = round(
        3.0
        * (
            WEIGHT_RELEVANCE * result["relevance"]
            + WEIGHT_AUTHORITY * (authority / 4.0)
            + WEIGHT_FRESHNESS * result["freshness"]
            + WEIGHT_CONSENSUS * consensus
        ),
        3,
    )
    if not result.get("summary"):
        result["summary"] = summarize(result)
    if not result.get("site_name"):
        result["site_name"] = domain_of(str(result.get("url") or ""))
    return result


def _fingerprint(result: dict) -> str:
    text = " ".join(
        str(result.get(key) or "")
        for key in ("title", "snippet", "summary")
    )
    return " ".join(sorted(_terms(text)))


def _near_duplicate(left: dict, right: dict) -> bool:
    if left.get("url") and left.get("url") == right.get("url"):
        return True
    left_text = _fingerprint(left)
    right_text = _fingerprint(right)
    if len(left_text) < 20 or len(right_text) < 20:
        return False
    if left_text == right_text:
        return True
    return SequenceMatcher(None, left_text, right_text).ratio() >= 0.9


def _merge_duplicate(target: dict, extra: dict) -> None:
    target_engines = target.get("engines")
    extra_engines = extra.get("engines")
    engines = set(target_engines if isinstance(target_engines, list) else [])
    engines.update(extra_engines if isinstance(extra_engines, list) else [])
    if engines:
        target["engines"] = sorted(str(item) for item in engines)
    target_providers = target.get("providers")
    if isinstance(target_providers, str):
        target_providers = [target_providers]
    extra_providers = extra.get("providers")
    if isinstance(extra_providers, str):
        extra_providers = [extra_providers]
    providers = set(target_providers or [])
    providers.update(extra_providers or [])
    if extra.get("provider"):
        providers.add(str(extra["provider"]))
    if providers:
        target["providers"] = sorted(providers)
    if not target.get("published_at") and extra.get("published_at"):
        target["published_at"] = extra["published_at"]
        target["published_at_source"] = extra.get("published_at_source")
        target.pop("published_raw", None)
    if not target.get("published_at") and not target.get("published_raw") and extra.get("published_raw"):
        target["published_raw"] = extra["published_raw"]
    if not target.get("summary") and extra.get("summary"):
        target["summary"] = extra["summary"]
    extra_fields = extra.get("extra")
    if isinstance(extra_fields, dict) and extra_fields:
        target_fields = target.get("extra")
        merged_fields = dict(target_fields) if isinstance(target_fields, dict) else {}
        for key, value in extra_fields.items():
            if merged_fields.get(key) in (None, "", [], {}):
                merged_fields[key] = value
        if merged_fields:
            target["extra"] = merged_fields
    extra_positions = extra.get("engine_positions")
    if isinstance(extra_positions, dict):
        target_positions = target.get("engine_positions")
        merged_positions = dict(target_positions) if isinstance(target_positions, dict) else {}
        for engine, position in extra_positions.items():
            if (
                not isinstance(engine, str)
                or not engine.strip()
                or isinstance(position, bool)
                or not isinstance(position, int)
            ):
                continue
            previous = merged_positions.get(engine)
            if isinstance(previous, bool) or not isinstance(previous, int) or position < previous:
                merged_positions[engine] = position
        if merged_positions:
            target["engine_positions"] = merged_positions
    # 保留更高分条目的 url/title，避免合并后丢失 canonical 信息
    if (extra.get("rerank_score") or 0) > (target.get("rerank_score") or 0):
        for key in (
            "url",
            "title",
            "snippet",
            "authority",
            "rerank_score",
            "score",
            "provider_score",
            "provider",
            "category",
            "engine",
            "raw",
        ):
            if extra.get(key) not in (None, ""):
                target[key] = extra[key]
    if not target.get("category") and extra.get("category"):
        target["category"] = extra["category"]
    if not target.get("engine") and extra.get("engine"):
        target["engine"] = extra["engine"]


def dedupe_results(results: list[dict], query: str, intent: str = "") -> list[dict]:
    """近重复合并；保留首次出现顺序，分数在合并后重算。"""
    items = [dict(item) for item in results if isinstance(item, dict) and item.get("url")]
    for item in items:
        rank_result(item, query, intent)
    merged: list[dict] = []
    for item in items:
        duplicate = next((existing for existing in merged if _near_duplicate(existing, item)), None)
        if duplicate is None:
            merged.append(item)
        else:
            _merge_duplicate(duplicate, item)
    for item in merged:
        rank_result(item, query, intent)
    return merged


def select_diverse(results: list[dict], count: int, max_per_domain: int = 2) -> list[dict]:
    """同域最多 max_per_domain 条；不足时用被跳过的条目补齐，保证返回数量。"""
    if count <= 0:
        return results
    picked: list[dict] = []
    overflow: list[dict] = []
    per_domain: dict[str, int] = {}
    for item in results:
        domain = domain_of(str(item.get("url") or ""))
        if domain and per_domain.get(domain, 0) >= max_per_domain:
            overflow.append(item)
            continue
        picked.append(item)
        if domain:
            per_domain[domain] = per_domain.get(domain, 0) + 1
        if len(picked) >= count:
            break
    if len(picked) < count:
        picked.extend(overflow[: count - len(picked)])
    return picked[:count]


def _searxng_score(item: dict) -> float:
    """SearXNG 自带 score；仅用于同分 tiebreak（缺失或非法按 0）。"""
    raw = item.get("score")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    return float(raw)


def _searxng_position(item: dict) -> int:
    """SearXNG positions 的最小值越小越靠前；缺失按 999。"""
    positions = item.get("positions")
    if not isinstance(positions, list):
        return 999
    values = [
        int(pos)
        for pos in positions
        if isinstance(pos, int) and not isinstance(pos, bool) and pos > 0
    ]
    return min(values) if values else 999


def finalize_results(
    results: list[dict],
    parsed: ParsedQuery,
    count: int,
    intent: str = "",
) -> list[dict]:
    """过滤 -> 去重 -> 排序 -> 多样性截断，返回最终结果列表。"""
    filtered = [item for item in results if matches_result(parsed, item)]
    deduped = dedupe_results(filtered, parsed.cleaned or parsed.raw, intent)
    deduped.sort(
        key=lambda item: (
            -(item.get("rerank_score") or 0.0),
            -(item.get("provider_signal") or 0.0),
            item.get("provider_rank") or 999,
            -_searxng_score(item),
            _searxng_position(item),
        )
    )
    return select_diverse(deduped, count)
