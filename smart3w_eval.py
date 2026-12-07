"""搜索质量评估集加载、命中评分与汇总。

评估集只描述"应该命中哪些域名/术语"，不绑定具体 URL，避免排名变化导致
数据集频繁失效。脚本 scripts/search_eval.py 负责真实网络运行。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

DEFAULT_DATASET = Path(__file__).resolve().with_name("eval") / "search_queries.json"
MAX_RESULTS_FOR_SCORE = 100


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
        if not expect_domains and not expect_terms:
            raise ValueError(f"评估集 {query_id} 至少需要一个 expect_domains 或 expect_terms")
        normalized.append(
            {
                "id": query_id.strip(),
                "query": query.strip(),
                "note": str(item.get("note") or "").strip(),
                "expect_domains": [value.strip().lower() for value in expect_domains],
                "expect_terms": [value.strip().casefold() for value in expect_terms],
                "count": count,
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
    return " ".join(
        str(result.get(key) or "") for key in ("title", "snippet", "summary", "content")
    ).casefold()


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
            1 for item in top if isinstance(item.get("summary") or item.get("content"), str)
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
