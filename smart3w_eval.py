"""搜索质量评估集加载、命中评分、分级排序指标与汇总。

- 实时评估集（eval/search_queries.json）描述"应该命中哪些域名/术语"，不绑定
  具体 URL，避免排名变化导致数据集频繁失效；脚本 scripts/search_eval.py 负责
  真实网络运行。该部分保持原有的 hit@k / MRR 口径不变。
- 离线基准（eval/benchmark_search.json）使用分级相关性 qrels（URL -> 0-3）
  计算 nDCG@k、MRR、Hit@k，并支持输入一个或多个运行结果（run）做同查询
  逐来源/provider 与总体对比。评估本身不访问网络、不调用 provider 模块；
  离线夹具结果不代表实时公网检索质量。
"""

from __future__ import annotations

import json
import math
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

DEFAULT_DATASET = Path(__file__).resolve().with_name("eval") / "search_queries.json"
MAX_RESULTS_FOR_SCORE = 100
MAX_RELEVANCE_GRADE = 3
DEFAULT_RANKING_K = 10
_URL_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref"})


def load_queries(path: str | Path | None = None) -> list[dict[str, Any]]:
    """读取并校验评估集；返回规范化后的 query 列表。"""
    dataset_path = Path(path) if path else DEFAULT_DATASET
    try:
        payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取评估集 {dataset_path}: {exc}") from exc
    queries = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(queries, list) or not queries:
        raise ValueError("评估集缺少非空 queries 数组")

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in queries:
        if not isinstance(item, dict):
            raise ValueError("评估集每项必须是对象")
        query_id = item.get("id")
        query = item.get("query")
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("评估集每项需要非空 id")
        if query_id in seen:
            raise ValueError(f"评估集 id 重复: {query_id}")
        seen.add(query_id)
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"评估集 {query_id} 缺少 query")
        count = item.get("count", 10)
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_RESULTS_FOR_SCORE:
            raise ValueError(f"评估集 {query_id} 的 count 必须是 1-{MAX_RESULTS_FOR_SCORE}")
        expect_domains = item.get("expect_domains", [])
        expect_terms = item.get("expect_terms", [])
        if not isinstance(expect_domains, list) or not all(
            isinstance(value, str) and value.strip() for value in expect_domains
        ):
            raise ValueError(f"评估集 {query_id} 的 expect_domains 必须是字符串数组")
        if not isinstance(expect_terms, list) or not all(
            isinstance(value, str) and value.strip() for value in expect_terms
        ):
            raise ValueError(f"评估集 {query_id} 的 expect_terms 必须是字符串数组")
        raw_qrels = item.get("qrels")
        qrels = normalize_qrels(raw_qrels) if raw_qrels is not None else {}
        if not expect_domains and not expect_terms and not any(grade > 0 for grade in qrels.values()):
            raise ValueError(f"评估集 {query_id} 至少需要一个 expect_domains、expect_terms 或正相关 qrels")
        normalized.append(
            {
                "id": query_id.strip(),
                "query": query.strip(),
                "note": str(item.get("note") or "").strip(),
                "expect_domains": [value.strip().lower() for value in expect_domains],
                "expect_terms": [value.strip().casefold() for value in expect_terms],
                "count": count,
                "qrels": qrels,
            }
        )
    return normalized


def _host(url: str) -> str:
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _domain_matches(url: str, expected: str) -> bool:
    host = _host(url)
    return bool(host) and (host == expected or host.endswith("." + expected))


def _haystack(result: dict[str, Any]) -> str:
    return " ".join(str(result.get(key) or "") for key in ("title", "snippet", "summary", "content")).casefold()


def score_results(
    results: list[dict[str, Any]],
    spec: dict[str, Any],
    k: int = 10,
) -> dict[str, Any]:
    """计算 hit@k、MRR、域名/术语命中率与可用正文比例。"""
    top = [item for item in results if isinstance(item, dict)][:k]
    domains = spec.get("expect_domains") or []
    terms = spec.get("expect_terms") or []

    domain_rank = 0
    term_rank = 0
    for index, item in enumerate(top, start=1):
        url = item.get("url")
        if not domain_rank and isinstance(url, str) and any(_domain_matches(url, d) for d in domains):
            domain_rank = index
        text = _haystack(item)
        if not term_rank and any(term in text for term in terms):
            term_rank = index

    ranks = [rank for rank in (domain_rank, term_rank) if rank]
    first_rank = min(ranks) if ranks else 0
    return {
        "result_count": len(top),
        "hit_at_k": bool(ranks),
        "first_hit_rank": first_rank,
        "mrr": round(1.0 / first_rank, 4) if first_rank else 0.0,
        "domain_hit_at_k": bool(domain_rank),
        "domain_rank": domain_rank,
        "term_hit_at_k": bool(term_rank),
        "term_rank": term_rank,
        "published_count": sum(1 for item in top if item.get("published_at")),
        "content_count": sum(
            1
            for item in top
            if isinstance(item.get("summary") or item.get("content"), str)
            and (item.get("summary") or item.get("content"))
        ),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐 query 评分汇总成可比较的指标。"""
    total = len(rows)
    if not total:
        return {
            "queries": 0,
            "hit_rate": 0.0,
            "mrr": 0.0,
            "domain_hit_rate": 0.0,
            "term_hit_rate": 0.0,
            "avg_result_count": 0.0,
            "published_rate": 0.0,
            "content_rate": 0.0,
            "success_rate": 0.0,
        }
    count = sum(int(row.get("result_count") or 0) for row in rows)
    return {
        "queries": total,
        "hit_rate": round(sum(1 for row in rows if row.get("hit_at_k")) / total, 4),
        "mrr": round(sum(float(row.get("mrr") or 0.0) for row in rows) / total, 4),
        "domain_hit_rate": round(sum(1 for row in rows if row.get("domain_hit_at_k")) / total, 4),
        "term_hit_rate": round(sum(1 for row in rows if row.get("term_hit_at_k")) / total, 4),
        "avg_result_count": round(count / total, 2),
        "published_rate": round(sum(int(row.get("published_count") or 0) for row in rows) / max(1, count), 4),
        "content_rate": round(sum(int(row.get("content_count") or 0) for row in rows) / max(1, count), 4),
        "success_rate": round(sum(1 for row in rows if row.get("success")) / total, 4),
    }


def run_evaluation(
    queries: list[dict[str, Any]],
    search_func: Callable[[dict[str, Any]], dict[str, Any]],
    k: int = 10,
    progress: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """对每个 query 调用 search_func，返回 {summary, queries}。"""
    rows: list[dict[str, Any]] = []
    for spec in queries:
        try:
            output = search_func(spec)
        except Exception as exc:  # 单个 query 失败不应中断整轮评估
            output = {"success": False, "results": [], "error": str(exc)}
        if not isinstance(output, dict):
            output = {"success": False, "results": [], "error": "搜索返回非对象"}
        row = {
            "id": spec["id"],
            "query": spec["query"],
            "success": bool(output.get("success")),
            "provider": output.get("provider") or output.get("engine") or "",
            "fallback_used": bool(output.get("fallback_used")),
            "error": output.get("error") or "",
        }
        row.update(score_results(output.get("results") or [], spec, k))
        rows.append(row)
        if progress is not None:
            progress(spec, row)
    return {"summary": summarize(rows), "queries": rows}


# ---------------------------------------------------------------------------
# Agent 搜索固定回归用例（压电风扇）
# ---------------------------------------------------------------------------

def _result_texts(payload: Mapping[str, Any]) -> list[str]:
    rows = payload.get('results') if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        return []
    return [' '.join(str(row.get(k) or '') for k in ('title', 'snippet')).casefold() for row in rows if isinstance(row, Mapping)]


def evaluate_compact_output(compact: Mapping[str, Any], full: Mapping[str, Any], case: Mapping[str, Any]) -> dict[str, Any]:
    """同一次搜索的 compact/full 投影必须同 URL、同顺序，且 compact 在字符预算内。"""
    compact_value = compact.get('results')
    full_value = full.get('results')
    compact_rows: list[Any] = compact_value if isinstance(compact_value, list) else []
    full_rows: list[Any] = full_value if isinstance(full_value, list) else []
    compact_urls = [row.get('url') for row in compact_rows if isinstance(row, Mapping)]
    full_urls = [row.get('url') for row in full_rows if isinstance(row, Mapping)]
    chars = len(json.dumps(compact, ensure_ascii=False, separators=(',', ':')))
    minimum = int(case.get('min_results', 10))
    threshold = int(case.get('compact_max_chars', 12000))
    checks = {
        'compact_success': bool(compact.get('success')) and bool(full.get('success')),
        'compact_within_budget': chars <= threshold,
        'compact_result_count_matches': len(compact_rows) == len(full_rows) and len(compact_rows) >= minimum,
        'compact_same_urls_in_order': compact_urls == full_urls and len(compact_urls) >= minimum,
        'compact_no_content_without_read_top': all(not row.get('content') for row in compact_rows if isinstance(row, Mapping)),
    }
    return {'passed': all(checks.values()), 'compact_chars': chars, 'threshold': threshold, 'result_count': len(compact_rows), 'checks': checks}


def evaluate_event_folding(payload: Mapping[str, Any], case: Mapping[str, Any]) -> dict[str, Any]:
    """同一融资事件保留一条，duplicates 准确报告折叠数；其他事件/厂商不受影响。"""
    event = case.get('same_event') or {}
    terms = [str(term).casefold() for term in event.get('title_must_include', [])]
    raw_rows = payload.get('results')
    rows: list[Any] = raw_rows if isinstance(raw_rows, list) else []
    matched = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        title = str(row.get('title') or '').casefold()
        if all(term in title for term in terms):
            matched.append(row)
    folded = sum(int(row.get('duplicates') or 0) for row in matched)
    checks = {
        'event_present': bool(matched),
        'event_kept_once': len(matched) == 1,
        'folded_count_matches': len(matched) == 1 and folded == int(event.get('folded_count', 2)),
    }
    return {'passed': all(checks.values()), 'kept': len(matched), 'folded': folded, 'checks': checks}


def evaluate_provider_coverage(payload: Mapping[str, Any], expected: Mapping[str, Any], *, provider: str) -> dict[str, Any]:
    """强制单源命中指定厂商；默认多源须实际多源成功且带来单源没有的国内厂商。"""
    texts = _result_texts(payload)
    haystack = '\n'.join(texts)
    groups = []
    for aliases in expected.get('title_any', []):
        groups.append(any(str(alias).casefold() in haystack for alias in aliases))
    checks: dict[str, bool] = {
        'success': bool(payload.get('success')),
        'provider_requested_matches': str(payload.get('provider_requested') or '').casefold() == provider,
        'required_companies_present': bool(groups) and all(groups),
    }
    if provider == 'deepseek':
        checks['single_provider_used'] = payload.get('provider') == 'deepseek' and list(payload.get('providers_succeeded') or []) == ['deepseek']
    return {'passed': all(checks.values()), 'checks': checks, 'company_groups_found': sum(groups), 'company_groups_total': len(groups)}


def evaluate_multi_gain(multi: Mapping[str, Any], single: Mapping[str, Any], case: Mapping[str, Any]) -> dict[str, Any]:
    """多源结果需至少新增一个单源未出现的国内厂商，且不能只是回显请求标签。"""
    multi_text = '\n'.join(_result_texts(multi))
    single_text = '\n'.join(_result_texts(single))
    terms = [str(term) for term in case.get('multi_extra_domestic_terms', [])]
    extras = [term for term in terms if term.casefold() in multi_text and term.casefold() not in single_text]
    succeeded = list(multi.get('providers_succeeded') or [])
    checks = {
        'multi_success': bool(multi.get('success')) and bool(single.get('success')),
        'multi_requested': multi.get('provider_requested') == 'multi',
        'multi_actually_fused': multi.get('provider') in ('fusion', 'multi') and len([p for p in succeeded if p]) >= 2,
        'extra_domestic_coverage': len(extras) >= int(case.get('multi_min_extra_domestic', 1)),
    }
    return {'passed': all(checks.values()), 'extras': extras, 'providers_succeeded': succeeded, 'checks': checks}


def evaluate_agent_outputs(outputs: Mapping[str, Mapping[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总一次真实运行的输出；缺请求、上游失败或任一验收点未满足都判失败。"""
    results: list[dict[str, Any]] = []
    for case in cases:
        provider = str(case.get('provider', 'deepseek'))
        single = outputs.get('deepseek_compact') or {}
        single_full = outputs.get('deepseek_full') or {}
        default = outputs.get('default_compact') or {}
        default_full = outputs.get('default_full') or {}
        cli_single = evaluate_compact_output(single, single_full, case)
        cli_default = evaluate_compact_output(default, default_full, case)
        coverage_single = evaluate_provider_coverage(single, case.get('single_provider_expect') or {}, provider=provider)
        coverage_multi = evaluate_provider_coverage(default, case.get('multi_provider_expect') or {}, provider='multi')
        gain = evaluate_multi_gain(default, single, case)
        folding = evaluate_event_folding(single, case)
        folding_default = evaluate_event_folding(default, case)
        checks = {
            'compact_deepseek': cli_single['passed'],
            'compact_default_multi': cli_default['passed'],
            'deepseek_coverage': coverage_single['passed'],
            'default_multi_coverage': coverage_multi['passed'],
            'multi_extra_domestic': gain['passed'],
            'deepseek_event_folding': folding['passed'],
            'default_multi_event_folding': folding_default['passed'],
        }
        results.append({
            'id': case['id'], 'query': case['query'], 'passed': all(checks.values()), 'checks': checks,
            'compact_deepseek': cli_single, 'compact_default_multi': cli_default,
            'deepseek_coverage': coverage_single, 'default_multi_coverage': coverage_multi,
            'multi_extra_domestic': gain,
            'deepseek_event_folding': folding, 'default_multi_event_folding': folding_default,
        })
    return {'passed': bool(results) and all(item['passed'] for item in results), 'cases': results}


def load_agent_cases(path: str | Path | None = None) -> list[dict[str, Any]]:
    dataset_path = Path(path) if path else Path(__file__).resolve().with_name('eval') / 'agent_search_cases.json'
    try:
        payload = json.loads(dataset_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'无法读取智能体搜索用例 {dataset_path}: {exc}') from exc
    cases = payload.get('cases') if isinstance(payload, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError('智能体搜索用例缺少非空 cases 数组')
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get('id'), str) or not case['id'].strip():
            raise ValueError('每个智能体搜索用例必须有 id')
        if not isinstance(case.get('query'), str) or not case['query'].strip():
            raise ValueError(f"用例 {case['id']} 缺少 query")
        if not isinstance(case.get('same_event'), dict) or not case['same_event'].get('title_must_include'):
            raise ValueError(f"用例 {case['id']} 缺少 same_event 规则")
    return cases

# ---------------------------------------------------------------------------
# 分级相关性排序评估（nDCG@k / MRR / Hit@k）与多 run 对比
# ---------------------------------------------------------------------------


def normalize_result_url(url: object) -> str:
    """规范化用于 qrels 匹配的 URL；非 http(s) 或非法 URL 返回空字符串。

    规则与 smart3w_fusion.canonicalize_url 对齐：scheme/host 小写、去 www、
    默认端口、fragment、末尾斜杠与 utm_*/跟踪参数；其余 query 参数排序后保留。
    """
    if not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            return ""
        host = (parts.hostname or "").lower().strip(".")
        port = parts.port
    except ValueError:
        return ""
    if not host or any(ch.isspace() for ch in host):
        return ""
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    pairs: list[tuple[str, str]] = []
    try:
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return ""
    for key, value in query_pairs:
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in _URL_TRACKING_PARAMS:
            continue
        pairs.append((key, value))
    pairs.sort()
    query = urllib.parse.urlencode(pairs, doseq=False)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def normalize_qrels(qrels: object) -> dict[str, int]:
    """校验并规范化分级 qrels（{URL: 0-3 整数}）；None 返回 {}，非法输入抛 ValueError。"""
    if qrels is None:
        return {}
    if not isinstance(qrels, Mapping) or not qrels:
        raise ValueError("qrels 必须是非空对象（URL -> 0-3 整数）")
    normalized: dict[str, int] = {}
    for url, grade in qrels.items():
        if not isinstance(url, str):
            raise ValueError("qrels 的 URL 键必须是字符串")
        key = normalize_result_url(url)
        if not key:
            raise ValueError(f"qrels URL 非法: {url!r}")
        if isinstance(grade, bool) or not isinstance(grade, int) or not 0 <= grade <= MAX_RELEVANCE_GRADE:
            raise ValueError(f"qrels[{url!r}] 必须是 0-{MAX_RELEVANCE_GRADE} 的整数")
        if key in normalized:
            raise ValueError(f"qrels URL 规范化后重复: {url!r}")
        normalized[key] = grade
    return normalized


def score_ranking(
    results: list[dict[str, Any]],
    qrels: Mapping[str, int] | None,
    k: int = DEFAULT_RANKING_K,
) -> dict[str, Any]:
    """按分级 qrels 计算 nDCG@k、MRR@k、Hit@k。

    - results 为按名次排列的结果；非对象条目忽略，缺少/非法 URL 或重复的规范化
      URL 仍占据名次但 gain 记 0（同一 URL 重复出现不重复计分）。
    - qrels 为 {URL: 0-3 整数}；没有 qrels 或没有正相关等级时 has_qrels=False，
      指标全为 0，不计入汇总均值。
    - 空结果、top-k 内没有正相关条目（IDCG 为 0）时除零安全返回 0.0。
    - gain = 2^rel - 1，discount = log2(rank + 1)，IDCG 按正相关等级降序取前 k。
    """
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_RESULTS_FOR_SCORE:
        raise ValueError(f"k 必须是 1-{MAX_RESULTS_FOR_SCORE} 的整数")
    if not isinstance(results, list):
        raise TypeError("results 必须是结果列表")
    normalized = normalize_qrels(qrels) if qrels else {}
    positive_grades = sorted((grade for grade in normalized.values() if grade > 0), reverse=True)
    top = [item for item in results if isinstance(item, dict)][:k]
    has_qrels = bool(positive_grades)
    dcg = 0.0
    idcg = 0.0
    first_rank = 0
    seen: set[str] = set()
    if has_qrels:
        for index in range(min(k, len(positive_grades))):
            idcg += ((2 ** positive_grades[index]) - 1) / math.log2(index + 2)
        for rank, item in enumerate(top, start=1):
            key = normalize_result_url(item.get("url"))
            grade = 0
            if key and key not in seen:
                seen.add(key)
                grade = int(normalized.get(key, 0))
            if grade > 0:
                if not first_rank:
                    first_rank = rank
                dcg += ((2**grade) - 1) / math.log2(rank + 1)
    return {
        "k": k,
        "has_qrels": has_qrels,
        "result_count": len(top),
        "ndcg_at_k": round(dcg / idcg, 4) if (has_qrels and idcg > 0) else 0.0,
        "mrr": round(1.0 / first_rank, 4) if first_rank else 0.0,
        "hit_at_k": bool(first_rank),
        "first_relevant_rank": first_rank,
    }


def summarize_ranking(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总逐 query 排序指标；无 qrels 的 query 不计入均值但计入覆盖统计。"""
    total = len(rows)
    judged = [row for row in rows if row.get("has_qrels")]
    summary: dict[str, Any] = {
        "queries": total,
        "qrels_queries": len(judged),
        "qrels_coverage": round(len(judged) / total, 4) if total else 0.0,
        "ndcg_at_k": 0.0,
        "mrr": 0.0,
        "hit_at_k": 0.0,
        "empty_result_queries": sum(1 for row in rows if not row.get("result_count")),
    }
    if judged:
        count = len(judged)
        summary["ndcg_at_k"] = round(sum(float(row.get("ndcg_at_k") or 0.0) for row in judged) / count, 4)
        summary["mrr"] = round(sum(float(row.get("mrr") or 0.0) for row in judged) / count, 4)
        summary["hit_at_k"] = round(sum(1 for row in judged if row.get("hit_at_k")) / count, 4)
    return summary


def _coerce_query_results(raw: object, *, context: str) -> list[dict[str, Any]]:
    """把单个 query 的运行结果规范为 dict 列表；接受结果列表或 {"results": [...]}。"""
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        if "results" in raw:
            return _coerce_query_results(raw["results"], context=context)
        raise ValueError(f"{context}: 结果必须是列表或含 results 的对象")
    if not isinstance(raw, list):
        raise ValueError(f"{context}: 结果必须是列表")
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _coerce_run_results(payload: object, *, context: str) -> dict[str, list[dict[str, Any]]]:
    """把单个 run 规范为 {query_id: [result, ...]}。"""
    if payload is None:
        return {}
    if isinstance(payload, Mapping):
        if "results" in payload and (
            "name" in payload or set(payload.keys()) <= {"name", "provider", "results", "note", "k"}
        ):
            return _coerce_run_results(payload["results"], context=context)
        mapping: dict[str, list[dict[str, Any]]] = {}
        for query_id, raw in payload.items():
            if not isinstance(query_id, str) or not query_id.strip():
                raise ValueError(f"{context}: query id 必须是非空字符串")
            key = query_id.strip()
            if key in mapping:
                raise ValueError(f"{context}: query id 重复: {key}")
            mapping[key] = _coerce_query_results(raw, context=f"{context}[{key}]")
        return mapping
    if isinstance(payload, list):
        mapping = {}
        for index, entry in enumerate(payload):
            if not isinstance(entry, Mapping):
                raise ValueError(f"{context}[{index}]: 每项必须是对象")
            query_id = entry.get("id", entry.get("query_id"))
            if not isinstance(query_id, str) or not query_id.strip():
                raise ValueError(f"{context}[{index}]: 缺少 query id")
            key = query_id.strip()
            if key in mapping:
                raise ValueError(f"{context}: query id 重复: {key}")
            mapping[key] = _coerce_query_results(entry.get("results", []), context=f"{context}[{key}]")
        return mapping
    raise ValueError(f"{context}: 必须是 query_id -> 结果列表的映射或带 id/results 的列表")


def evaluate_runs(
    queries: list[dict[str, Any]],
    runs: Mapping[str, object],
    k: int = DEFAULT_RANKING_K,
) -> dict[str, Any]:
    """对一组命名运行结果按同一查询集/qrels 计算排序指标与逐来源对比。

    - queries：包含唯一 id 与可选 qrels 的查询规格；无 qrels 的查询不计入均值，
      但保留在逐查询行中并标记 has_qrels=False。
    - runs：{run_name: {query_id: [results]}}；也接受 [{"id", "results"}] 形状或
      带 name/results 包装的单个 run。缺失的 query 按空结果计 0 分并计入
      missing_queries；run 中不属于查询集的 query id 记入 unknown_query_ids。
    逐来源/provider 对比可通过把各来源结果作为独立命名 run 传入实现。
    """
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_RESULTS_FOR_SCORE:
        raise ValueError(f"k 必须是 1-{MAX_RESULTS_FOR_SCORE} 的整数")
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries 必须是非空列表")
    if not isinstance(runs, Mapping) or not runs:
        raise ValueError("runs 必须是 run 名称到结果映射的非空对象")

    specs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, spec in enumerate(queries):
        if not isinstance(spec, Mapping):
            raise ValueError(f"queries[{index}] 必须是对象")
        query_id = spec.get("id")
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError(f"queries[{index}] 缺少非空 id")
        key = query_id.strip()
        if key in seen_ids:
            raise ValueError(f"查询 id 重复: {key}")
        seen_ids.add(key)
        raw_qrels = spec.get("qrels")
        qrels = normalize_qrels(raw_qrels) if raw_qrels else {}
        specs.append(
            {
                "id": key,
                "query": str(spec.get("query") or ""),
                "qrels": qrels,
            }
        )
    qrels_queries = sum(1 for spec in specs if any(grade > 0 for grade in spec["qrels"].values()))

    report_runs: dict[str, Any] = {}
    for raw_name, payload in runs.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("run 名称必须是非空字符串")
        name = raw_name.strip()
        if name in report_runs:
            raise ValueError(f"run 名称重复: {name}")
        mapping = _coerce_run_results(payload, context=f"run[{name}]")
        rows: list[dict[str, Any]] = []
        missing = 0
        for spec in specs:
            present = spec["id"] in mapping
            if not present:
                missing += 1
            results = mapping.get(spec["id"], [])
            rows.append(
                {
                    "id": spec["id"],
                    "query": spec["query"],
                    "present": present,
                    **score_ranking(results, spec["qrels"], k),
                }
            )
        overall = summarize_ranking(rows)
        overall["missing_queries"] = missing
        overall["unknown_query_ids"] = sorted(set(mapping) - seen_ids)
        report_runs[name] = {
            "overall": overall,
            "queries": rows,
        }

    return {
        "k": k,
        "queries": [spec["id"] for spec in specs],
        "qrels_queries": qrels_queries,
        "runs": report_runs,
    }


def load_runs_file(path: str | Path) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """读取外部运行结果 JSON，返回 {run_name: {query_id: [result, ...]}}。

    支持以下形状：
    1. {"runs": [{"name": "baseline", "results": {...}}, ...]}
    2. {"runs": {"baseline": {...}, "optimized": {...}}}
    3. {"name": "baseline", "results": {"q1": [...]}}（name 省略时用文件名）
    4. {"q1": [...], "q2": [...]} 或 [{"id": "q1", "results": [...]}]（默认文件名）

    其中 results 可为 query_id -> 结果列表的映射，或 [{"id"/"query_id", "results"}]
    列表；单个 query 的结果也可写成 {"results": [...]}。非法输入抛 ValueError。
    """
    run_path = Path(path)
    try:
        payload = json.loads(run_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取运行结果 {run_path}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ValueError(f"运行结果 {run_path} 顶层必须是对象")
    stem = run_path.stem
    runs: dict[str, dict[str, list[dict[str, Any]]]] = {}
    if "runs" in payload:
        raw_runs = payload["runs"]
        if isinstance(raw_runs, list):
            for index, entry in enumerate(raw_runs):
                if not isinstance(entry, Mapping):
                    raise ValueError(f"{run_path}: runs[{index}] 必须是对象")
                raw_name = entry.get("name")
                name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else f"{stem}-run-{index + 1}"
                if name in runs:
                    raise ValueError(f"{run_path}: run 名称重复: {name}")
                if "results" not in entry:
                    raise ValueError(f"{run_path}: runs[{index}] 缺少 results")
                runs[name] = _coerce_run_results(entry["results"], context=f"{run_path}:{name}")
        elif isinstance(raw_runs, Mapping):
            for raw_name, entry in raw_runs.items():
                if not isinstance(raw_name, str) or not raw_name.strip():
                    raise ValueError(f"{run_path}: run 名称必须是非空字符串")
                name = raw_name.strip()
                if name in runs:
                    raise ValueError(f"{run_path}: run 名称重复: {name}")
                runs[name] = _coerce_run_results(entry, context=f"{run_path}:{name}")
        else:
            raise ValueError(f"{run_path}: runs 必须是对象或数组")
    elif "results" in payload:
        raw_name = payload.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else stem
        runs[name] = _coerce_run_results(payload["results"], context=f"{run_path}:{name}")
    else:
        runs[stem] = _coerce_run_results(payload, context=f"{run_path}:{stem}")
    if not runs:
        raise ValueError(f"{run_path}: 没有可评估的 run")
    return runs
