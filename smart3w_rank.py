"""搜索结果统一契约与确定性重排。

这里不访问网络，也不调用在线模型：只使用结果自身的 url/title/snippet/
summary/content/published_at/engines/providers 字段计算多语言相关性、
权威、时效、来源共识与内容质量，并做近重复合并与来源多样性选择。
评分口径对齐 DeepSeek Search 的 0-3 分；所有规则与 breakdown 可解释、可复现。
"""

from __future__ import annotations

import re
import urllib.parse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher

from smart3w_query import ParsedQuery, matches_result
from smart3w_search_quality import (
    analyze_consensus,
    analyze_relevance,
    assess_content_quality,
    tokenize_latin,
)

# 0.45 相关性 + 0.25 权威性 + 0.15 时效性 + 0.15 来源共识，先映射到 0-3，
# 再乘内容质量系数（0.55 + 0.45 × 质量分），低质/堆砌/推广结果被稳健降权。
WEIGHT_RELEVANCE = 0.45
WEIGHT_AUTHORITY = 0.25
WEIGHT_FRESHNESS = 0.15
WEIGHT_CONSENSUS = 0.15
QUALITY_FACTOR_FLOOR = 0.55
QUALITY_FACTOR_SPAN = 0.45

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

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_WS_RE = re.compile(r"\s+")

# 通用文档权威规则（不绑定具体查询）：
# - 官方文档/开发者子域（docs.* / developer.* 等）视为 3 级；docs.rs 是公共
#   代码文档聚合器，仅当其 URL 指向具体 API 条目时按参考文档处理，保持旧契约。
# - 路径含 docs/documentation/reference/specification 等文档段视为 3 级。
# - tutorial/guide 等教学路径视为 2 级。
_DOC_HOST_PREFIXES = ("docs.", "doc.", "documentation.", "developer.", "developers.", "learn.")
_DOC_HOST_EXCEPTIONS = frozenset({"docs.rs"})
_DOC_PATH_SEGMENTS = frozenset(
    {
        "docs", "doc", "documentation", "reference", "references",
        "specification", "specifications", "spec", "specs", "manual", "manuals",
        "handbook", "handbooks",
    }
)
_LEARN_PATH_SEGMENTS = frozenset({"tutorial", "tutorials", "guide", "guides", "learn", "howto", "how-to"})
_API_ITEM_SEGMENT_RE = re.compile(
    r"^(?:struct|enum|trait|fn|mod|module|class|interface|function|method|type|property|constant|macro)\.[a-z0-9_]"
)


def domain_of(url: str) -> str:
    """返回小写主机名（去 www.）；非法 URL 返回空字符串。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _path_segments(url: str) -> tuple[str, ...]:
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return ()
    return tuple(part.casefold() for part in path.split("/") if part)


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
    segments = _path_segments(url)
    if host not in _DOC_HOST_EXCEPTIONS and host.startswith(_DOC_HOST_PREFIXES):
        return 3
    if host in _AUTHORITY_2_DOMAINS:
        return 2
    for suffix in _AUTHORITY_2_DOMAINS:
        if host.endswith("." + suffix):
            return 2
    if any(segment in _DOC_PATH_SEGMENTS for segment in segments):
        return 3
    if host.startswith(("docs.", "doc.", "developer.", "developers.", "api.")) and any(
        _API_ITEM_SEGMENT_RE.match(segment) for segment in segments
    ):
        return 3
    if any(segment in _LEARN_PATH_SEGMENTS for segment in segments):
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
    """近重复指纹用词项：拉丁词边界（点/下划线/连字符拆分）+ 中文片段。"""
    terms = set(tokenize_latin(text))
    for run in _CJK_RUN_RE.findall(str(text or "").casefold()):
        if len(run) <= 2:
            terms.add(run)
        else:
            terms.update(run[i : i + 2] for i in range(len(run) - 1))
    return {term for term in terms if term}


def relevance_score(query: str, intent: str, result: dict) -> float:
    """多语言相关性 0-1：词边界/词干/同义概念、字段位置、短语与邻近度。

    intent 只做正向增益（权重 20%），不会降低已命中的查询词得分。
    """
    return float(analyze_relevance(query, result, intent)["score"])


def consensus_score(result: dict) -> float:
    """来源共识 0-1：去重 provider 数为主、引擎数为辅，并计权威/证据/质量因子。

    独立的原始结果若未带权威/相关性/质量元数据，这些因子保持中性。
    """
    return float(analyze_consensus(result)["score"])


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
    if not result.get("summary"):
        result["summary"] = summarize(result)
    authority = result.get("authority")
    if not isinstance(authority, int) or isinstance(authority, bool) or authority < 0 or authority > 4:
        authority = authority_score(str(result.get("url") or ""))
    result["authority"] = authority
    result["freshness"] = round(freshness_score(result.get("published_at"), now), 4)
    relevance_info = analyze_relevance(query, result, intent)
    relevance = round(float(relevance_info["score"]), 4)
    result["relevance"] = relevance
    quality_info = assess_content_quality(result, query)
    quality_score = round(float(quality_info["score"]), 4)
    quality_factor = round(QUALITY_FACTOR_FLOOR + QUALITY_FACTOR_SPAN * quality_score, 4)
    result["search_quality"] = quality_info
    result["quality_factor"] = quality_factor
    consensus_info = analyze_consensus(
        result,
        relevance=relevance,
        authority=authority,
        content_quality=quality_score,
    )
    consensus = round(float(consensus_info["score"]), 4)
    result["consensus"] = consensus
    provider_info = _provider_signal(result)
    if provider_info is not None:
        provider, provider_score, provider_signal = provider_info
        result["provider_score"] = round(provider_score, 4)
        result["provider_signal"] = round(provider_signal, 4)
        result["quality"] = _provider_quality(provider, provider_score)
    base = (
        WEIGHT_RELEVANCE * relevance
        + WEIGHT_AUTHORITY * (authority / 4.0)
        + WEIGHT_FRESHNESS * result["freshness"]
        + WEIGHT_CONSENSUS * consensus
    )
    rerank_score = round(3.0 * base * quality_factor, 3)
    result["rerank_score"] = rerank_score
    result["rank_breakdown"] = {
        "weights": {
            "relevance": WEIGHT_RELEVANCE,
            "authority": WEIGHT_AUTHORITY,
            "freshness": WEIGHT_FRESHNESS,
            "consensus": WEIGHT_CONSENSUS,
        },
        "components": {
            "relevance": relevance,
            "authority": authority,
            "authority_normalized": round(authority / 4.0, 4),
            "freshness": result["freshness"],
            "consensus": consensus,
            "content_quality": quality_score,
            "quality_factor": quality_factor,
        },
        "weighted_base": round(base, 4),
        "rerank_score": rerank_score,
        "relevance": relevance_info,
        "consensus": consensus_info,
        "content_quality": quality_info,
    }
    result["rank_reason"] = _build_rank_reason(
        relevance_info, quality_info, authority, result["freshness"], consensus_info, quality_factor, rerank_score
    )
    if not result.get("site_name"):
        result["site_name"] = domain_of(str(result.get("url") or ""))
    return result


def _build_rank_reason(
    relevance_info: dict,
    quality_info: dict,
    authority: int,
    freshness: float,
    consensus_info: dict,
    quality_factor: float,
    rerank_score: float,
) -> str:
    """生成稳定的可读理由串；数值口径与 rank_breakdown 一致。"""
    relevance = float(relevance_info.get("score") or 0.0)
    title_coverage = float(relevance_info.get("title_coverage") or 0.0)
    synonyms = len(relevance_info.get("synonym_terms") or []) + len(relevance_info.get("fuzzy_terms") or [])
    proximity = relevance_info.get("proximity")
    proximity_text = (
        f"{float(proximity):.2f}"
        if isinstance(proximity, (int, float)) and not isinstance(proximity, bool)
        else "无"
    )
    relevance_text = f"相关性 {relevance:.2f}(标题覆盖 {title_coverage:.2f}, 邻近度 {proximity_text}"
    if synonyms:
        relevance_text += f", 同义/近似 {synonyms}"
    relevance_text += ")"

    quality = float(quality_info.get("score") or 0.0)
    flags = [str(flag) for flag in (quality_info.get("flags") or [])]
    reasons = [str(reason) for reason in (quality_info.get("reasons") or [])]
    quality_text = f"内容质量 {quality:.2f}"
    if flags:
        quality_text += f"[{','.join(flags[:4])}]"
    if reasons:
        quality_text += f":{reasons[0]}"

    consensus = float(consensus_info.get("score") or 0.0)
    consensus_text = (
        f"共识 {consensus:.2f}(去重来源 {int(float(consensus_info.get('provider_count') or 0))},"
        f"引擎 {int(float(consensus_info.get('engine_count') or 0))})"
    )
    return "; ".join(
        (
            relevance_text,
            quality_text,
            f"权威 {authority}/4",
            f"时效 {float(freshness):.2f}",
            consensus_text,
            f"质量系数 {quality_factor:.2f}",
            f"总分 {rerank_score:.2f}",
        )
    )


def _fingerprint_source(result: dict) -> str:
    return " ".join(
        str(result.get(key) or "")
        for key in ("title", "snippet", "summary")
    )


def _fingerprint(result: dict) -> str:
    return " ".join(sorted(_terms(_fingerprint_source(result))))


@dataclass(frozen=True, slots=True)
class _NearDuplicateFeatures:
    source: str
    fingerprint: str
    char_counts: Counter[str]


def _near_duplicate_features(result: dict) -> _NearDuplicateFeatures:
    fingerprint = _fingerprint(result)
    return _NearDuplicateFeatures(
        source=_fingerprint_source(result),
        fingerprint=fingerprint,
        char_counts=Counter(fingerprint),
    )


def _fingerprints_near(left: _NearDuplicateFeatures, right: _NearDuplicateFeatures) -> bool:
    if len(left.fingerprint) < 20 or len(right.fingerprint) < 20:
        return False
    if left.fingerprint == right.fingerprint:
        return True
    # SequenceMatcher.ratio() 不会超过两边字符多重集可重合的上界；先低成本排除。
    if len(left.char_counts) <= len(right.char_counts):
        overlap = sum(
            min(count, right.char_counts.get(char, 0))
            for char, count in left.char_counts.items()
        )
    else:
        overlap = sum(
            min(count, left.char_counts.get(char, 0))
            for char, count in right.char_counts.items()
        )
    if 2.0 * overlap / (len(left.fingerprint) + len(right.fingerprint)) < 0.9:
        return False
    return SequenceMatcher(None, left.fingerprint, right.fingerprint).ratio() >= 0.9


def _near_duplicate(left: dict, right: dict) -> bool:
    if left.get("url") and left.get("url") == right.get("url"):
        return True
    return _fingerprints_near(
        _near_duplicate_features(left),
        _near_duplicate_features(right),
    )


def _settle_provider_fields(result: dict) -> None:
    """Apply the provider-field rounding a second rank_result pass would apply."""
    provider_info = _provider_signal(result)
    if provider_info is None:
        return
    provider, provider_score, provider_signal = provider_info
    result["provider_score"] = round(provider_score, 4)
    result["provider_signal"] = round(provider_signal, 4)
    result["quality"] = _provider_quality(provider, provider_score)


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
    if target.get("provider"):
        providers.add(str(target["provider"]))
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
    features: list[_NearDuplicateFeatures | None] = []
    needs_rerank: list[bool] = []
    for item in items:
        item_url = item.get("url")
        item_features: _NearDuplicateFeatures | None = None
        duplicate_index: int | None = None
        for index, existing in enumerate(merged):
            if existing.get("url") and existing.get("url") == item_url:
                duplicate_index = index
                break
            if item_features is None:
                item_features = _near_duplicate_features(item)
            existing_features = features[index]
            if existing_features is None:
                existing_features = _near_duplicate_features(existing)
                features[index] = existing_features
            if _fingerprints_near(existing_features, item_features):
                duplicate_index = index
                break
        if duplicate_index is None:
            merged.append(item)
            features.append(item_features)
            needs_rerank.append(False)
            continue
        duplicate = merged[duplicate_index]
        _merge_duplicate(duplicate, item)
        needs_rerank[duplicate_index] = True
        duplicate_features = features[duplicate_index]
        if duplicate_features is not None and _fingerprint_source(duplicate) != duplicate_features.source:
            features[duplicate_index] = None
    for index, item in enumerate(merged):
        if needs_rerank[index]:
            rank_result(item, query, intent)
        else:
            _settle_provider_fields(item)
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
