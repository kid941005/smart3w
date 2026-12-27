"""学术检索 MCP 工具：纯元数据调用 OpenAlex/Crossref/arXiv/Europe PMC，fulltext 复用 smart3w_fetch 的全套安全策略。"""

from __future__ import annotations

from typing import Any

from smart3w_scholar import ScholarFetcher, scholar_action

from .fetch import smart3w_fetch


def _fetch_scholar_fulltext(
    url: str,
    mode: str,
    timeout: int,
    query: str,
    max_length: int,
    max_tokens: int,
) -> dict[str, Any]:
    # 直接调用 smart3w_fetch：SSRF/allowlist/robots/PDF 解析/内容筛选与普通抓取完全一致。
    return smart3w_fetch(
        url,
        mode=mode,
        compress=True,
        timeout=timeout,
        max_length=max_length,
        start_index=0,
        use_cache=True,
        respect_robots=None,
        max_age_seconds=-1,
        query=query,
        max_tokens=max_tokens,
    )


def smart3w_scholar(
    action: str = "search",
    query: str = "",
    identifier: str = "",
    source: str = "auto",
    count: int = 10,
    page: int = 1,
    year_from: int = 0,
    year_to: int = 0,
    open_access_only: bool = False,
    sort: str = "relevance",
    include_abstract: bool = True,
    fetch_mode: str = "smart",
    timeout: int = 20,
    max_chars: int = 20000,
    content_query: str = "",
    max_tokens: int = 0,
) -> dict[str, object]:
    """Search scholarly literature, inspect works and relations, and read open-access full text.

    Uses OpenAlex, Crossref, arXiv and Europe PMC public scholarly metadata APIs; does not change
    the general web-search provider chain. source="auto" routes by topic and merges results with
    weighted reciprocal-rank fusion plus identifier/title deduplication; response includes
    coverage {queried, failed, skipped, cached} and per-paper sources/source_ranks/rrf_score.
    fulltext resolves an open-access candidate first, then fetches it through Smart3W's normal
    safe fetcher (SSRF/allowlist/robots/PDF parsing/content filters); JATS XML is converted to text.

    Args:
        action: One of 'search' (works matching query), 'work' (metadata for one DOI/Work ID),
                'citations' (works citing identifier), 'references' (referenced works),
                'fulltext' (resolve an OA candidate and fetch its text through smart3w_fetch).
        query: Search terms, required for action=search (1-500 characters).
        identifier: DOI, OpenAlex Work ID (W123...), arXiv ID (e.g. 1706.03762), PMID or PMCID
                for work/citations/references/fulltext.
        source: 'auto' (topic-routed multi-source search, or identifier-aware work/fulltext),
                'openalex', 'crossref', 'arxiv' or 'europepmc'. OpenAlex supports all actions;
                Crossref supports search, DOI work and explicit fulltext attempt; arXiv supports
                search and arXiv ID work/fulltext; Europe PMC supports search and DOI/PMID/PMCID
                work/fulltext. citations/references are OpenAlex-only.
        count: Results per page (1-25, default 10).
        page: 1-based page number (1-50, default 1).
        year_from: Optional lower publication year (0 = no bound).
        year_to: Optional upper publication year (0 = no bound).
        open_access_only: Only open-access works (OpenAlex/Europe PMC filters; not with crossref).
        sort: 'relevance', 'cited' (most cited first), or 'newest' (publication date descending).
        include_abstract: Include abstract when the source provides one (up to 4000 characters).
        fetch_mode: smart3w_fetch mode for fulltext: 'smart', 'get', 'fetch', or 'stealthy'.
        timeout: Per-request timeout in seconds (1-120; reused for each metadata/fulltext request).
        max_chars: Maximum returned fulltext characters (0 = unlimited, up to 200000).
        content_query: Optional relevance filter for fulltext paragraphs (up to 500 characters).
        max_tokens: Optional approximate context budget for fulltext (0 = unlimited).

    Returns:
        A JSON-serializable dict. Success: {success: true, action, source, ...}; search adds
        {query, page, count, returned, has_more, total_results?, results}; work adds {paper};
        citations/references add {subject, relation, page, count, returned, has_more, total_results?, results};
        fulltext adds {paper, fulltext_url, fulltext_kind, attempts, ...smart3w_fetch fields such as
        content, mode, method, truncated, format/document/pdf metadata, published_at?}.
        Search adds coverage and may add sources/source_failures; each merged paper may carry
        sources, source_ranks and rrf_score. When an earlier source failed and another succeeded,
        success includes source_failures. Searches are cached in-process (300s TTL, 256 entries)
        and multi-source routes skip failed sources during their cooldown.
        Failures: {success: false, action, error, error_code, source?, category?, retryable?,
        upstream_status?, retry_after_seconds?, provider_code?, source_failures?, attempts?, paper?}.
        Codes include INVALID_ARGUMENT, SCHOLAR_PROVIDER_ERROR, NO_OPEN_ACCESS, FULLTEXT_FETCH_FAILED.
        Fulltext candidates are bounded to at most 3 OA locations; failed smart3w_fetch attempts continue
        with the next candidate. Never returns API keys or raw upstream error bodies.
    """
    fetcher: ScholarFetcher = _fetch_scholar_fulltext
    return scholar_action(
        action=action,
        query=query,
        identifier=identifier,
        source=source,
        count=count,
        page=page,
        year_from=year_from,
        year_to=year_to,
        open_access_only=open_access_only,
        sort=sort,
        include_abstract=include_abstract,
        fetch_mode=fetch_mode,
        timeout=timeout,
        max_chars=max_chars,
        content_query=content_query,
        max_tokens=max_tokens,
        fetcher=fetcher,
    )
