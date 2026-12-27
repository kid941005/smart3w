"""已抓取正文的只读 BM25 全文检索（纯标准库）。

面向 ``PersistentFetchCache`` 的持久条目：按请求在内存中构建轻量统计，不落盘索引，
不修改缓存内容/指标。支持英文/Unicode 单词与 CJK 字符（unigram + bigram），大小写不敏感，
多关键词优先 AND、无完整命中时回退部分匹配。原始 HTML（compress=False 的抓取结果）不作为
“已抓正文”参与检索；纯 Markdown/文本与已解析文档保留。
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from typing import Any, Iterator

ENGINE = "cache-bm25"
BM25_K1 = 1.5
BM25_B = 0.75
DEFAULT_SNIPPET_CHARS = 300
MIN_SNIPPET_CHARS = 80
MAX_SNIPPET_CHARS = 2000
MAX_QUERY_CHARS = 500
MAX_RESULTS = 20

_CJK_CLASS = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN_RE = re.compile("[" + _CJK_CLASS + "]+|[^\\W_" + _CJK_CLASS + "]+", re.UNICODE)
_CJK_RUN_RE = re.compile("[" + _CJK_CLASS + "]")
_WHITESPACE_RE = re.compile(r"\s+")

_HTML_TAG_NAMES = (
    "html|head|body|title|meta|link|base|script|style|noscript|div|span|p|br|hr|"
    "a|img|ul|ol|li|dl|dt|dd|table|thead|tbody|tfoot|tr|td|th|caption|form|input|"
    "button|select|option|textarea|label|fieldset|legend|section|article|aside|nav|"
    "header|footer|main|figure|figcaption|iframe|svg|canvas|video|audio|source|embed|"
    "object|param|h[1-6]|pre|code|blockquote"
)
_HTML_TAG_RE = re.compile(r"</?(?:" + _HTML_TAG_NAMES + r")\b[^>]*>", re.IGNORECASE)
_LEADING_HTML_RE = re.compile(
    r"^(?:<!doctype\s+html\b|<\?xml\b[^>]*\?>\s*<html\b|<html[\s>]|<head[\s>]|<body[\s>]|"
    r"<(?:div|span|p|article|section|main|header|footer|nav|table|thead|tbody|tr|td|th|ul|ol|li|"
    r"dl|dt|dd|h[1-6]|form|script|style|meta|link|title|pre|blockquote|figure|figcaption|iframe|"
    r"svg|noscript)\b[^>]*>)",
    re.IGNORECASE,
)
_HTML_COMMENT_LEAD_RE = re.compile(r"^(?:<!--.*?-->\s*)+", re.DOTALL)


def _iter_tokens(text: str) -> Iterator[str]:
    """生成规范化 token：英文/Unicode 单词整词；CJK 连续段输出 unigram + bigram。"""
    if not isinstance(text, str) or not text:
        return
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for match in _TOKEN_RE.finditer(normalized):
        run = match.group(0)
        if _CJK_RUN_RE.match(run):
            for idx, ch in enumerate(run):
                yield ch
                if idx + 1 < len(run):
                    yield run[idx:idx + 2]
        else:
            yield run


def tokenize(text: str) -> list[str]:
    """把文本切成检索 token 列表（NFKC + casefold，大小写不敏感）。"""
    if not isinstance(text, str) or not text:
        return []
    return list(_iter_tokens(text))


def has_searchable_tokens(query: str) -> bool:
    """query 是否包含至少一个可检索 token。"""
    if not isinstance(query, str) or not query:
        return False
    return any(True for _ in _iter_tokens(query))


def split_query_terms(query: str) -> list[str]:
    """按空白拆分查询词并按 NFKC+casefold 去重，保留原词用于 matched_terms 与片段定位。"""
    if not isinstance(query, str):
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for raw in query.split():
        term = raw.strip()
        if not term:
            continue
        key = unicodedata.normalize("NFKC", term).casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def looks_like_raw_html(content: str, result: dict[str, Any] | None = None) -> bool:
    """判断 content 是否像未压缩的原始 HTML 响应。

    规则：带 ``format`` 或 ``document`` 元数据的已解析文档保留；其余文本去除 BOM/前导空白与
    前导 HTML 注释后以 ``<`` 开头，且满足以下任一条件即视为原始 HTML：
    1) 以 doctype/html/head/body/xml+html 或常见块级 HTML 标签开头；
    2) 前 20000 字符内匹配到至少 3 个 HTML 标签；
    3) 同时出现 ``<html`` 与 ``</html>`` 或 ``<body`` 与 ``</body>``。
    """
    if not isinstance(content, str):
        return False
    if isinstance(result, dict):
        fmt = result.get("format")
        if isinstance(fmt, str) and fmt.strip():
            return False
        if isinstance(result.get("document"), dict):
            return False
    text = content.lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        return False
    stripped = _HTML_COMMENT_LEAD_RE.sub("", text, count=1)
    if not stripped:
        return False
    if _LEADING_HTML_RE.match(stripped[:4096]):
        return True
    sample = stripped[:20000]
    if len(_HTML_TAG_RE.findall(sample)) >= 3:
        return True
    low = sample.lower()
    if ("<html" in low and "</html>" in low) or ("<body" in low and "</body>" in low):
        return True
    return False


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def extract_document(entry: Any, *, now: float | None = None) -> dict[str, Any] | None:
    """从缓存条目提取可检索正文文档；不满足条件（失败/空正文/原始 HTML）返回 None。"""
    if not isinstance(entry, dict):
        return None
    stored_at = _finite_number(entry.get("stored_at"))
    if stored_at is None:
        return None
    result = entry.get("result")
    if not isinstance(result, dict) or not result.get("success"):
        return None
    content = result.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    if looks_like_raw_html(content, result):
        return None
    url = result.get("url")
    if not isinstance(url, str) or not url.strip():
        alt = result.get("effective_url")
        url = alt if isinstance(alt, str) and alt.strip() else ""
    title = result.get("title")
    title = title.strip() if isinstance(title, str) and title.strip() else None
    fmt = result.get("format")
    fmt = fmt.strip() if isinstance(fmt, str) and fmt.strip() else None
    current = time.time() if now is None else float(now)
    return {
        "url": url,
        "title": title,
        "format": fmt,
        "content": content,
        "stored_at": stored_at,
        "age_seconds": max(0.0, current - stored_at),
    }


def make_snippet(content: str, terms: list[str] | tuple[str, ...], max_chars: int = DEFAULT_SNIPPET_CHARS) -> str:
    """生成围绕命中词的片段（折叠空白），严格不超过 max_chars 字符，含省略号。"""
    if not isinstance(content, str) or max_chars <= 0:
        return ""
    budget = int(max_chars)
    text = _WHITESPACE_RE.sub(" ", content).strip()
    if not text:
        return ""
    if len(text) <= budget:
        return text
    if budget <= 1:
        return "…"[:budget]
    lower = text.lower()
    pos = -1
    for term in terms or ():
        if not isinstance(term, str):
            continue
        candidate = term.strip().lower()
        if not candidate:
            continue
        found = lower.find(candidate)
        if found >= 0:
            pos = found
            break
    if pos < 0:
        for term in terms or ():
            if not isinstance(term, str):
                continue
            for tok in _iter_tokens(term):
                found = lower.find(tok)
                if found >= 0:
                    pos = found
                    break
            if pos >= 0:
                break
    if pos < 0:
        pos = 0
    if pos <= budget // 4:
        body = text[: budget - 1].rstrip()
        return body + "…"
    content_budget = budget - 2
    if content_budget < 1:
        content_budget = 1
    start = max(0, pos - content_budget // 4)
    end = start + content_budget
    if end >= len(text):
        end = len(text)
        start = max(0, end - content_budget)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    snippet = (prefix + text[start:end] + suffix).strip()
    if len(snippet) > budget:
        snippet = snippet[: budget - 1] + "…" if budget > 1 else snippet[:budget]
    return snippet


def search_entries(
    entries: Any,
    query: str,
    *,
    limit: int = 5,
    max_snippet_chars: int = DEFAULT_SNIPPET_CHARS,
    now: float | None = None,
) -> dict[str, Any]:
    """在内存中对缓存条目执行只读 BM25 检索并返回排序后的命中页面与片段。

    - 仅检索 ``result.success`` 为真、``content`` 为非空字符串且非原始 HTML 的条目。
    - 多关键词（按空白拆分）优先 AND：所有查询词的全部 token 都出现；无完整命中时回退 ANY。
    - 只统计查询词相关 token 的 tf/df，不构建完整倒排索引，内存有界。
    - 结果不包含整篇正文，仅返回长度受限的 ``snippet``。
    """
    cache_entries = len(entries) if isinstance(entries, dict) else 0
    current = time.time() if now is None else float(now)
    terms = split_query_terms(query)
    term_tokens: list[tuple[str, tuple[str, ...]]] = []
    for term in terms:
        toks = tokenize(term)
        if toks:
            term_tokens.append((term, tuple(dict.fromkeys(toks))))
    q_tokens: list[str] = []
    seen_tokens: set[str] = set()
    for _, term_toks in term_tokens:
        for tok in term_toks:
            if tok not in seen_tokens:
                seen_tokens.add(tok)
                q_tokens.append(tok)
    docs: list[dict[str, Any]] = []
    if isinstance(entries, dict):
        for entry in entries.values():
            doc = extract_document(entry, now=current)
            if doc is None:
                continue
            tf: dict[str, int] = {}
            length = 0
            if seen_tokens:
                for tok in _iter_tokens(doc["content"]):
                    length += 1
                    if tok in seen_tokens:
                        tf[tok] = tf.get(tok, 0) + 1
            doc["tf"] = tf
            doc["length"] = length
            docs.append(doc)
    searched_entries = len(docs)
    if not docs or not q_tokens:
        return {
            "results": [],
            "cache_entries": cache_entries,
            "searched_entries": searched_entries,
            "match_mode": "none",
        }
    n_docs = len(docs)
    total_length = sum(doc["length"] for doc in docs)
    avgdl = total_length / n_docs if n_docs else 0.0
    df: dict[str, int] = {tok: 0 for tok in q_tokens}
    for doc in docs:
        tf = doc["tf"]
        for tok in q_tokens:
            if tf.get(tok, 0) > 0:
                df[tok] += 1
    idf = {
        tok: math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
        for tok in q_tokens
    }
    full_matches: list[tuple[dict[str, Any], list[str]]] = []
    any_matches: list[tuple[dict[str, Any], list[str]]] = []
    all_terms = [term for term, _ in term_tokens]
    for doc in docs:
        tf = doc["tf"]
        matched_any: list[str] = []
        all_ok = True
        for term, term_toks in term_tokens:
            present = 0
            for tok in term_toks:
                if tf.get(tok, 0) > 0:
                    present += 1
            if present == len(term_toks):
                matched_any.append(term)
            else:
                all_ok = False
                if present > 0:
                    matched_any.append(term)
        if all_ok:
            full_matches.append((doc, list(all_terms)))
        if matched_any:
            any_matches.append((doc, matched_any))
    if full_matches:
        candidates = full_matches
        match_mode = "all"
    else:
        candidates = any_matches
        match_mode = "any" if any_matches else "none"
    if not candidates:
        return {
            "results": [],
            "cache_entries": cache_entries,
            "searched_entries": searched_entries,
            "match_mode": "none",
        }
    scored: list[tuple[float, dict[str, Any], list[str]]] = []
    if avgdl > 0:
        for doc, matched in candidates:
            tf = doc["tf"]
            norm = BM25_K1 * (1.0 - BM25_B + BM25_B * doc["length"] / avgdl)
            score = 0.0
            for tok in q_tokens:
                freq = tf.get(tok, 0)
                if freq <= 0:
                    continue
                score += idf[tok] * (freq * (BM25_K1 + 1.0)) / (freq + norm)
            scored.append((score, doc, matched))
    else:
        for doc, matched in candidates:
            scored.append((0.0, doc, matched))
    scored.sort(key=lambda item: (-item[0], -item[1]["stored_at"], item[1]["url"]))
    try:
        effective_limit = int(limit)
    except (TypeError, ValueError):
        effective_limit = 5
    effective_limit = max(1, effective_limit)
    try:
        max_chars = int(max_snippet_chars)
    except (TypeError, ValueError):
        max_chars = DEFAULT_SNIPPET_CHARS
    results: list[dict[str, Any]] = []
    for score, doc, matched in scored[:effective_limit]:
        item: dict[str, Any] = {
            "url": doc["url"],
            "snippet": make_snippet(doc["content"], matched, max_chars),
            "score": round(score, 6),
            "matched_terms": matched,
            "age_seconds": round(doc["age_seconds"], 3),
            "content_length": len(doc["content"]),
            "stored_at": doc["stored_at"],
        }
        if doc.get("title") is not None:
            item["title"] = doc["title"]
        if doc.get("format") is not None:
            item["format"] = doc["format"]
        results.append(item)
    return {
        "results": results,
        "cache_entries": cache_entries,
        "searched_entries": searched_entries,
        "match_mode": match_mode,
    }
