# 由 mcp_server.py 拆分出的 MCP 工具实现；通过 srv 动态访问 mcp_server 的全局对象，保持可测性。
from __future__ import annotations

import time

from smart3w_auth import OWNER_LOCAL, current_owner
from smart3w_fulltext import (
    DEFAULT_SNIPPET_CHARS,
    ENGINE,
    MAX_QUERY_CHARS,
    MAX_RESULTS,
    MAX_SNIPPET_CHARS,
    MIN_SNIPPET_CHARS,
    has_searchable_tokens,
    search_entries,
)
from smart3w_mcp_tools._server import srv


def smart3w_cache_search(
    query: str,
    limit: int = 5,
    max_snippet_chars: int = DEFAULT_SNIPPET_CHARS,
) -> dict[str, object]:
    """Search already-fetched page text in the persistent fetch cache (read-only BM25).

    Searches only successful cached entries whose content is non-empty text/Markdown or
    parsed document text; raw HTML responses (compress=False) are skipped. Returns ranked
    hits with bounded snippets (never full page content). Does not modify cache entries or
    metrics, and never reads files other than the configured cache file.

    Args:
        query: 查询词；按空白拆分为多个关键词（英文/Unicode 单词与中文均可），AND 优先、部分匹配回退
        limit: 返回结果数（1-20，默认 5）
        max_snippet_chars: 每个片段最大字符数（80-2000，默认 300）

    Returns:
        dict: 成功 {success: True, results: [{url, title?, snippet, score, matched_terms,
        age_seconds, content_length, format?, stored_at}], result_count, cache_entries,
        searched_entries, engine: "cache-bm25", cached_only: True}；
        参数错误 {success: False, error, error_code: "INVALID_ARGUMENT"}；
        未配置/不可用 {success: False, error, error_code: "CACHE_UNAVAILABLE"}；
        缓存锁忙 {success: False, error, error_code: "CACHE_BUSY"}。
    """
    if not isinstance(query, str):
        return {"success": False, "error": "query 必须是字符串", "error_code": "INVALID_ARGUMENT"}
    query = query.strip()
    if not query:
        return {"success": False, "error": "query 不能为空", "error_code": "INVALID_ARGUMENT"}
    if len(query) > MAX_QUERY_CHARS:
        return {
            "success": False,
            "error": f"query 长度不能超过 {MAX_QUERY_CHARS} 字符",
            "error_code": "INVALID_ARGUMENT",
        }
    if not has_searchable_tokens(query):
        return {"success": False, "error": "query 不包含可检索的单词或中文", "error_code": "INVALID_ARGUMENT"}
    if not srv._is_int(limit) or limit < 1 or limit > MAX_RESULTS:
        return {"success": False, "error": f"limit 必须是 1-{MAX_RESULTS} 的整数", "error_code": "INVALID_ARGUMENT"}
    if (
        not srv._is_int(max_snippet_chars)
        or max_snippet_chars < MIN_SNIPPET_CHARS
        or max_snippet_chars > MAX_SNIPPET_CHARS
    ):
        return {
            "success": False,
            "error": f"max_snippet_chars 必须是 {MIN_SNIPPET_CHARS}-{MAX_SNIPPET_CHARS} 的整数",
            "error_code": "INVALID_ARGUMENT",
        }
    try:
        store = srv.PersistentFetchCache.from_env()
    except Exception as exc:
        return {
            "success": False,
            "error": f"持久抓取缓存初始化失败: {type(exc).__name__}",
            "error_code": "CACHE_UNAVAILABLE",
        }
    if store is None:
        return {
            "success": False,
            "error": "未启用持久抓取缓存（请设置 SMART3W_FETCH_CACHE_FILE）",
            "error_code": "CACHE_UNAVAILABLE",
        }
    try:
        snapshot = store.snapshot()
    except Exception as exc:
        return {
            "success": False,
            "error": f"读取持久抓取缓存失败: {type(exc).__name__}",
            "error_code": "CACHE_UNAVAILABLE",
        }
    if not snapshot.get("ok"):
        return {
            "success": False,
            "error": str(snapshot.get("error") or "持久抓取缓存不可用"),
            "error_code": str(snapshot.get("error_code") or "CACHE_UNAVAILABLE"),
        }
    entries = snapshot.get("entries")
    if not isinstance(entries, dict):
        entries = {}
    # 全文检索只遍历当前租户的条目：缓存键与条目 owner 双保险，计数也不暴露其他租户。
    # 旧版本条目没有 owner 字段，仅归本地（stdio/单机）命名空间；HTTP token owner 不可见。
    owner = current_owner()
    entries = {
        key: entry
        for key, entry in entries.items()
        if isinstance(entry, dict)
        and (entry.get("owner") if entry.get("owner") is not None else OWNER_LOCAL) == owner
    }
    try:
        outcome = search_entries(
            entries,
            query,
            limit=limit,
            max_snippet_chars=max_snippet_chars,
            now=time.time(),
        )
    except Exception as exc:
        return {
            "success": False,
            "error": f"全文检索失败: {type(exc).__name__}",
            "error_code": "CACHE_UNAVAILABLE",
        }
    results = outcome.get("results") or []
    return {
        "success": True,
        "results": results,
        "result_count": len(results),
        "cache_entries": outcome.get("cache_entries", len(entries)),
        "searched_entries": outcome.get("searched_entries", 0),
        "engine": ENGINE,
        "cached_only": True,
    }
