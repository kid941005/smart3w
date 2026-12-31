"""搜索结果统一契约与确定性重排。

这里不访问网络，也不调用在线模型：只使用结果自身的 url/title/snippet/
summary/content/published_at/engines/providers 字段计算多语言相关性、
权威、时效、来源共识与内容质量，并做近重复合并与来源多样性选择。
评分口径对齐 DeepSeek Search 的 0-3 分；所有规则与 breakdown 可解释、可复现。
"""

from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
import urllib.parse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher

from smart3w_dates import published_at_from_title
from smart3w_fusion import canonicalize_url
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
    "w3.org",
    "ietf.org",
    "rfc-editor.org",
    "who.int",
    "un.org",
    "worldbank.org",
    "docs.python.org",
    "developer.mozilla.org",
    "docs.microsoft.com",
    "learn.microsoft.com",
    "cloud.google.com",
    "aws.amazon.com",
    "kubernetes.io",
    "rust-lang.org",
    "go.dev",
    "deepseek.com",
    "openai.com",
    "anthropic.com",
}
_AUTHORITY_3_DOMAINS = {
    "wikipedia.org",
    "github.com",
    "stackoverflow.com",
    "arxiv.org",
    "nature.com",
    "science.org",
    "ieee.org",
    "acm.org",
    "reuters.com",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "nytimes.com",
    "wsj.com",
    "bloomberg.com",
    "ft.com",
    "economist.com",
    "nih.gov",
    "cdc.gov",
    "europa.eu",
}
_AUTHORITY_2_DOMAINS = {
    "medium.com",
    "dev.to",
    "csdn.net",
    "zhihu.com",
    "juejin.cn",
    "infoq.com",
    "thenewstack.io",
    "techcrunch.com",
    "theverge.com",
    "arstechnica.com",
    "36kr.com",
    "sspai.com",
    "oschina.net",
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
        "docs",
        "doc",
        "documentation",
        "reference",
        "references",
        "specification",
        "specifications",
        "spec",
        "specs",
        "manual",
        "manuals",
        "handbook",
        "handbooks",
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


# 内置常见多标签公共后缀表（非完整 Public Suffix List）。未收录的公共后缀
# 与私有后缀（如 github.io）回退为最后两个标签，作为已知局限在文档中说明。
_MULTI_LABEL_PUBLIC_SUFFIXES = frozenset(
    {
        "co.uk",
        "org.uk",
        "ac.uk",
        "gov.uk",
        "me.uk",
        "net.uk",
        "ltd.uk",
        "plc.uk",
        "sch.uk",
        "com.cn",
        "net.cn",
        "org.cn",
        "gov.cn",
        "edu.cn",
        "ac.cn",
        "mil.cn",
        "com.hk",
        "org.hk",
        "net.hk",
        "edu.hk",
        "gov.hk",
        "idv.hk",
        "com.tw",
        "org.tw",
        "net.tw",
        "edu.tw",
        "gov.tw",
        "idv.tw",
        "co.jp",
        "ne.jp",
        "or.jp",
        "ac.jp",
        "go.jp",
        "ed.jp",
        "gr.jp",
        "lg.jp",
        "ad.jp",
        "co.kr",
        "ne.kr",
        "or.kr",
        "ac.kr",
        "go.kr",
        "re.kr",
        "pe.kr",
        "com.au",
        "net.au",
        "org.au",
        "edu.au",
        "gov.au",
        "asn.au",
        "id.au",
        "co.nz",
        "net.nz",
        "org.nz",
        "govt.nz",
        "ac.nz",
        "school.nz",
        "com.sg",
        "org.sg",
        "net.sg",
        "edu.sg",
        "gov.sg",
        "per.sg",
        "com.br",
        "net.br",
        "org.br",
        "gov.br",
        "edu.br",
        "mil.br",
        "art.br",
        "blog.br",
        "ind.br",
        "inf.br",
        "tv.br",
        "co.in",
        "net.in",
        "org.in",
        "gov.in",
        "ac.in",
        "edu.in",
        "res.in",
        "firm.in",
        "gen.in",
        "ind.in",
        "com.mx",
        "org.mx",
        "gob.mx",
        "edu.mx",
        "net.mx",
        "co.za",
        "org.za",
        "net.za",
        "gov.za",
        "ac.za",
        "edu.za",
        "web.za",
        "co.id",
        "or.id",
        "ac.id",
        "go.id",
        "web.id",
        "my.id",
        "biz.id",
        "sch.id",
        "co.th",
        "ac.th",
        "go.th",
        "in.th",
        "or.th",
        "mi.th",
        "net.th",
        "com.my",
        "net.my",
        "org.my",
        "gov.my",
        "edu.my",
        "com.ph",
        "net.ph",
        "org.ph",
        "gov.ph",
        "edu.ph",
        "com.vn",
        "net.vn",
        "org.vn",
        "edu.vn",
        "gov.vn",
        "info.vn",
        "biz.vn",
        "com.tr",
        "net.tr",
        "org.tr",
        "gov.tr",
        "edu.tr",
        "gen.tr",
        "biz.tr",
        "info.tr",
        "co.il",
        "org.il",
        "net.il",
        "ac.il",
        "gov.il",
        "muni.il",
        "com.ar",
        "net.ar",
        "org.ar",
        "gov.ar",
        "edu.ar",
        "gob.ar",
        "com.co",
        "net.co",
        "org.co",
        "gov.co",
        "edu.co",
        "com.pe",
        "net.pe",
        "org.pe",
        "gob.pe",
        "edu.pe",
        "com.ua",
        "net.ua",
        "org.ua",
        "gov.ua",
        "edu.ua",
        "in.ua",
        "com.pl",
        "net.pl",
        "org.pl",
        "info.pl",
        "biz.pl",
        "co.at",
        "or.at",
        "ac.at",
        "gv.at",
        "com.es",
        "nom.es",
        "org.es",
        "gob.es",
        "edu.es",
        "com.pt",
        "org.pt",
        "gov.pt",
        "edu.pt",
        "com.gr",
        "net.gr",
        "org.gr",
        "edu.gr",
        "gov.gr",
        "com.ro",
        "org.ro",
        "com.bd",
        "net.bd",
        "org.bd",
        "edu.bd",
        "gov.bd",
        "com.pk",
        "net.pk",
        "org.pk",
        "edu.pk",
        "gov.pk",
        "com.np",
        "net.np",
        "org.np",
        "edu.np",
        "gov.np",
        "com.lk",
        "net.lk",
        "org.lk",
        "edu.lk",
        "gov.lk",
        "com.kh",
        "net.kh",
        "org.kh",
        "edu.kh",
        "gov.kh",
        "com.mm",
        "net.mm",
        "org.mm",
        "edu.mm",
        "gov.mm",
        "com.eg",
        "com.sa",
        "com.qa",
        "com.kw",
        "com.bh",
        "com.om",
        "com.jo",
        "co.ke",
        "co.tz",
        "co.ug",
        "co.zw",
        "co.bw",
        "com.ng",
        "com.ve",
        "com.uy",
        "com.ec",
        "com.bo",
        "com.py",
        "com.gt",
        "com.do",
    }
)


def _extract_hostname(value: str) -> str:
    """从 URL（也兼容裸主机/带端口主机）中提取主机名；非法输入返回空串。"""
    raw = value.strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = parsed.hostname
    except ValueError:
        return ""
    if host is not None:
        return host
    if "://" in raw or raw.startswith("//") or "@" in raw:
        return ""
    candidate = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if not candidate or any(ch.isspace() for ch in candidate):
        return ""
    if candidate.startswith("["):
        end = candidate.find("]")
        if end < 0:
            return ""
        rest = candidate[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return ""
        return candidate[1:end]
    if candidate.count(":") == 1:
        name, _, port = candidate.partition(":")
        return name if name and port.isdigit() else ""
    return candidate


def registrable_domain(url: str) -> str:
    """返回 URL 的 eTLD+1（可注册域），供来源多样性计数使用。

    使用内置常见多标签公共后缀表（co.uk/com.cn/com.au/co.jp/co.kr 等）；
    未收录的公共后缀或私有后缀（如 github.io）回退为最后两个标签，因此
    粒度可能比完整 Public Suffix List 更粗。IP 字面量、localhost 与单标签
    主机返回规范化主机本身；非法输入返回空字符串。"""
    if not isinstance(url, str):
        return ""
    host = _extract_hostname(url)
    if not host:
        return ""
    value = host.strip().strip("[]")
    if "%" in value and ":" in value:
        value = value.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        return addr.compressed
    value = value.lower().rstrip(".")
    if not value or any(ch.isspace() for ch in value):
        return ""
    labels = value.split(".")
    if any(not label for label in labels):
        return ""
    if len(labels) == 1:
        return labels[0]
    if labels[-1].isdigit():
        # 形如非法 IPv4 的数字主机名，不当作可注册域截断
        return value
    for index in range(len(labels) - 1):
        if ".".join(labels[index:]) in _MULTI_LABEL_PUBLIC_SUFFIXES:
            return value if index == 0 else ".".join(labels[index - 1 :])
    return ".".join(labels[-2:])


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
    if not result.get("published_at"):
        # Provider metadata always wins; titles are only a conservative fallback
        # for an explicit calendar date and retain provenance for auditing.
        from_title = published_at_from_title(result.get("title"))
        if from_title is not None:
            result["published_at"], result["published_at_source"] = from_title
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
        f"{float(proximity):.2f}" if isinstance(proximity, (int, float)) and not isinstance(proximity, bool) else "无"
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
    return " ".join(str(result.get(key) or "") for key in ("title", "snippet", "summary"))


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
        overlap = sum(min(count, right.char_counts.get(char, 0)) for char, count in left.char_counts.items())
    else:
        overlap = sum(min(count, left.char_counts.get(char, 0)) for char, count in right.char_counts.items())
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
    # Additional rows folded into this survivor, including rows already folded
    # into either operand, so re-finalizing is idempotent and auditable.
    def _folded(item: dict) -> int:
        value = item.get("duplicates")
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    target["duplicates"] = _folded(target) + _folded(extra) + 1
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


_TITLE_SOURCE_SPLIT_RE = re.compile(r"\s+[-–—]\s+|\s*[|｜_]\s*")
_TITLE_NUMBER_RE = re.compile(r"\d+(?:\.\d+)*")
_TITLE_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)
_EVENT_TITLE_MIN_CHARS = 4
_EVENT_TITLE_SIMILARITY_MIN_CHARS = 10
_EVENT_TITLE_DICE_THRESHOLD = 0.82


def _event_url_key(url: object) -> str | None:
    """Canonical URL key for event grouping, not for display rewriting.

    Builds on the fusion URL canonicalizer (lowercase host, fragment removal,
    tracking parameters and sorted query) and additionally unifies mobile/www/
    AMP host aliases, AMP path suffixes and AMP-only query flags.
    """
    canonical = canonicalize_url(url)
    if canonical is None:
        return None
    try:
        parsed = urllib.parse.urlsplit(canonical)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    changed = True
    while changed:
        changed = False
        for prefix in ("www.", "m.", "amp."):
            if host.startswith(prefix) and host.count(".") >= 2:
                host = host[len(prefix) :]
                changed = True
                break
    if not host:
        return None
    host_part = f"[{host}]" if ":" in host else host
    netloc = host_part if parsed.port is None else f"{host_part}:{parsed.port}"
    path = parsed.path or "/"
    while True:
        lowered = path.lower()
        if lowered.endswith("/amp") and len(path) > len("/amp"):
            path = path[: -len("/amp")] or "/"
            continue
        break
    params = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in {"amp", "amp_js_v", "usqp"}
    ]
    query = urllib.parse.urlencode(sorted(params))
    return urllib.parse.urlunsplit((parsed.scheme, netloc, path, query, ""))


@dataclass(frozen=True, slots=True)
class _EventTitleFeatures:
    key: str
    bigrams: Counter[str]
    numbers: frozenset[str]


def _event_title_features(title: object) -> _EventTitleFeatures:
    if not isinstance(title, str):
        return _EventTitleFeatures("", Counter(), frozenset())
    text = unicodedata.normalize("NFKC", title).strip()
    # Drop leading source labels and trailing site suffixes before comparing;
    # never rewrite the title carried by the result itself.
    text = re.sub(r"^[【\[][^】\]]{1,24}[】\]]\s*", "", text)
    parts = [part.strip() for part in _TITLE_SOURCE_SPLIT_RE.split(text) if part.strip()]
    first = parts[0] if parts else ""
    candidate_prefix = unicodedata.normalize("NFKC", first).casefold()
    # Numbers belong to the descriptive title too: "Transports - Model Context
    # Protocol (2025-03-26)" carries its version after a dash, not in the short
    # leading segment. Only drop a short trailing site label such as "36氪".
    number_parts = parts[:-1] if len(parts) > 1 and len(parts[-1]) <= 12 else parts
    number_text = unicodedata.normalize("NFKC", " ".join(number_parts)).casefold()
    numbers = frozenset(_TITLE_NUMBER_RE.findall(number_text))
    full_key = _TITLE_PUNCT_RE.sub("", unicodedata.normalize("NFKC", text).casefold())
    prefix_key = _TITLE_PUNCT_RE.sub("", candidate_prefix)
    key = prefix_key if len(prefix_key) >= _EVENT_TITLE_MIN_CHARS else full_key
    bigrams: Counter[str] = Counter(key[index : index + 2] for index in range(max(0, len(key) - 1)))
    return _EventTitleFeatures(key, bigrams, numbers)


def _event_titles_match(left: _EventTitleFeatures, right: _EventTitleFeatures) -> bool:
    """Conservative title clustering for the same event.

    Requires a substantive normalized title, compatible numbers (so product
    versions and years are not conflated), then either an exact/containment
    match or character-bigram Dice similarity >= 0.82 for substantive titles.
    Very short titles only merge on exact match. Borderline matches are
    declined rather than folding distinct stories; URL equality and the
    existing text near-duplicate pass still apply.
    """
    if not left.key or not right.key:
        return False
    if left.numbers and right.numbers and left.numbers != right.numbers:
        return False
    # An undated title must not be folded into a dated specification merely
    # because shared words match, while trailing source-label digits ("36氪")
    # on one side must not block the same-event title match.
    changed_numbers = left.numbers ^ right.numbers
    if any(len(token) == 4 and token.isdigit() for token in changed_numbers):
        return False
    if left.key == right.key:
        return True
    if (
        len(left.key) < _EVENT_TITLE_SIMILARITY_MIN_CHARS
        or len(right.key) < _EVENT_TITLE_SIMILARITY_MIN_CHARS
    ):
        return False
    short, long = sorted((left.key, right.key), key=len)
    if short in long:
        return len(short) >= max(_EVENT_TITLE_SIMILARITY_MIN_CHARS, int(len(long) * 0.5))
    total = sum(left.bigrams.values()) + sum(right.bigrams.values())
    if total == 0:
        return False
    overlap = sum((left.bigrams & right.bigrams).values())
    return 2.0 * overlap / total >= _EVENT_TITLE_DICE_THRESHOLD


def dedupe_results(results: list[dict], query: str, intent: str = "") -> list[dict]:
    """Cluster events, then rerank survivors.

    Membership is decided before reranking from canonical URLs and title
    similarity only, so scores cannot split one event across providers. Each
    cluster retains its highest-scoring row; duplicates reports how many rows
    it folded. A final near-duplicate pass handles mirrors with different
    titles but near-identical substantive text.
    """
    items = [dict(item) for item in results if isinstance(item, dict) and item.get("url")]
    clusters: list[list[dict]] = []
    url_keys: list[str | None] = []
    title_features: list[list[_EventTitleFeatures]] = []
    for item in items:
        event_url = _event_url_key(item.get("url"))
        title = _event_title_features(item.get("title"))
        duplicate_index: int | None = None
        for index, _existing in enumerate(clusters):
            if event_url is not None and event_url == url_keys[index]:
                duplicate_index = index
                break
            if any(_event_titles_match(existing_title, title) for existing_title in title_features[index]):
                duplicate_index = index
                break
        if duplicate_index is None:
            clusters.append([item])
            url_keys.append(event_url)
            title_features.append([title])
        else:
            clusters[duplicate_index].append(item)

    # Membership is fixed; score every row to select the best representative.
    merged: list[dict] = []
    for cluster in clusters:
        for item in cluster:
            rank_result(item, query, intent)
        winner_index = max(range(len(cluster)), key=lambda i: (cluster[i].get("rerank_score") or 0.0, -i))
        winner = cluster[winner_index]
        if len(cluster) > 1:
            for index, item in enumerate(cluster):
                if index != winner_index:
                    _merge_duplicate(winner, item)
            rank_result(winner, query, intent)
        else:
            _settle_provider_fields(winner)
        merged.append(winner)

    # Mirrors with unrelated titles but near-identical text merge after
    # reranking, preserving the incremental feature cache for this pass.
    post: list[dict] = []
    features: list[_NearDuplicateFeatures | None] = []
    post_needs_rerank: list[bool] = []
    for index, item in enumerate(merged):
        item_features: _NearDuplicateFeatures | None = None
        near_duplicate_index: int | None = None
        for existing_index, existing in enumerate(post):
            if existing.get("url") and existing.get("url") == item.get("url"):
                near_duplicate_index = existing_index
                break
            if item_features is None:
                item_features = _near_duplicate_features(item)
            existing_features = features[existing_index]
            if existing_features is None:
                existing_features = _near_duplicate_features(existing)
                features[existing_index] = existing_features
            if _fingerprints_near(existing_features, item_features):
                near_duplicate_index = existing_index
                break
        if near_duplicate_index is None:
            post.append(item)
            features.append(item_features)
            post_needs_rerank.append(False)
            continue
        duplicate = post[near_duplicate_index]
        _merge_duplicate(duplicate, item)
        post_needs_rerank[near_duplicate_index] = True
        duplicate_features = features[near_duplicate_index]
        if duplicate_features is not None and _fingerprint_source(duplicate) != duplicate_features.source:
            features[near_duplicate_index] = None
    for index, item in enumerate(post):
        if post_needs_rerank[index]:
            rank_result(item, query, intent)
    return post


def select_diverse(results: list[dict], count: int, max_per_domain: int = 2) -> list[dict]:
    """同域最多 max_per_domain 条；不足时用被跳过的条目补齐，保证返回数量。"""
    if count <= 0:
        return results
    picked: list[dict] = []
    overflow: list[dict] = []
    per_domain: dict[str, int] = {}
    for item in results:
        domain = registrable_domain(str(item.get("url") or ""))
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
    values = [int(pos) for pos in positions if isinstance(pos, int) and not isinstance(pos, bool) and pos > 0]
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


PUBLIC_RESPONSE_MODES = ("compact", "full", "debug")
_COMPACT_SNIPPET_CHARS = 300


def _compact_snippet(result: dict) -> str:
    value = result.get("snippet") or result.get("summary") or result.get("content") or ""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) <= _COMPACT_SNIPPET_CHARS:
        return text
    return text[: _COMPACT_SNIPPET_CHARS - 1].rstrip() + "…"


def to_public_result(result: dict, mode: str = "compact", *, index: int = 0, read_top: int = 0) -> dict:
    """Project one ranked result to the agent-facing contract without mutating it.

    ``compact`` keeps only retrieval fields and an explicit untrusted marker.
    ``full`` and ``debug`` retain every existing field for compatibility; callers
    decide how to render content marked ``trust == "untrusted"`` rather than
    receiving boundary tags embedded inside data fields.
    """
    if mode not in PUBLIC_RESPONSE_MODES:
        raise ValueError(f"unsupported response mode: {mode}")
    if not isinstance(result, dict):
        return {}
    if mode != "compact":
        full_out = dict(result)
        full_out["trust"] = "untrusted"
        return full_out

    out: dict = {}
    for key in ("title", "url", "site_name", "published_at", "provider"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value
    snippet = _compact_snippet(result)
    if snippet:
        out["snippet"] = snippet
    score = result.get("rerank_score")
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        out["rerank_score"] = score
    duplicates = result.get("duplicates")
    if isinstance(duplicates, int) and not isinstance(duplicates, bool) and duplicates > 0:
        out["duplicates"] = duplicates
    content = result.get("content")
    if index < read_top and isinstance(content, str) and content:
        out["content"] = content
    out["trust"] = "untrusted"
    return out


def _json_chars(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def to_public_response(
    result: dict,
    mode: str = "compact",
    *,
    read_top: int = 0,
    max_total_chars: int = 20000,
) -> dict:
    """Shape the complete MCP search response after caching/content enrichment.

    Budget enforcement applies to compact responses and drops whole trailing
    results in rank order. It never leaves silent gaps: ``truncated`` and
    ``has_more`` are always present so the caller can request a larger budget or
    a narrower search.
    """
    if mode not in PUBLIC_RESPONSE_MODES:
        raise ValueError(f"unsupported response mode: {mode}")
    data = result if isinstance(result, dict) else {}
    raw_results = data.get("results")
    rows = raw_results if isinstance(raw_results, list) else []
    if mode != "compact":
        out = dict(data)
        out["results"] = [to_public_result(row, mode) for row in rows if isinstance(row, dict)]
        return out

    public_rows = [to_public_result(row, mode, index=index, read_top=read_top) for index, row in enumerate(rows) if isinstance(row, dict)]
    out = {
        "success": bool(data.get("success")),
        "query": data.get("query", ""),
        "provider": data.get("provider", ""),
        "result_count": len(public_rows),
        "results": public_rows,
        "cached": bool(data.get("cached", False)),
        "cache_age_seconds": data.get("cache_age_seconds"),
        "low_confidence": bool(data.get("low_confidence", False)),
        "truncated": False,
        "has_more": bool(data.get("has_more", False)),
        "response_mode": mode,
    }
    for key in ("provider_requested", "providers_succeeded"):
        if key in data:
            out[key] = data[key]
    if not data.get("success"):
        for key in ("error", "error_code"):
            if key in data:
                out[key] = data[key]
    # Callers may ask for max_total_chars smaller than the compact envelope;
    # remove rows first, then report truncation honestly if even [] cannot fit.
    while public_rows and _json_chars(out) > max_total_chars:
        public_rows.pop()
        out["result_count"] = len(public_rows)
        out["truncated"] = True
        out["has_more"] = True
    return out
