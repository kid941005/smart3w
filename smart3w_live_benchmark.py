"""Smart3W 显式启用的真实公网检索/抓取基准。

默认完全离线；仅当调用方显式传入 allow_live=True（CLI 为 --live / --allow-live）
时才会访问公网或匿名搜索 API。报告只保存脱敏后的指标、长度、SHA256、延迟与
公开 URL，不保存整页正文、Cookie、鉴权头或任何凭据。可选 fixture 录制只针对
manifest 中标记为 public_fixture 的公开页面，且只写入脱敏后的截断摘录。

抓取模式说明：
- get：HTTP-only（smart3w HTTP → curl）。
- fetch：显式非 stealthy 浏览器渲染（scrapling HTTP）。
- smart：基准内复现的安全智能路由——先 get 原始 HTML，经 page_quality 门控，
  仅当失败或疑似 JS 外壳/挑战页时调用显式 fetch；明确不调用生产 smart 的
  stealthy 反爬降级，以遵守不绕过反爬/验证码的约束。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from smart3w_benchmark import structure_counts
from smart3w_core import compress_html
from smart3w_eval import normalize_qrels, normalize_result_url, score_ranking, summarize_ranking
from smart3w_fusion import run_fusion
from smart3w_page_quality import assess_page_quality
from smart3w_query import parse_query
from smart3w_search_providers import KEYLESS_PROVIDERS, PROVIDERS
from smart3w_version import __version__

DEFAULT_LIVE_MANIFEST = (
    Path(__file__).resolve().with_name("eval") / "live_benchmark_manifest.json"
)
LIVE_BENCHMARK_NAME = "smart3w-live-benchmark"
_SEARCH_MODES = ("tavily", "exa", "firecrawl", "anysearch")
_FETCH_MODES = ("get", "smart", "fetch")
_FUSION_LIMITS = {"balanced": 3, "deep": 6}
_PUBLIC_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)
_MARKDOWN_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
_METHOD_RE = re.compile(r"方法[:：]\s*([A-Za-z0-9_-]+)")
_HTML_SNIFF_RE = re.compile(r"<\s*(?:!doctype\s+html|html|head|body|title|meta|div|script|p|main|article)\b", re.I)

_LIVE_DISCLAIMER = (
    "本报告来自显式启用的真实公网小样本实测，结果会随网站、地区、时间、匿名额度与网络环境变化；"
    "不构成对任意查询/网站的质量保证。所有指标均为该次样本的观测值，不含任何 API key、Cookie 或请求头。"
)
_LIMITATIONS = [
    "小样本：4 条公开查询、8 个抓取样本；qrels 由公开官方/参考 URL 人工指定，未做大规模池化标注，nDCG 只反映本集合。",
    "匿名免费档受限流、冷却、地区和供应商策略影响；直接费用为 0 不代表无限额度，失败调用也可能消耗免费额度。",
    "抓取 smart 模式是基准内的安全复现（get + 页面质量门控 + 显式非 stealthy fetch）；未验证生产 smart 的 stealthy 反爬路径。",
    "显式浏览器 fetch 依赖本机 Chrome、Playwright 与可用代理；浏览器启动/导航失败记为该环境下的真实失败。",
    "样本不登录、不携带 cookie、不做滚动/点击交互；页面内容和结构可能随时间变化。",
]
_PRIVACY_NOTE = (
    "隐私：报告不包含页面正文、Cookie、请求头或 token；仅含公开 URL、内容 SHA256、"
    "UTF-8 字节数、指标、方法、延迟与脱敏错误摘要。fixture 仅保存公开页面脱敏截断摘录。"
)

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(\b(?:authorization|proxy-authorization)\s*[:=]\s*)(?:bearer\s+)?[^\s\"';,]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{6,}"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(\b(?:set-cookie|cookie)\s*[:=]\s*)[^\r\n]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"token|secret|password|passwd|session(?:id)?)\s*[:=]\s*)[^\s\"'&;,]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"\b(?:sk|pk|tvly|fc|exa|anysearch|brave|ds|ak)[-_][A-Za-z0-9_-]{8,}\b"),
        "[REDACTED]",
    ),
)


@dataclass
class FetchAttempt:
    rc: int
    content: str
    elapsed_ms: int
    method: str
    http_status: int | None
    content_type: str
    final_url: str
    error: str


@dataclass
class ModeExecution:
    rc: int
    content: str
    elapsed_ms: int
    method: str | None
    http_status: int | None
    content_type: str
    final_url: str
    error: str
    browser_attempted: bool = False
    browser_error: str = ""
    quality_verdict: str = ""
    quality_reasons: list[str] = field(default_factory=list)
    fallback_used: bool = False


# ---------------------------------------------------------------------------
# 基础校验、脱敏与统计
# ---------------------------------------------------------------------------


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    return value.strip()


def _require_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} 必须是布尔值")
    return value


def _require_positive_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise ValueError(f"{label} 必须是有限正数")
    return float(value)


def _require_unit_interval(value: object, label: str) -> float:
    number = _require_positive_number(value, label)
    if number > 1:
        raise ValueError(f"{label} 必须在 (0, 1] 内")
    return number


def is_public_url(url: object) -> bool:
    """仅接受带公网主机名的 http(s) URL；拒绝本机、私网、保留地址与 userinfo。"""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host or parts.username or parts.password:
        return False
    if port is not None and not 1 <= port <= 65535:
        return False
    if host == "localhost" or host.endswith(_PUBLIC_BLOCKED_SUFFIXES) or "." not in host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return bool(address.is_global)


def _display_url(url: str) -> str:
    """公开报告用 URL：去 userinfo、query 与 fragment，避免意外携带敏感参数。"""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
        if not host:
            return ""
        if parts.port is not None and not (
            (parts.scheme.lower() == "http" and parts.port == 80)
            or (parts.scheme.lower() == "https" and parts.port == 443)
        ):
            host = f"{host}:{parts.port}"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return urlunsplit((parts.scheme.lower() or "https", host, parts.path or "/", "", ""))
    except ValueError:
        return ""


def _redact_url_queries(text: str) -> str:
    return re.sub(
        r"(?i)(https?://[^\s)\]\"'<>?]+)\?[^\s)\]\"'<>]+",
        r"\1?[REDACTED]",
        text,
    )


def redact_secrets(text: str) -> str:
    """脱敏文本中的鉴权头、Cookie、token/key 样式串与 URL 查询串。"""
    cleaned = str(text)
    cleaned = re.sub(
        r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@",
        r"\1[REDACTED]@",
        cleaned,
    )
    for pattern, replacement in _REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return _redact_url_queries(cleaned)


def sanitize_error(value: object, limit: int = 280) -> str:
    if not value:
        return ""
    cleaned = redact_secrets(str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def sanitize_fixture_excerpt(text: str, limit: int = 4000) -> str:
    """仅用于公开页面 fixture 的脱敏截断摘录，不保留完整页面。"""
    cleaned = redact_secrets(text)
    cleaned = re.sub(r"(?is)<script\b[^>]*>.*?</script>", " ", cleaned)
    cleaned = re.sub(r"(?is)<style\b[^>]*>.*?</style>", " ", cleaned)
    cleaned = re.sub(r"\r\n?", "\n", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned[:limit].rstrip()


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
    return cleaned.strip("-._") or "item"


def _latency_stats(values: Sequence[int]) -> dict[str, Any]:
    items = sorted(int(value) for value in values)
    if not items:
        return {
            "count": 0,
            "mean_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "min_ms": None,
            "max_ms": None,
        }

    def percentile(ratio: float) -> int:
        index = max(0, min(len(items) - 1, math.ceil(ratio * len(items)) - 1))
        return items[index]

    return {
        "count": len(items),
        "mean_ms": int(round(statistics.fmean(items))),
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95),
        "min_ms": items[0],
        "max_ms": items[-1],
    }


def _mean_or_none(values: Sequence[float | None]) -> float | None:
    present = [float(value) for value in values if value is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 4)


def _normalize_matching_text(text: str) -> str:
    unescaped = html_lib.unescape(_MARKDOWN_ESCAPE_RE.sub(r"\1", text))
    return re.sub(r"\s+", " ", unescaped.casefold()).strip()


# ---------------------------------------------------------------------------
# Manifest 读取与校验
# ---------------------------------------------------------------------------


def _read_json(path: str | Path, label: str) -> dict[str, Any]:
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取{label} {target}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ValueError(f"{label} {target} 顶层必须是对象")
    return {str(key): value for key, value in payload.items()}


def _validate_terms(
    raw: object,
    label: str,
    *,
    allow_empty: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} 必须是数组")
    if not raw and not allow_empty:
        raise ValueError(f"{label} 不能为空")
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ValueError(f"{label}[{index}] 必须是对象")
        name = _require_str(item.get("name"), f"{label}[{index}].name")
        if name in names:
            raise ValueError(f"{label} 分组名重复: {name}")
        names.add(name)
        any_values = item.get("any")
        if not isinstance(any_values, list) or not any_values:
            raise ValueError(f"{label}[{index}].any 必须是非空字符串数组")
        terms: list[str] = []
        for term in any_values:
            value = _require_str(term, f"{label}[{index}].any")
            if value in terms:
                raise ValueError(f"{label}[{index}].any 重复: {value}")
            terms.append(value)
        result.append({"name": name, "any": terms})
    return result


def _validate_forbidden_terms(raw: object, label: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{label} 必须是字符串数组")
    terms: list[str] = []
    for index, item in enumerate(raw):
        value = _require_str(item, f"{label}[{index}]")
        if value in terms:
            raise ValueError(f"{label} 重复: {value}")
        terms.append(value)
    return terms


def _validate_structure_expectations(raw: object, label: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} 必须是对象")
    valid_keys = set(structure_counts("").keys())
    result: dict[str, int] = {}
    for key, value in raw.items():
        if key not in valid_keys:
            raise ValueError(f"{label} 不支持的键: {key}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{label}.{key} 必须是正整数")
        result[str(key)] = value
    return result


def _validate_search(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("search 必须是对象")
    enabled = _require_bool(raw.get("enabled", True), "search.enabled")
    k = raw.get("k", 10)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 100:
        raise ValueError("search.k 必须是 1-100 的整数")
    language = raw.get("language", "en")
    if not isinstance(language, str):
        raise ValueError("search.language 必须是字符串")
    raw_providers = raw.get("providers", [])
    if not isinstance(raw_providers, list) or (enabled and not raw_providers):
        raise ValueError("search.providers 必须是数组，且启用时非空")
    providers: list[str] = []
    for item in raw_providers:
        name = _require_str(item, "search.providers").lower()
        if name not in KEYLESS_PROVIDERS:
            raise ValueError(f"真实基准只允许匿名免费 provider，拒绝: {name}")
        if name in providers:
            raise ValueError(f"search.providers 重复: {name}")
        providers.append(name)
    raw_fusion = raw.get("fusion_providers", providers)
    if not isinstance(raw_fusion, list) or (enabled and not raw_fusion):
        raise ValueError("search.fusion_providers 必须是数组，且启用时非空")
    fusion_providers: list[str] = []
    for item in raw_fusion:
        name = _require_str(item, "search.fusion_providers").lower()
        if name not in providers:
            raise ValueError(f"search.fusion_providers 未在 providers 中声明: {name}")
        if name in fusion_providers:
            raise ValueError(f"search.fusion_providers 重复: {name}")
        fusion_providers.append(name)
    fusion_mode = raw.get("fusion_mode", "balanced")
    if fusion_mode not in _FUSION_LIMITS:
        raise ValueError("search.fusion_mode 必须是 balanced 或 deep")
    if len(fusion_providers) > _FUSION_LIMITS[str(fusion_mode)]:
        raise ValueError(
            f"search.fusion_providers 数量超过 {fusion_mode} 模式上限 "
            f"{_FUSION_LIMITS[str(fusion_mode)]}，请显式裁剪"
        )
    budget = _require_positive_number(
        raw.get("fusion_budget_seconds", 30), "search.fusion_budget_seconds"
    )
    raw_pricing = raw.get("pricing", {})
    if not isinstance(raw_pricing, Mapping):
        raise ValueError("search.pricing 必须是对象")
    currency = _require_str(raw_pricing.get("currency", "USD"), "search.pricing.currency")
    tier = _require_str(raw_pricing.get("tier", "anonymous_free"), "search.pricing.tier")
    raw_rates = raw_pricing.get("per_call", {})
    if not isinstance(raw_rates, Mapping):
        raise ValueError("search.pricing.per_call 必须是对象")
    per_call: dict[str, float | None] = {}
    for provider in providers:
        rate = raw_rates.get(provider)
        if rate is None:
            per_call[provider] = None
        elif (
            isinstance(rate, bool)
            or not isinstance(rate, (int, float))
            or not math.isfinite(float(rate))
            or float(rate) < 0
        ):
            raise ValueError(f"search.pricing.per_call.{provider} 必须是非负有限数或 null")
        else:
            per_call[provider] = float(rate)
    unknown_rate_providers = sorted(set(raw_rates) - set(providers))
    if unknown_rate_providers:
        raise ValueError(
            "search.pricing.per_call 含未声明 provider: " + ", ".join(unknown_rate_providers)
        )
    pricing_note = raw_pricing.get("note", "")
    if not isinstance(pricing_note, str):
        raise ValueError("search.pricing.note 必须是字符串")

    raw_queries = raw.get("queries", [])
    if not isinstance(raw_queries, list):
        raise ValueError("search.queries 必须是数组")
    if enabled and not raw_queries:
        raise ValueError("search.queries 在启用时不能为空")
    queries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_queries):
        if not isinstance(item, Mapping):
            raise ValueError(f"search.queries[{index}] 必须是对象")
        query_id = _require_str(item.get("id"), f"search.queries[{index}].id")
        if query_id in seen_ids:
            raise ValueError(f"search.queries id 重复: {query_id}")
        seen_ids.add(query_id)
        query_text = _require_str(item.get("query"), f"search.queries[{query_id}].query")
        intent = item.get("intent", "")
        if not isinstance(intent, str):
            raise ValueError(f"search.queries[{query_id}].intent 必须是字符串")
        raw_qrels = item.get("qrels")
        qrels = normalize_qrels(raw_qrels) if raw_qrels is not None else {}
        if not any(grade > 0 for grade in qrels.values()):
            raise ValueError(f"search.queries[{query_id}] 需要至少一个正相关 qrels")
        raw_domains = item.get("expected_domains", [])
        if not isinstance(raw_domains, list) or not raw_domains:
            raise ValueError(f"search.queries[{query_id}].expected_domains 必须是非空数组")
        domains: list[str] = []
        for domain in raw_domains:
            value = _require_str(domain, f"search.queries[{query_id}].expected_domains").lower()
            if "/" in value or "://" in value or " " in value:
                raise ValueError(f"search.queries[{query_id}].expected_domains 非法域名: {value}")
            domains.append(value.removeprefix("www."))
        queries.append(
            {
                "id": query_id,
                "query": query_text,
                "intent": intent.strip(),
                "qrels": qrels,
                "expected_domains": domains,
            }
        )
    return {
        "enabled": enabled,
        "k": k,
        "language": language.strip(),
        "providers": providers,
        "fusion_providers": fusion_providers,
        "fusion_mode": fusion_mode,
        "fusion_budget_seconds": budget,
        "pricing": {
            "currency": currency,
            "tier": tier,
            "per_call": per_call,
            "note": pricing_note.strip(),
        },
        "queries": queries,
    }


def _validate_fetch(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("fetch 必须是对象")
    enabled = _require_bool(raw.get("enabled", True), "fetch.enabled")
    timeout = _require_positive_number(
        raw.get("timeout_seconds", 15), "fetch.timeout_seconds"
    )
    retries = raw.get("retries", 1)
    if isinstance(retries, bool) or not isinstance(retries, int) or not 1 <= retries <= 10:
        raise ValueError("fetch.retries 必须是 1-10 的整数")
    thresholds = {
        "recall": _require_unit_interval(
            raw.get("success_recall_threshold", 0.8), "fetch.success_recall_threshold"
        ),
        "accuracy": _require_unit_interval(
            raw.get("success_accuracy_threshold", 0.8), "fetch.success_accuracy_threshold"
        ),
        "structure": _require_unit_interval(
            raw.get("success_structure_threshold", 0.8),
            "fetch.success_structure_threshold",
        ),
    }
    raw_samples = raw.get("samples", [])
    if not isinstance(raw_samples, list):
        raise ValueError("fetch.samples 必须是数组")
    if enabled and not raw_samples:
        raise ValueError("fetch.samples 在启用时不能为空")
    samples: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_samples):
        if not isinstance(item, Mapping):
            raise ValueError(f"fetch.samples[{index}] 必须是对象")
        sample_id = _require_str(item.get("id"), f"fetch.samples[{index}].id")
        if sample_id in seen_ids:
            raise ValueError(f"fetch.samples id 重复: {sample_id}")
        seen_ids.add(sample_id)
        url = _require_str(item.get("url"), f"fetch.samples[{sample_id}].url")
        if not is_public_url(url):
            raise ValueError(f"fetch.samples[{sample_id}].url 必须是公网 http(s) URL")
        kind = _require_str(item.get("kind", "static"), f"fetch.samples[{sample_id}].kind")
        if kind not in ("static", "js", "failure_control"):
            raise ValueError(f"fetch.samples[{sample_id}].kind 不支持: {kind}")
        raw_modes = item.get("modes")
        if not isinstance(raw_modes, list) or not raw_modes:
            raise ValueError(f"fetch.samples[{sample_id}].modes 必须是非空数组")
        modes: list[str] = []
        for raw_mode in raw_modes:
            mode = _require_str(raw_mode, f"fetch.samples[{sample_id}].modes").lower()
            if mode not in _FETCH_MODES:
                raise ValueError(
                    f"fetch.samples[{sample_id}].modes 只允许 {', '.join(_FETCH_MODES)}: {mode}"
                )
            if mode in modes:
                raise ValueError(f"fetch.samples[{sample_id}].modes 重复: {mode}")
            modes.append(mode)
        expect_success = _require_bool(
            item.get("expect_success", True), f"fetch.samples[{sample_id}].expect_success"
        )
        expected_terms = _validate_terms(
            item.get("expected_terms", []),
            f"fetch.samples[{sample_id}].expected_terms",
            allow_empty=not expect_success,
        )
        forbidden_terms = _validate_forbidden_terms(
            item.get("forbidden_terms", []),
            f"fetch.samples[{sample_id}].forbidden_terms",
        )
        structure = _validate_structure_expectations(
            item.get("structure_expectations", {}),
            f"fetch.samples[{sample_id}].structure_expectations",
        )
        if expect_success and not expected_terms and not forbidden_terms and not structure:
            raise ValueError(f"fetch.samples[{sample_id}] 至少需要一种质量期望")
        expected_status: int | None = None
        if "expected_status" in item:
            status = item["expected_status"]
            if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
                raise ValueError(f"fetch.samples[{sample_id}].expected_status 非法")
            expected_status = status
        if not expect_success and kind != "failure_control":
            raise ValueError(f"fetch.samples[{sample_id}] expect_success=false 仅用于 failure_control")
        if kind == "failure_control" and expect_success:
            raise ValueError(f"fetch.samples[{sample_id}] failure_control 必须 expect_success=false")
        public_fixture = _require_bool(
            item.get("public_fixture", False),
            f"fetch.samples[{sample_id}].public_fixture",
        )
        if public_fixture and (not expect_success or kind == "failure_control"):
            raise ValueError(
                f"fetch.samples[{sample_id}].public_fixture 仅允许期望成功的公开页面"
            )
        note = item.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"fetch.samples[{sample_id}].note 必须是字符串")
        samples.append(
            {
                "id": sample_id,
                "url": url,
                "kind": kind,
                "modes": modes,
                "expect_success": expect_success,
                "expected_status": expected_status,
                "expected_terms": expected_terms,
                "forbidden_terms": forbidden_terms,
                "structure_expectations": structure,
                "public_fixture": public_fixture,
                "note": note.strip(),
            }
        )
    return {
        "enabled": enabled,
        "timeout_seconds": timeout,
        "retries": retries,
        "thresholds": thresholds,
        "samples": samples,
    }


def load_live_manifest(path: str | Path | None = None) -> dict[str, Any]:
    """读取并校验真实基准 manifest；纯本地操作，不触网。"""
    target = Path(path) if path is not None else DEFAULT_LIVE_MANIFEST
    payload = _read_json(target, "live 基准 manifest")
    schema = payload.get("schema_version", 1)
    if schema != 1:
        raise ValueError("live 基准 manifest 仅支持 schema_version=1")
    name = _require_str(payload.get("name", target.stem), "name")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description 必须是字符串")
    return {
        "schema_version": 1,
        "name": name,
        "description": description.strip(),
        "search": _validate_search(payload.get("search", {"enabled": False})),
        "fetch": _validate_fetch(payload.get("fetch", {"enabled": False})),
    }


# ---------------------------------------------------------------------------
# 抓取：子进程封装、安全智能路由与评分
# ---------------------------------------------------------------------------


def _find_bash() -> str | None:
    configured = os.environ.get("SMART3W_BENCH_BASH", "").strip()
    if configured and Path(configured).is_file():
        return configured
    candidates: list[Path] = []
    if os.name == "nt":
        for base in (
            os.environ.get("ProgramFiles", "C:/Program Files"),
            os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if base:
                candidates.append(Path(base) / "Git/bin/bash.exe")
                candidates.append(Path(base) / "Git/usr/bin/bash.exe")
        candidates.append(Path("C:/Program Files/Git/bin/bash.exe"))
        found = shutil.which("bash")
        if found:
            lowered = found.lower()
            if "system32" not in lowered and "windowsapps" not in lowered:
                candidates.append(Path(found))
    else:
        candidates.extend([Path("/bin/bash"), Path("/usr/bin/bash")])
        found = shutil.which("bash")
        if found:
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _parse_method(output: str) -> str:
    match = _METHOD_RE.search(output)
    return match.group(1).lower() if match else "unknown"


def _read_http_meta(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(key): value for key, value in payload.items()} if isinstance(payload, Mapping) else {}


def _looks_like_html(content: str, content_type: str = "") -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in ("text/html", "application/xhtml+xml"):
        return True
    return bool(_HTML_SNIFF_RE.search(content[:4096]))


def _compress_html_to_markdown(html_text: str) -> str:
    with tempfile.TemporaryDirectory(prefix="smart3w-live-compress-") as tmp_dir:
        source = Path(tmp_dir) / "input.html"
        target = Path(tmp_dir) / "output.md"
        source.write_text(html_text, encoding="utf-8")
        if not compress_html(str(source), str(target)) or not target.is_file():
            return ""
        return target.read_text(encoding="utf-8")


def _run_fetch_once(
    mode: str,
    url: str,
    *,
    timeout_seconds: float,
    retries: int,
    compress: bool = True,
) -> FetchAttempt:
    """执行一次 scripts/fetch.sh；只允许 get/smart/fetch，且仅公网 URL。"""
    if mode not in _FETCH_MODES:
        raise ValueError(f"不允许的抓取模式: {mode}")
    if not is_public_url(url):
        raise ValueError("真实抓取只允许公网 http(s) URL")
    bash = _find_bash()
    if bash is None:
        return FetchAttempt(
            rc=127,
            content="",
            elapsed_ms=0,
            method="unknown",
            http_status=None,
            content_type="",
            final_url=_display_url(url),
            error="找不到可用的 bash 可执行文件",
        )
    script = Path(__file__).resolve().with_name("scripts") / "fetch.sh"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="smart3w-live-fetch-") as tmp_dir:
        content_path = Path(tmp_dir) / "content.out"
        meta_path = Path(tmp_dir) / "http.json"
        command = [
            bash,
            str(script),
            mode,
            url,
            str(content_path),
            "--timeout",
            str(int(max(1, math.ceil(timeout_seconds)))),
            "--retry",
            str(retries),
            "--http-meta",
            str(meta_path),
        ]
        if not compress:
            command.append("--no-compress")
        env = os.environ.copy()
        env.setdefault("NO_COLOR", "1")
        # fetch.sh 默认调用 PATH 上的 python3（可能是另一个运行时）；强制与当前
        # 基准解释器一致，避免测成缺依赖的环境而不是目标运行环境。
        env["SMART3W_PYTHON"] = sys.executable
        try:
            completed = subprocess.run(
                command,
                cwd=str(script.parent.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(45.0, timeout_seconds * 5 + 15),
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return FetchAttempt(
                rc=124,
                content="",
                elapsed_ms=int(round((time.monotonic() - started) * 1000)),
                method="unknown",
                http_status=None,
                content_type="",
                final_url=_display_url(url),
                error=f"fetch.sh 子进程超时（{mode}）",
            )
        except OSError as exc:
            return FetchAttempt(
                rc=126,
                content="",
                elapsed_ms=int(round((time.monotonic() - started) * 1000)),
                method="unknown",
                http_status=None,
                content_type="",
                final_url=_display_url(url),
                error=sanitize_error(f"启动 fetch.sh 失败: {exc}"),
            )
        elapsed = int(round((time.monotonic() - started) * 1000))
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        rc = int(completed.returncode)
        content = ""
        if rc == 0 and content_path.is_file():
            try:
                content = content_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
        meta = _read_http_meta(meta_path)
        status_value = meta.get("status")
        http_status = (
            int(status_value)
            if isinstance(status_value, int) and not isinstance(status_value, bool) and 100 <= status_value <= 599
            else None
        )
        content_type = meta.get("content_type")
        content_type = content_type.split(";", 1)[0].strip().lower() if isinstance(content_type, str) else ""
        final_url = meta.get("final_url")
        if not isinstance(final_url, str) or not final_url.strip():
            final_url = url
        else:
            final_url = _display_url(final_url) or _display_url(url)
        method = _parse_method(stdout + "\n" + stderr) if rc == 0 else "unknown"
        error = "" if rc == 0 else sanitize_error(stderr or stdout or f"fetch.sh 退出码 {rc}")
        return FetchAttempt(
            rc=rc,
            content=content,
            elapsed_ms=elapsed,
            method=method,
            http_status=http_status,
            content_type=content_type,
            final_url=final_url,
            error=error,
        )


def _exec_get(url: str, timeout_seconds: float, retries: int) -> ModeExecution:
    attempt = _run_fetch_once(
        "get", url, timeout_seconds=timeout_seconds, retries=retries, compress=True
    )
    content = attempt.content if attempt.rc == 0 else ""
    if not content:
        return ModeExecution(
            rc=attempt.rc if attempt.rc != 0 else 1,
            content="",
            elapsed_ms=attempt.elapsed_ms,
            method=None,
            http_status=attempt.http_status,
            content_type=attempt.content_type,
            final_url=attempt.final_url,
            error=attempt.error or "空内容",
        )
    return ModeExecution(
        rc=0,
        content=content,
        elapsed_ms=attempt.elapsed_ms,
        method=attempt.method,
        http_status=attempt.http_status,
        content_type=attempt.content_type,
        final_url=attempt.final_url,
        error="",
    )


def _exec_fetch(url: str, timeout_seconds: float, retries: int) -> ModeExecution:
    attempt = _run_fetch_once(
        "fetch", url, timeout_seconds=timeout_seconds, retries=retries, compress=True
    )
    content = attempt.content if attempt.rc == 0 else ""
    if not content:
        return ModeExecution(
            rc=attempt.rc if attempt.rc != 0 else 1,
            content="",
            elapsed_ms=attempt.elapsed_ms,
            method=None,
            http_status=attempt.http_status,
            content_type=attempt.content_type,
            final_url=attempt.final_url,
            error=attempt.error or "空内容",
            browser_attempted=True,
            browser_error=sanitize_error(attempt.error or "显式浏览器抓取未返回内容"),
        )
    return ModeExecution(
        rc=0,
        content=content,
        elapsed_ms=attempt.elapsed_ms,
        method=attempt.method,
        http_status=attempt.http_status,
        content_type=attempt.content_type,
        final_url=attempt.final_url,
        error="",
        browser_attempted=True,
    )


def _exec_smart(url: str, timeout_seconds: float, retries: int) -> ModeExecution:
    """安全智能路由：HTTP-only → 质量门控 → 显式非 stealthy 浏览器；绝不调用 stealthy。"""
    started = time.monotonic()
    get_attempt = _run_fetch_once(
        "get", url, timeout_seconds=timeout_seconds, retries=retries, compress=False
    )
    raw_ok = get_attempt.rc == 0 and bool(get_attempt.content)
    if get_attempt.rc in (2, 4) and not raw_ok:
        return ModeExecution(
            rc=get_attempt.rc,
            content="",
            elapsed_ms=get_attempt.elapsed_ms,
            method=None,
            http_status=get_attempt.http_status,
            content_type=get_attempt.content_type,
            final_url=get_attempt.final_url,
            error=get_attempt.error or "请求被安全策略或 robots 拒绝",
        )
    quality_verdict = ""
    quality_reasons: list[str] = []
    if raw_ok:
        quality = assess_page_quality(
            get_attempt.content, get_attempt.content_type or "text/html"
        )
        quality_verdict = str(quality.get("verdict") or "")
        raw_reasons = quality.get("reasons")
        if isinstance(raw_reasons, list):
            quality_reasons = [str(reason) for reason in raw_reasons]

    if raw_ok and quality_verdict != "suspect":
        content = (
            _compress_html_to_markdown(get_attempt.content)
            if _looks_like_html(get_attempt.content, get_attempt.content_type)
            else get_attempt.content
        )
        elapsed = int(round((time.monotonic() - started) * 1000))
        if content:
            return ModeExecution(
                rc=0,
                content=content,
                elapsed_ms=elapsed,
                method=get_attempt.method if get_attempt.method != "unknown" else "python-http",
                http_status=get_attempt.http_status,
                content_type=get_attempt.content_type,
                final_url=get_attempt.final_url,
                error="",
                quality_verdict=quality_verdict,
                quality_reasons=quality_reasons,
            )

    browser_attempted = True
    fetch_attempt = _run_fetch_once(
        "fetch", url, timeout_seconds=timeout_seconds, retries=retries, compress=True
    )
    if fetch_attempt.rc == 0 and fetch_attempt.content:
        elapsed = int(round((time.monotonic() - started) * 1000))
        return ModeExecution(
            rc=0,
            content=fetch_attempt.content,
            elapsed_ms=elapsed,
            method=fetch_attempt.method if fetch_attempt.method != "unknown" else "scrapling-http",
            http_status=fetch_attempt.http_status or get_attempt.http_status,
            content_type=fetch_attempt.content_type or "text/html",
            final_url=fetch_attempt.final_url or get_attempt.final_url,
            error="",
            browser_attempted=True,
            quality_verdict=quality_verdict,
            quality_reasons=quality_reasons,
        )
    browser_error = sanitize_error(fetch_attempt.error or "显式浏览器抓取未返回内容")
    elapsed = int(round((time.monotonic() - started) * 1000))
    if raw_ok:
        content = (
            _compress_html_to_markdown(get_attempt.content)
            if _looks_like_html(get_attempt.content, get_attempt.content_type)
            else get_attempt.content
        )
        if content:
            return ModeExecution(
                rc=0,
                content=content,
                elapsed_ms=elapsed,
                method=get_attempt.method if get_attempt.method != "unknown" else "python-http",
                http_status=get_attempt.http_status,
                content_type=get_attempt.content_type,
                final_url=get_attempt.final_url,
                error="",
                browser_attempted=True,
                browser_error=browser_error,
                quality_verdict=quality_verdict,
                quality_reasons=quality_reasons,
                fallback_used=True,
            )
    return ModeExecution(
        rc=fetch_attempt.rc if fetch_attempt.rc != 0 else (get_attempt.rc or 1),
        content="",
        elapsed_ms=elapsed,
        method=None,
        http_status=fetch_attempt.http_status or get_attempt.http_status,
        content_type=fetch_attempt.content_type or get_attempt.content_type,
        final_url=fetch_attempt.final_url or get_attempt.final_url,
        error=sanitize_error(browser_error or get_attempt.error or "智能抓取失败"),
        browser_attempted=browser_attempted,
        browser_error=browser_error,
        quality_verdict=quality_verdict,
        quality_reasons=quality_reasons,
    )


def _execute_fetch_mode(
    url: str, mode: str, timeout_seconds: float, retries: int
) -> ModeExecution:
    if mode == "get":
        return _exec_get(url, timeout_seconds, retries)
    if mode == "fetch":
        return _exec_fetch(url, timeout_seconds, retries)
    if mode == "smart":
        return _exec_smart(url, timeout_seconds, retries)
    raise ValueError(f"不支持的模式: {mode}")


def _domain_matches(url: str, expected_domains: Sequence[str]) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return bool(host) and any(
        host == domain or host.endswith("." + domain) for domain in expected_domains
    )


def _evaluate_fetch_sample(
    sample: Mapping[str, Any],
    mode: str,
    execution: ModeExecution,
    thresholds: Mapping[str, float],
) -> tuple[dict[str, Any], str]:
    content = execution.content if execution.rc == 0 else ""
    has_content = bool(content)
    normalized = _normalize_matching_text(content) if has_content else ""
    expected_groups = sample.get("expected_terms") or []
    matched_groups: list[str] = []
    missing_groups: list[str] = []
    for group in expected_groups:
        if not isinstance(group, Mapping):
            continue
        name = str(group.get("name") or "")
        candidates = [str(term) for term in group.get("any", [])]
        if has_content and any(_normalize_matching_text(term) in normalized for term in candidates):
            matched_groups.append(name)
        else:
            missing_groups.append(name)
    recall: float | None = (
        round(len(matched_groups) / len(expected_groups), 4) if expected_groups else None
    )
    forbidden = [str(term) for term in sample.get("forbidden_terms", [])]
    forbidden_found = [
        term
        for term in forbidden
        if has_content and _normalize_matching_text(term) in normalized
    ]
    if not has_content:
        accuracy: float | None = 0.0
    elif forbidden:
        accuracy = round(1.0 - len(forbidden_found) / len(forbidden), 4)
    else:
        accuracy = 1.0
    actual_structure = structure_counts(content) if has_content else {}
    expectations = sample.get("structure_expectations") or {}
    passed_structure: list[str] = []
    failed_structure: list[str] = []
    for key, minimum in expectations.items():
        actual = int(actual_structure.get(str(key), 0))
        if has_content and actual >= int(minimum):
            passed_structure.append(str(key))
        else:
            failed_structure.append(str(key))
    structure_fidelity: float | None = (
        round(len(passed_structure) / len(expectations), 4) if expectations else None
    )
    expect_success = bool(sample.get("expect_success", True))
    failure_reasons: list[str] = []
    if expect_success:
        if not has_content:
            failure_reasons.append("empty_content")
        if recall is not None and recall < float(thresholds["recall"]):
            failure_reasons.append("recall_below_threshold")
        if accuracy is not None and accuracy < float(thresholds["accuracy"]):
            failure_reasons.append("accuracy_below_threshold")
        if (
            structure_fidelity is not None
            and structure_fidelity < float(thresholds["structure"])
        ):
            failure_reasons.append("structure_below_threshold")
        success = not failure_reasons
    else:
        expected_status = sample.get("expected_status")
        base_handled = (not has_content) and execution.rc != 0
        status_matches = (
            expected_status is None
            or execution.http_status is None
            or execution.http_status == expected_status
        )
        success = base_handled and status_matches
        if not base_handled:
            failure_reasons.append("failure_control_expected_but_got_content_or_2xx")
        if base_handled and not status_matches:
            failure_reasons.append("unexpected_status")
    content_bytes = len(content.encode("utf-8"))
    row: dict[str, Any] = {
        "mode": mode,
        "success": success,
        "expect_success": expect_success,
        "content_recovered": has_content,
        "latency_ms": max(0, execution.elapsed_ms),
        "recall": recall,
        "accuracy": accuracy,
        "structure_fidelity": structure_fidelity,
        "matched_term_groups": matched_groups,
        "missing_term_groups": missing_groups,
        "forbidden_terms_found": forbidden_found,
        "structure_counts": actual_structure if has_content else {},
        "structure_passed": passed_structure,
        "structure_failed": failed_structure,
        "failure_reasons": failure_reasons,
        "method": execution.method if has_content else None,
        "http_status": execution.http_status,
        "content_type": execution.content_type,
        "final_url": execution.final_url,
        "content_bytes": content_bytes,
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()
        if has_content
        else None,
        "error": sanitize_error(execution.error) if execution.error else "",
        "browser_attempted": execution.browser_attempted,
        "browser_error": sanitize_error(execution.browser_error) if execution.browser_error else "",
        "quality_verdict": execution.quality_verdict,
        "quality_reasons": list(execution.quality_reasons),
        "fallback_used": execution.fallback_used,
    }
    if not expect_success:
        row["expected_status"] = sample.get("expected_status")
    return row, content


def _fit_check_fixture(sample: Mapping[str, Any]) -> bool:
    return bool(sample.get("public_fixture")) and bool(sample.get("expect_success", True)) and sample.get("kind") != "failure_control"


def _write_fixture(
    record_dir: Path,
    sample: Mapping[str, Any],
    row: Mapping[str, Any],
    content: str,
    captured_at: str,
) -> dict[str, Any]:
    filename = f"{_slug(str(sample.get('id', 'sample')))}--{_slug(str(row.get('mode', 'mode')))}.json"
    excerpt = sanitize_fixture_excerpt(content)
    payload = {
        "schema_version": 1,
        "kind": "smart3w-live-public-fixture",
        "sample_id": str(sample.get("id", "")),
        "url": _display_url(str(sample.get("url", ""))),
        "mode": str(row.get("mode", "")),
        "captured_at": captured_at,
        "smart3w_version": __version__,
        "content_sha256": row.get("content_sha256"),
        "content_bytes": row.get("content_bytes"),
        "excerpt": excerpt,
        "excerpt_truncated": len(excerpt) < len(content),
        "sanitization": "redact_secrets+strip script/style+limit_excerpt; public_fixture only",
    }
    target = record_dir / filename
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "sample_id": str(sample.get("id", "")),
        "mode": str(row.get("mode", "")),
        "file": filename,
        "content_sha256": row.get("content_sha256"),
        "content_bytes": row.get("content_bytes"),
        "excerpt_bytes": len(excerpt.encode("utf-8")),
    }


# ---------------------------------------------------------------------------
# 搜索：严格匿名档调用、单源与融合测量
# ---------------------------------------------------------------------------


def _search_anonymous(
    provider_name: str,
    query: str,
    *,
    count: int,
    language: str,
    intent: str = "",
) -> list[dict[str, Any]]:
    """严格匿名档调用：不读取 key 配置、不调用 keyed 路径、不做跨档重试。"""
    provider = PROVIDERS.get(provider_name)
    if provider is None:
        raise ValueError(f"未知 provider: {provider_name}")
    if not provider.keyless_capable or provider_name not in KEYLESS_PROVIDERS:
        raise ValueError(f"provider 不支持匿名免费档: {provider_name}")
    rows = provider.search(
        query,
        parse_query(query),
        count,
        language,
        "",
        False,
        intent=intent,
        prefer_keyless=True,
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        item = row.to_dict()
        item["access_mode"] = "anonymous"
        result.append(item)
    return result


def _estimate_cost(
    per_call: Mapping[str, float | None],
    calls_by_provider: Mapping[str, int],
) -> float | None:
    total = 0.0
    for provider, calls in calls_by_provider.items():
        if calls <= 0:
            continue
        rate = per_call.get(provider)
        if rate is None:
            return None
        total += float(rate) * calls
    return round(total, 8)


def _search_row(
    query: Mapping[str, Any],
    mode: str,
    results: Sequence[Mapping[str, Any]],
    *,
    k: int,
    latency_ms: int,
    success: bool,
    error: str,
    fusion_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    top = [dict(item) for item in results if isinstance(item, Mapping)][:k]
    qrels = query.get("qrels") or {}
    ranking = score_ranking(top, qrels, k=k)
    matched: list[dict[str, Any]] = []
    for rank, item in enumerate(top, start=1):
        key = normalize_result_url(item.get("url"))
        grade = int(qrels.get(key, 0)) if key else 0
        if key in qrels and grade > 0:
            matched.append({"rank": rank, "url": key, "relevance": grade})
    domains = [str(domain) for domain in query.get("expected_domains", [])]
    domain_hit = any(
        isinstance(item.get("url"), str) and _domain_matches(str(item["url"]), domains)
        for item in top
    )
    row: dict[str, Any] = {
        "query_id": str(query.get("id", "")),
        "query": str(query.get("query", "")),
        "mode": mode,
        "k": k,
        "has_qrels": bool(ranking["has_qrels"]),
        "success": bool(success),
        "latency_ms": max(0, int(latency_ms)),
        "result_count": int(ranking["result_count"]),
        "ndcg_at_k": ranking["ndcg_at_k"],
        "mrr": ranking["mrr"],
        "hit_at_k": ranking["hit_at_k"],
        "first_relevant_rank": ranking["first_relevant_rank"],
        "expected_domain_hit": bool(domain_hit),
        "judged_matches": matched,
        "error": sanitize_error(error) if error else "",
    }
    if fusion_info is not None:
        row["fusion"] = dict(fusion_info)
    return row


def _run_live_search(search_cfg: Mapping[str, Any]) -> dict[str, Any]:
    providers = list(search_cfg["providers"])
    fusion_providers = list(search_cfg["fusion_providers"])
    k = int(search_cfg["k"])
    language = str(search_cfg["language"])
    pricing = dict(search_cfg["pricing"])
    per_call: dict[str, float | None] = dict(pricing["per_call"])
    queries: list[dict[str, Any]] = list(search_cfg["queries"])
    rows: list[dict[str, Any]] = []
    calls_by_mode: dict[str, dict[str, int]] = {
        mode: {name: 0 for name in providers} for mode in providers
    }
    calls_by_mode["fusion"] = {name: 0 for name in fusion_providers}

    for query in queries:
        query_text = str(query["query"])
        intent = str(query.get("intent") or "")
        for provider_name in providers:
            calls_by_mode[provider_name][provider_name] += 1
            started = time.monotonic()
            results: list[dict[str, Any]] = []
            error = ""
            try:
                results = _search_anonymous(
                    provider_name,
                    query_text,
                    count=k,
                    language=language,
                    intent=intent,
                )
            except Exception as exc:  # noqa: BLE001 - 单 provider 失败不应中断整轮
                error = sanitize_error(f"{type(exc).__name__}: {exc}")
            latency_ms = int(round((time.monotonic() - started) * 1000))
            success = bool(results) and not error
            if not error and not results:
                error = "provider 返回空结果"
            rows.append(
                _search_row(
                    query,
                    provider_name,
                    results,
                    k=k,
                    latency_ms=latency_ms,
                    success=success,
                    error=error,
                )
            )

        def call_provider(name: str) -> list[dict[str, Any]]:
            calls_by_mode["fusion"][name] = calls_by_mode["fusion"].get(name, 0) + 1
            return _search_anonymous(
                name,
                query_text,
                count=k,
                language=language,
                intent=intent,
            )

        started = time.monotonic()
        fusion_output: Mapping[str, Any] = {}
        fusion_error = ""
        try:
            fusion_output = run_fusion(
                fusion_providers,
                call_provider,
                mode=str(search_cfg["fusion_mode"]),
                budget_seconds=float(search_cfg["fusion_budget_seconds"]),
                count=k,
                max_results=k,
            )
        except Exception as exc:  # noqa: BLE001 - 记录为实测失败
            fusion_error = sanitize_error(f"{type(exc).__name__}: {exc}")
        latency_ms = int(round((time.monotonic() - started) * 1000))
        raw_fusion_results = fusion_output.get("results", [])
        fusion_results = (
            [dict(item) for item in raw_fusion_results if isinstance(item, Mapping)]
            if isinstance(raw_fusion_results, list)
            else []
        )
        raw_succeeded = fusion_output.get("providers_succeeded", [])
        succeeded = [str(name) for name in raw_succeeded] if isinstance(raw_succeeded, list) else []
        raw_tried = fusion_output.get("providers_tried", [])
        tried = [str(name) for name in raw_tried] if isinstance(raw_tried, list) else []
        failures: list[dict[str, str]] = []
        raw_failures = fusion_output.get("provider_failures", [])
        if isinstance(raw_failures, list):
            for failure in raw_failures:
                if isinstance(failure, Mapping):
                    failures.append(
                        {
                            "provider": str(failure.get("provider", "")),
                            "error": sanitize_error(failure.get("error", "")),
                        }
                    )
        fusion_meta = fusion_output.get("fusion")
        fusion_meta_map = fusion_meta if isinstance(fusion_meta, Mapping) else {}
        low_confidence = bool(fusion_meta_map.get("low_confidence", True))
        success = bool(fusion_results) and not fusion_error
        if not fusion_error and not fusion_results:
            if failures:
                fusion_error = "fusion 无结果: " + "; ".join(
                    f"{item['provider']}: {item['error']}" for item in failures
                )
            else:
                fusion_error = "fusion 返回空结果"
        fusion_info = {
            "mode": str(fusion_meta_map.get("mode", search_cfg["fusion_mode"])),
            "budget_seconds": float(search_cfg["fusion_budget_seconds"]),
            "providers_tried": tried,
            "providers_succeeded": succeeded,
            "providers_timed_out": [
                str(name) for name in fusion_meta_map.get("timed_out", [])
            ]
            if isinstance(fusion_meta_map.get("timed_out"), list)
            else [],
            "provider_failures": failures,
            "low_confidence": low_confidence,
        }
        rows.append(
            _search_row(
                query,
                "fusion",
                fusion_results,
                k=k,
                latency_ms=latency_ms,
                success=success,
                error=fusion_error,
                fusion_info=fusion_info,
            )
        )

    modes = [*providers, "fusion"]
    summary: dict[str, Any] = {}
    for mode in modes:
        mode_rows = [row for row in rows if row["mode"] == mode]
        ranking = summarize_ranking(mode_rows)
        total = len(mode_rows)
        latency = _latency_stats([int(row["latency_ms"]) for row in mode_rows])
        calls = dict(calls_by_mode[mode])
        estimated_calls = sum(calls.values())
        summary[mode] = {
            **ranking,
            "success_rate": round(
                sum(1 for row in mode_rows if row["success"]) / total, 4
            )
            if total
            else 0.0,
            "expected_domain_hit_rate": round(
                sum(1 for row in mode_rows if row["expected_domain_hit"]) / total, 4
            )
            if total
            else 0.0,
            "latency_ms": latency,
            "mean_latency_ms": latency["mean_ms"],
            "p50_latency_ms": latency["p50_ms"],
            "p95_latency_ms": latency["p95_ms"],
            "estimated_api_calls": estimated_calls,
            "calls_by_provider": calls,
            "estimated_api_cost": _estimate_cost(per_call, calls),
            "currency": pricing["currency"],
            "low_confidence_queries": (
                sum(1 for row in mode_rows if bool((row.get("fusion") or {}).get("low_confidence")))
                if mode == "fusion"
                else None
            ),
        }
    return {
        "enabled": True,
        "k": k,
        "language": language,
        "providers": providers,
        "fusion_providers": fusion_providers,
        "fusion_mode": search_cfg["fusion_mode"],
        "fusion_budget_seconds": search_cfg["fusion_budget_seconds"],
        "pricing": pricing,
        "cost_note": (
            "estimated_api_cost 仅按 manifest 显式 per_call 费率 × 本轮尝试调用次数估算，"
            "不是供应商账单；free/anonymous 的 0 表示直接价格，不表示无限额度；null 表示费率未知。"
        ),
        "modes": modes,
        "summary": summary,
        "queries": rows,
    }


def _run_live_fetch(fetch_cfg: Mapping[str, Any], record_dir: Path | None) -> dict[str, Any]:
    if record_dir is not None:
        record_dir.mkdir(parents=True, exist_ok=True)
    timeout = float(fetch_cfg["timeout_seconds"])
    retries = int(fetch_cfg["retries"])
    thresholds = dict(fetch_cfg["thresholds"])
    samples_out: list[dict[str, Any]] = []
    fixtures: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    for sample in fetch_cfg["samples"]:
        result_rows: list[dict[str, Any]] = []
        for mode in sample["modes"]:
            execution = _execute_fetch_mode(str(sample["url"]), str(mode), timeout, retries)
            row, content = _evaluate_fetch_sample(sample, str(mode), execution, thresholds)
            if record_dir is not None and content and _fit_check_fixture(sample):
                fixtures.append(
                    _write_fixture(
                        record_dir,
                        sample,
                        row,
                        content,
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    )
                )
            result_rows.append(row)
            all_rows.append({"sample_id": sample["id"], "kind": sample["kind"], **row})
        samples_out.append(
            {
                "id": sample["id"],
                "url": _display_url(str(sample["url"])),
                "kind": sample["kind"],
                "expect_success": sample["expect_success"],
                "public_fixture": sample["public_fixture"],
                "note": sample["note"],
                "results": result_rows,
            }
        )

    def summarize_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        attempted = len(rows)
        successes = sum(1 for row in rows if row["success"])
        latency = _latency_stats([int(row["latency_ms"]) for row in rows])
        return {
            "attempted": attempted,
            "successes": successes,
            "success_rate": round(successes / attempted, 4) if attempted else None,
            "mean_recall": _mean_or_none([row.get("recall") for row in rows]),
            "mean_accuracy": _mean_or_none([row.get("accuracy") for row in rows]),
            "mean_structure_fidelity": _mean_or_none([row.get("structure_fidelity") for row in rows]),
            "latency_ms": latency,
            "mean_latency_ms": latency["mean_ms"],
            "p95_latency_ms": latency["p95_ms"],
            "browser_attempted": sum(1 for row in rows if row["browser_attempted"]),
            "browser_failures": sum(
                1 for row in rows if row["browser_attempted"] and row.get("browser_error")
            ),
            "fallbacks": sum(1 for row in rows if row["fallback_used"]),
        }

    by_mode: dict[str, Any] = {}
    static_by_mode: dict[str, Any] = {}
    js_by_mode: dict[str, Any] = {}
    for mode in _FETCH_MODES:
        mode_rows = [
            row
            for row in all_rows
            if row["mode"] == mode and bool(row["expect_success"])
        ]
        by_mode[mode] = summarize_rows(mode_rows)
        static_by_mode[mode] = summarize_rows(
            [row for row in mode_rows if row["kind"] == "static"]
        )
        js_by_mode[mode] = summarize_rows(
            [row for row in mode_rows if row["kind"] == "js"]
        )
    controls = [row for row in all_rows if not bool(row["expect_success"])]
    control_summary = summarize_rows(controls)
    return {
        "enabled": True,
        "timeout_seconds": timeout,
        "retries": retries,
        "thresholds": thresholds,
        "smart_policy": (
            "get（HTTP-only）→ page_quality 门控 → 仅在失败或疑似 JS 外壳/挑战页时调用"
            "显式非 stealthy fetch；若浏览器失败则回退并保留 HTTP 结果；不调用 stealthy，"
            "不解验证码、不绕过反爬。"
        ),
        "mode_notes": {
            "get": "HTTP-only：smart3w Python HTTP，失败回退 curl。",
            "smart": "基准安全智能路由：get 原始 HTML + page_quality 门控 + 显式 fetch（非 stealthy）。",
            "fetch": "显式 scrapling HTTP 浏览器渲染（--real-chrome），不含 stealthy。",
        },
        "summary": {
            "by_mode": by_mode,
            "static_by_mode": static_by_mode,
            "js_by_mode": js_by_mode,
            "failure_controls": control_summary,
        },
        "samples": samples_out,
        "fixtures_recorded": fixtures,
    }


def _build_observations(report: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    observations: list[str] = []
    recommendations: list[str] = []
    search = report.get("search")
    if isinstance(search, Mapping) and search.get("enabled"):
        summary = search.get("summary")
        modes = search.get("modes")
        if isinstance(summary, Mapping) and isinstance(modes, list):
            parts: list[str] = []
            for mode in modes:
                item = summary.get(mode)
                if not isinstance(item, Mapping):
                    continue
                parts.append(
                    f"{mode}: 成功率 {item.get('success_rate')}, nDCG@{search.get('k')} "
                    f"{item.get('ndcg_at_k')}, Hit@{search.get('k')} {item.get('hit_at_k')}, "
                    f"平均 {item.get('mean_latency_ms')}ms, 调用 {item.get('estimated_api_calls')} 次"
                )
            if parts:
                observations.append("搜索单源/融合：" + "；".join(parts) + "。")
            fusion = summary.get("fusion")
            single_modes = [mode for mode in modes if mode != "fusion" and isinstance(summary.get(mode), Mapping)]
            if single_modes and isinstance(fusion, Mapping):
                best_single_ndcg = max(float(summary[m].get("ndcg_at_k") or 0.0) for m in single_modes)
                max_single_success = max(float(summary[m].get("success_rate") or 0.0) for m in single_modes)
                fusion_ndcg = float(fusion.get("ndcg_at_k") or 0.0)
                fusion_success = float(fusion.get("success_rate") or 0.0)
                observations.append(
                    f"融合（{search.get('fusion_providers')}, {search.get('fusion_mode')}）"
                    f"nDCG {fusion_ndcg} vs 最佳单源 {round(best_single_ndcg, 4)}；"
                    f"成功率 {fusion_success} vs 最佳单源 {round(max_single_success, 4)}；"
                    f"低置信查询 {fusion.get('low_confidence_queries')} 条。"
                )
                query_count = int(fusion.get("queries") or 0)
                if query_count < 10 or fusion_success < max_single_success or fusion_ndcg + 0.02 < best_single_ndcg:
                    recommendations.append(
                        "暂不建议仅凭本小样本把多源融合改为默认：保持按需/可配置启用，先扩大查询集、"
                        "重复采样并评估延迟与匿名额度稳定性。"
                    )
                else:
                    recommendations.append(
                        "本轮融合指标不低于最佳单源，但查询数仍少；建议仅做小流量灰度或按需启用，"
                        "不要直接改为全局默认。"
                    )
    fetch = report.get("fetch")
    if isinstance(fetch, Mapping) and fetch.get("enabled"):
        summary = fetch.get("summary")
        if isinstance(summary, Mapping):
            js_by_mode = summary.get("js_by_mode")
            if isinstance(js_by_mode, Mapping):
                parts = []
                for mode in _FETCH_MODES:
                    item = js_by_mode.get(mode)
                    if isinstance(item, Mapping):
                        parts.append(
                            f"{mode}: {item.get('successes')}/{item.get('attempted')} "
                            f"(成功率 {item.get('success_rate')}, 平均 {item.get('mean_latency_ms')}ms)"
                        )
                observations.append("JS 样本成功率：" + "；".join(parts) + "。")
                smart_js = js_by_mode.get("smart")
                get_js = js_by_mode.get("get")
                if (
                    isinstance(smart_js, Mapping)
                    and isinstance(get_js, Mapping)
                    and int(smart_js.get("attempted") or 0) > 0
                ):
                    smart_browser_attempts = int(smart_js.get("browser_attempted") or 0)
                    smart_successes = int(smart_js.get("successes") or 0)
                    get_successes = int(get_js.get("successes") or 0)
                    if smart_browser_attempts > 0:
                        delta = smart_successes - get_successes
                        delta_text = f"+{delta}" if delta > 0 else str(delta)
                        observations.append(
                            f"智能路由在 JS 样本上触发浏览器渲染升级 {smart_browser_attempts} 次，"
                            f"成功数 {smart_successes} vs HTTP-only {get_successes}（{delta_text}），"
                            "质量门控升级路径已在本轮真实页面生效。"
                        )
                        if delta > 0:
                            recommendations.append(
                                "保持 HTTP-only 优先、仅对疑似外壳按质量门控升级浏览器；"
                                "智能升级的延迟高于纯 HTTP，应继续用真实页面衡量收益，不全局启用浏览器。"
                            )
                    elif (
                        int(get_js.get("successes") or 0) < int(get_js.get("attempted") or 0)
                    ):
                        observations.append(
                            "智能路由在本轮 JS 样本上未触发浏览器升级（browser_attempted=0），"
                            "成功率与 HTTP-only 相同；实测 page_quality 门控未将这些低可见文本的 JS 外壳判为 suspect，"
                            "仅靠现有自动降级无法恢复其正文。"
                        )
                        recommendations.append(
                            "在扩大浏览器覆盖前，优先改进 page_quality 对 JS 外壳/挂载点的识别，"
                            "并增加真实外壳回归；仍不启用 stealthy、不解验证码或绕过反爬。"
                        )
            by_mode = summary.get("by_mode")
            if isinstance(by_mode, Mapping):
                parts = []
                for mode in _FETCH_MODES:
                    item = by_mode.get(mode)
                    if isinstance(item, Mapping):
                        parts.append(
                            f"{mode}: {item.get('successes')}/{item.get('attempted')}, "
                            f"Recall {item.get('mean_recall')}, Accuracy {item.get('mean_accuracy')}, "
                            f"Structure {item.get('mean_structure_fidelity')}, "
                            f"平均 {item.get('mean_latency_ms')}ms, P95 {item.get('p95_latency_ms')}ms"
                        )
                observations.append("全部期望成功的抓取样本：" + "；".join(parts) + "。")
            controls = summary.get("failure_controls")
            if isinstance(controls, Mapping) and controls.get("attempted"):
                observations.append(
                    f"失败控制样本（403）：{controls.get('successes')}/{controls.get('attempted')} "
                    "按预期被识别为失败并返回空内容。"
                )
            browser_attempts = 0
            browser_failures = 0
            for mode_item in (by_mode.values() if isinstance(by_mode, Mapping) else ()):
                if isinstance(mode_item, Mapping):
                    browser_attempts += int(mode_item.get("browser_attempted") or 0)
                    browser_failures += int(mode_item.get("browser_failures") or 0)
            recommendations.append(
                "抓取默认继续保持 HTTP-only 优先、按需浏览器升级；不要全局启用浏览器（延迟与运行环境成本高）。"
            )
            if browser_failures > 0:
                browser_note = (
                    f"本轮浏览器尝试 {browser_attempts} 次，其中 {browser_failures} 次导航/执行失败，"
                    "应先确认 Chrome/Playwright/代理环境并区分导航失败与抽取质量失败；"
                )
            elif browser_attempts > 0:
                browser_note = (
                    f"本轮显式浏览器导航/执行未见失败（尝试 {browser_attempts} 次），"
                    "剩余失败或低分应优先从正文抽取洁净度、禁词残留与指标阈值定位，而不是退回反爬绕过；"
                )
            else:
                browser_note = "本轮没有浏览器尝试，暂无显式渲染可用性证据；"
            recommendations.append(
                browser_note + "不建议把 stealthy、解验证码或绕过反爬作为默认或 Benchmark 路径。"
            )
    if not recommendations:
        recommendations.append("样本不足或未启用对应套件，建议保持保守默认并先扩大真实评测样本。")
    return observations, recommendations


def run_live_benchmark(
    *,
    allow_live: bool = False,
    manifest_path: str | Path | None = None,
    record_fixtures: str | Path | None = None,
) -> dict[str, Any]:
    """运行真实基准。allow_live 必须显式为 True；默认拒绝且不会访问网络。"""
    if allow_live is not True:
        raise ValueError("真实基准需要显式启用：allow_live=True（CLI: --live 或 --allow-live）")
    manifest = load_live_manifest(manifest_path)
    record_dir = Path(record_fixtures) if record_fixtures is not None else None
    if record_dir is not None and record_dir.exists() and not record_dir.is_dir():
        raise ValueError(f"--record-fixtures 必须是目录: {record_dir}")
    search_cfg = manifest["search"]
    fetch_cfg = manifest["fetch"]
    report: dict[str, Any] = {
        "benchmark": LIVE_BENCHMARK_NAME,
        "schema_version": 1,
        "smart3w_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "live",
        "offline": False,
        "network_used": bool(search_cfg["enabled"] or fetch_cfg["enabled"]),
        "allow_live": True,
        "manifest": {
            "name": manifest["name"],
            "description": manifest["description"],
            "schema_version": manifest["schema_version"],
        },
        "disclaimer": _LIVE_DISCLAIMER,
        "limitations": list(_LIMITATIONS),
        "privacy": _PRIVACY_NOTE,
        "suites_run": [
            name
            for name, cfg in (("search", search_cfg), ("fetch", fetch_cfg))
            if cfg["enabled"]
        ],
        "search": _run_live_search(search_cfg) if search_cfg["enabled"] else {"enabled": False},
        "fetch": _run_live_fetch(fetch_cfg, record_dir)
        if fetch_cfg["enabled"]
        else {"enabled": False},
    }
    observations, recommendations = _build_observations(report)
    report["observations"] = observations
    report["recommendations"] = recommendations
    return report


# ---------------------------------------------------------------------------
# Markdown 渲染
# ---------------------------------------------------------------------------


def _md_escape(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _fmt_cell(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.4f}"
    return _md_escape(value)


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(_md_escape(item) for item in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt_cell(cell) for cell in row) + " |")
    return lines


def _fmt_cost(value: Any, currency: str) -> str:
    if value is None:
        return "未知（未配置费率）"
    return f"{currency} {float(value):.6f}（估算）"


def _markdown_live_search(search: Mapping[str, Any]) -> list[str]:
    if not search.get("enabled"):
        return ["## 搜索（未启用）", ""]
    k = search.get("k")
    lines = ["## 搜索：单源与融合（真实匿名免费档）", ""]
    lines.append(
        f"- providers：{', '.join(str(item) for item in search.get('providers', []))}；"
        f"融合 providers：{', '.join(str(item) for item in search.get('fusion_providers', []))}；"
        f"融合模式：{search.get('fusion_mode')}，预算 {search.get('fusion_budget_seconds')}s，k={k}"
    )
    lines.append(
        f"- qrels：人工指定的公开官方/参考 URL 分级相关性；查询数 {len({row.get('query_id') for row in search.get('queries', [])})}。"
    )
    lines.extend(["", "### 逐模式汇总", ""])
    rows: list[list[Any]] = []
    summary = search.get("summary")
    if isinstance(summary, Mapping):
        for mode in search.get("modes", []):
            item = summary.get(mode)
            if not isinstance(item, Mapping):
                continue
            currency = str(item.get("currency") or "USD")
            rows.append(
                [
                    mode,
                    item.get("success_rate"),
                    item.get("ndcg_at_k"),
                    item.get("mrr"),
                    item.get("hit_at_k"),
                    item.get("expected_domain_hit_rate"),
                    item.get("mean_latency_ms"),
                    item.get("p95_latency_ms"),
                    item.get("estimated_api_calls"),
                    _fmt_cost(item.get("estimated_api_cost"), currency),
                    item.get("low_confidence_queries"),
                ]
            )
    lines.extend(
        _md_table(
            [
                "模式/provider",
                "成功率",
                f"nDCG@{k}",
                f"MRR@{k}",
                f"Hit@{k}",
                "期望域名命中率",
                "平均延迟 ms",
                "P95 延迟 ms",
                "估算调用次数",
                "估算直接成本",
                "低置信查询",
            ],
            rows,
        )
    )
    lines.extend(["", "### 逐查询结果", ""])
    query_rows: list[list[Any]] = []
    for row in search.get("queries", []):
        if not isinstance(row, Mapping):
            continue
        query_rows.append(
            [
                row.get("mode"),
                row.get("query_id"),
                row.get("success"),
                row.get("ndcg_at_k"),
                row.get("mrr"),
                row.get("hit_at_k"),
                row.get("latency_ms"),
                row.get("result_count"),
                row.get("error") or "",
            ]
        )
    lines.extend(
        _md_table(
            [
                "模式",
                "查询",
                "成功",
                "nDCG",
                "MRR",
                "Hit",
                "延迟 ms",
                "结果数",
                "错误摘要（脱敏）",
            ],
            query_rows,
        )
    )
    fusion_rows: list[list[Any]] = []
    for row in search.get("queries", []):
        if not isinstance(row, Mapping) or row.get("mode") != "fusion":
            continue
        info = row.get("fusion")
        if not isinstance(info, Mapping):
            info = {}
        failures = info.get("provider_failures")
        failure_text = (
            "; ".join(
                f"{item.get('provider')}: {item.get('error')}"
                for item in failures
                if isinstance(item, Mapping)
            )
            if isinstance(failures, list)
            else ""
        )
        fusion_rows.append(
            [
                row.get("query_id"),
                ", ".join(str(name) for name in info.get("providers_tried", [])),
                ", ".join(str(name) for name in info.get("providers_succeeded", [])),
                info.get("low_confidence"),
                failure_text,
            ]
        )
    if fusion_rows:
        lines.extend(["", "### 融合参与与降级证据", ""])
        lines.extend(
            _md_table(
                ["查询", "尝试来源", "成功来源", "低置信", "来源失败（脱敏）"],
                fusion_rows,
            )
        )
    lines.extend(
        [
            "",
            "注：nDCG/MRR/Hit 基于本集合人工 qrels，仅用于同一轮各模式横向比较；"
            "“低置信”按 fusion 的少成功来源/无共识判定；空结果与异常均按失败记录。",
            "",
        ]
    )
    return lines


def _markdown_live_fetch(fetch: Mapping[str, Any]) -> list[str]:
    if not fetch.get("enabled"):
        return ["## 抓取（未启用）", ""]
    lines = ["## 抓取：正文召回、结构保真与 JS 成功率", ""]
    lines.append(f"- 超时 {fetch.get('timeout_seconds')}s，重试 {fetch.get('retries')} 次。")
    thresholds = fetch.get("thresholds")
    if isinstance(thresholds, Mapping):
        lines.append(
            f"- 期望成功样本阈值：Recall≥{thresholds.get('recall')}，"
            f"Accuracy≥{thresholds.get('accuracy')}，Structure≥{thresholds.get('structure')}。"
        )
    lines.append(f"- smart 策略：{fetch.get('smart_policy')}")
    lines.extend(["", "### 全部期望成功样本：按模式", ""])
    summary = fetch.get("summary")
    summary_map = summary if isinstance(summary, Mapping) else {}
    by_mode = summary_map.get("by_mode")
    mode_rows: list[list[Any]] = []
    if isinstance(by_mode, Mapping):
        for mode in _FETCH_MODES:
            item = by_mode.get(mode)
            if not isinstance(item, Mapping):
                continue
            mode_rows.append(
                [
                    mode,
                    item.get("successes"),
                    item.get("attempted"),
                    item.get("success_rate"),
                    item.get("mean_recall"),
                    item.get("mean_accuracy"),
                    item.get("mean_structure_fidelity"),
                    item.get("mean_latency_ms"),
                    item.get("p95_latency_ms"),
                    item.get("browser_attempted"),
                    item.get("browser_failures"),
                    item.get("fallbacks"),
                ]
            )
    lines.extend(
        _md_table(
            [
                "模式",
                "成功",
                "尝试",
                "成功率",
                "平均正文 Recall",
                "平均 Accuracy",
                "平均结构保真",
                "平均延迟 ms",
                "P95 延迟 ms",
                "浏览器尝试",
                "浏览器失败",
                "回退次数",
            ],
            mode_rows,
        )
    )
    lines.extend(["", "### JS 样本：HTTP-only vs 智能渲染 vs 显式浏览器", ""])
    js_map = summary_map.get("js_by_mode")
    js_rows: list[list[Any]] = []
    if isinstance(js_map, Mapping):
        for mode in _FETCH_MODES:
            item = js_map.get(mode)
            if not isinstance(item, Mapping):
                continue
            js_rows.append(
                [
                    mode,
                    item.get("successes"),
                    item.get("attempted"),
                    item.get("success_rate"),
                    item.get("mean_recall"),
                    item.get("mean_accuracy"),
                    item.get("mean_structure_fidelity"),
                    item.get("mean_latency_ms"),
                    item.get("p95_latency_ms"),
                    item.get("browser_attempted"),
                ]
            )
    lines.extend(
        _md_table(
            [
                "模式",
                "成功",
                "尝试",
                "成功率",
                "平均正文 Recall",
                "平均 Accuracy",
                "平均结构保真",
                "平均延迟 ms",
                "P95 延迟 ms",
                "浏览器尝试",
            ],
            js_rows,
        )
    )
    lines.extend(["", "### 静态样本：按模式", ""])
    static_map = summary_map.get("static_by_mode")
    static_rows: list[list[Any]] = []
    if isinstance(static_map, Mapping):
        for mode in _FETCH_MODES:
            item = static_map.get(mode)
            if not isinstance(item, Mapping) or not item.get("attempted"):
                continue
            static_rows.append(
                [
                    mode,
                    item.get("successes"),
                    item.get("attempted"),
                    item.get("success_rate"),
                    item.get("mean_recall"),
                    item.get("mean_accuracy"),
                    item.get("mean_structure_fidelity"),
                    item.get("mean_latency_ms"),
                    item.get("p95_latency_ms"),
                ]
            )
    lines.extend(
        _md_table(
            [
                "模式",
                "成功",
                "尝试",
                "成功率",
                "平均正文 Recall",
                "平均 Accuracy",
                "平均结构保真",
                "平均延迟 ms",
                "P95 延迟 ms",
            ],
            static_rows,
        )
    )
    lines.extend(["", "### 逐样本逐模式明细", ""])
    sample_rows: list[list[Any]] = []
    for sample in fetch.get("samples", []):
        if not isinstance(sample, Mapping):
            continue
        for row in sample.get("results", []):
            if not isinstance(row, Mapping):
                continue
            reason = row.get("error") or ", ".join(
                str(item) for item in row.get("failure_reasons", [])
            )
            sample_rows.append(
                [
                    sample.get("id"),
                    sample.get("kind"),
                    row.get("mode"),
                    row.get("expect_success"),
                    row.get("success"),
                    row.get("http_status"),
                    row.get("method") or "—",
                    row.get("recall"),
                    row.get("accuracy"),
                    row.get("structure_fidelity"),
                    row.get("latency_ms"),
                    row.get("browser_attempted"),
                    row.get("fallback_used"),
                    reason,
                ]
            )
    lines.extend(
        _md_table(
            [
                "样本",
                "类型",
                "模式",
                "期望成功",
                "实际符合",
                "HTTP",
                "方法",
                "Recall",
                "Accuracy",
                "Structure",
                "延迟 ms",
                "浏览器尝试",
                "回退",
                "失败/错误摘要（脱敏）",
            ],
            sample_rows,
        )
    )
    controls = summary_map.get("failure_controls")
    if isinstance(controls, Mapping) and controls.get("attempted"):
        lines.extend(["", "### 失败控制样本（预期失败，不应产出内容）", ""])
        control_rows: list[list[Any]] = []
        for sample in fetch.get("samples", []):
            if not isinstance(sample, Mapping) or sample.get("expect_success"):
                continue
            for row in sample.get("results", []):
                if not isinstance(row, Mapping):
                    continue
                control_rows.append(
                    [
                        sample.get("id"),
                        sample.get("url"),
                        row.get("mode"),
                        row.get("success"),
                        row.get("content_recovered"),
                        row.get("http_status"),
                        row.get("latency_ms"),
                        row.get("error") or "",
                    ]
                )
        lines.extend(
            _md_table(
                [
                    "样本",
                    "公开 URL",
                    "模式",
                    "按预期判失败",
                    "误产出内容",
                    "HTTP",
                    "延迟 ms",
                    "错误摘要（脱敏）",
                ],
                control_rows,
            )
        )
    fixtures = fetch.get("fixtures_recorded")
    if isinstance(fixtures, list) and fixtures:
        lines.extend(["", "### 已录制脱敏公开 fixtures", ""])
        fixture_rows = [
            [
                item.get("sample_id"),
                item.get("mode"),
                item.get("file"),
                item.get("content_bytes"),
                item.get("excerpt_bytes"),
                item.get("content_sha256"),
            ]
            for item in fixtures
            if isinstance(item, Mapping)
        ]
        lines.extend(
            _md_table(
                ["样本", "模式", "文件", "全文 UTF-8 字节", "摘录字节", "全文 SHA256"],
                fixture_rows,
            )
        )
        lines.append("")
        lines.append("> fixture 只含公开页面脱敏截断摘录；不保存完整正文、Cookie、请求头或凭据。")
    lines.append("")
    return lines


def _markdown_live_costs(report: Mapping[str, Any]) -> list[str]:
    search = report.get("search")
    if not isinstance(search, Mapping) or not search.get("enabled"):
        return []
    pricing = search.get("pricing")
    pricing_map = pricing if isinstance(pricing, Mapping) else {}
    currency = str(pricing_map.get("currency") or "USD")
    lines = ["## 第三方 API 成本估算（非账单）", ""]
    lines.append(f"- 计费档位标签：{pricing_map.get('tier')}；币种：{currency}。")
    per_call = pricing_map.get("per_call")
    rate_rows: list[list[Any]] = []
    if isinstance(per_call, Mapping):
        for provider in search.get("providers", []):
            rate = per_call.get(provider)
            rate_rows.append(
                [provider, "未知（null）" if rate is None else f"{currency} {float(rate):.6f} / 次"]
            )
    lines.extend(_md_table(["provider", "manifest 显式配置的单次费率"], rate_rows))
    lines.append("")
    summary = search.get("summary")
    mode_rows: list[list[Any]] = []
    if isinstance(summary, Mapping):
        for mode in search.get("modes", []):
            item = summary.get(mode)
            if not isinstance(item, Mapping):
                continue
            mode_rows.append(
                [
                    mode,
                    item.get("estimated_api_calls"),
                    _fmt_cost(item.get("estimated_api_cost"), currency),
                    ", ".join(
                        f"{name}: {count}"
                        for name, count in (item.get("calls_by_provider") or {}).items()
                    ),
                ]
            )
    lines.extend(
        _md_table(["模式", "估算调用次数", "估算直接成本", "逐 provider 调用次数"], mode_rows)
    )
    lines.append("")
    lines.append(
        "> 以上为按 manifest 显式费率与实际尝试调用次数估算，不是供应商账单，也不代表账户余额或剩余免费额度。"
        "匿名免费档的 0 仅指直接价格；失败/限流/超时的调用仍可能消耗免费额度或触发冷却。"
    )
    note = pricing_map.get("note")
    if note:
        lines.append(f"> manifest 费率说明：{note}")
    lines.append("")
    return lines


def render_live_markdown(report: Mapping[str, Any]) -> str:
    """把真实基准 JSON 报告渲染为脱敏中文 Markdown。"""
    if not isinstance(report, Mapping):
        raise ValueError("report 必须是对象")
    lines = ["# Smart3W 真实公网基准报告（脱敏）", ""]
    lines.append(f"> {report.get('disclaimer', _LIVE_DISCLAIMER)}")
    lines.append("")
    lines.append(f"- Smart3W 版本：{report.get('smart3w_version', '')}")
    lines.append(f"- 生成时间（UTC）：{report.get('generated_at', '')}")
    manifest = report.get("manifest")
    if isinstance(manifest, Mapping):
        lines.append(f"- manifest：{manifest.get('name', '')}")
    lines.append(
        f"- 运行模式：live（offline={bool(report.get('offline', False))}, "
        f"network_used={bool(report.get('network_used', False))}, allow_live={bool(report.get('allow_live', False))}）"
    )
    lines.append(f"- {report.get('privacy', _PRIVACY_NOTE)}")
    lines.append("")
    search = report.get("search")
    if isinstance(search, Mapping):
        lines.extend(_markdown_live_search(search))
    fetch = report.get("fetch")
    if isinstance(fetch, Mapping):
        lines.extend(_markdown_live_fetch(fetch))
    lines.extend(_markdown_live_costs(report))
    observations = report.get("observations")
    recommendations = report.get("recommendations")
    if isinstance(observations, list) and observations:
        lines.extend(["## 观察", ""])
        lines.extend(f"- {item}" for item in observations)
        lines.append("")
    if isinstance(recommendations, list) and recommendations:
        lines.extend(["## 建议", ""])
        lines.extend(f"- {item}" for item in recommendations)
        lines.append("")
    limitations = report.get("limitations")
    if isinstance(limitations, list) and limitations:
        lines.extend(["## 局限", ""])
        lines.extend(f"- {item}" for item in limitations)
        lines.append("")
    lines.extend(
        [
            "---",
            "> 说明：本报告为显式启用 live 模式后对公开样本的单轮实测，非离线夹具、非供应商账单；"
            "不同时间、网络与匿名额度下结果可能变化。报告不含页面完整正文、Cookie、请求头或凭据。",
            "",
        ]
    )
    return "\n".join(lines)
