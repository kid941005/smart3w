# 由 mcp_server.py 拆分出的 MCP 工具实现；通过 srv 动态访问 mcp_server 的全局对象，保持可测性。
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from smart3w_mcp_tools._server import srv
from smart3w_provider_config import effective_searxng_instance, search_routing_signature
from smart3w_runtime_settings import get_runtime_setting
from smart3w_time_capabilities import validate_time_range


def _attach_search_content(
    data: dict,
    read_top: int,
    content_max_chars: int,
) -> dict:
    """给搜索结果前 read_top 条补充正文；并行抓取，单条失败不影响整体搜索。"""
    results = data.get("results") or []
    enriched: list[dict] = []
    fetch_jobs: list[tuple[int, dict, str]] = []
    failed = 0
    reused = 0
    for index, item in enumerate(results):
        row = dict(item) if isinstance(item, dict) else {"title": "", "url": "", "snippet": ""}
        enriched.append(row)
        if index >= read_top:
            continue
        existing = row.get("content")
        if isinstance(existing, str) and existing.strip():
            total_length = len(existing)
            if content_max_chars and total_length > content_max_chars:
                row["content"] = existing[:content_max_chars]
                row["content_truncated"] = True
            else:
                row["content_truncated"] = bool(row.get("content_truncated"))
            row.setdefault("content_total_length", total_length)
            reused += 1
            continue
        url = row.get("url")
        if not isinstance(url, str) or srv._validate_http_url(url):
            row.update(
                {
                    "content": "",
                    "content_truncated": False,
                    "read_error": "搜索结果 URL 非法或不在 allowlist",
                    "read_error_code": "INVALID_ARGUMENT",
                }
            )
            failed += 1
            continue
        fetch_jobs.append((index, row, url))

    succeeded = reused
    if fetch_jobs:
        deadline = srv.request_deadline(
            get_runtime_setting("request_budget_seconds", srv.MAX_REQUEST_BUDGET_SECONDS)
        )
        read_timeout = max(
            1,
            int(
                get_runtime_setting(
                    "read_top_timeout", getattr(srv, "READ_TOP_TIMEOUT", 8)
                )
            ),
        )
        # read_top 最多 5 条，全部并发提交；每条再受独立的较短墙钟预算约束，
        # 避免单个慢页面把整次搜索拖到请求级上限。
        with ThreadPoolExecutor(max_workers=min(5, len(fetch_jobs))) as executor:
            futures = {}
            for index, row, url in fetch_jobs:
                now = time.monotonic()
                page_deadline = min(deadline, now + read_timeout)
                page_timeout = max(1, int(page_deadline - now))
                future = executor.submit(
                    srv._run_fetch_file,
                    url,
                    "get",
                    True,
                    page_timeout,
                    content_max_chars,
                    0,
                    use_cache=True,
                    respect_robots=True,
                    deadline=page_deadline,
                )
                futures[future] = (index, row)
            for future in as_completed(futures):
                index, row = futures[future]
                try:
                    fetched = future.result()
                except Exception as exc:  # noqa: BLE001 - 单条失败不能影响整体搜索
                    fetched = {"success": False, "error": str(exc), "error_code": "FETCH_FAILED"}
                if fetched.get("success"):
                    row.update(
                        {
                            "content": fetched.get("content", ""),
                            "content_truncated": bool(
                                fetched.get("truncated") or fetched.get("content_truncated")
                            ),
                            "content_total_length": fetched.get("total_length", 0),
                        }
                    )
                    if fetched.get("effective_url"):
                        row["effective_url"] = fetched["effective_url"]
                    for key in ("published_at", "published_at_source"):
                        value = fetched.get(key)
                        if value and not row.get(key):
                            row[key] = value
                    succeeded += 1
                else:
                    row.update(
                        {
                            "content": "",
                            "content_truncated": False,
                            "read_error": fetched.get("error") or "正文抓取失败",
                            "read_error_code": fetched.get("error_code", "FETCH_FAILED"),
                        }
                    )
                    failed += 1

    out = dict(data)
    out["results"] = enriched
    out["read_top"] = read_top
    out["read_succeeded"] = succeeded
    out["read_failed"] = failed
    out["read_reused"] = reused
    return out


def smart3w_search(
    query: str,
    count: int | None = None,
    language: str = "",
    time_range: str = "",
    categories: str = "",
    safesearch: int = 0,
    engines: str = "",
    read_top: int | None = None,
    content_max_chars: int = 5000,
    provider: str = "",
    fallback: str = "",
    intent: str = "",
    need_content: bool = False,
    include_raw: bool = False,
    fusion_mode: str = "balanced",
) -> dict[str, object]:
    """Search the web via 可切换 provider（SearXNG / DeepSeek / Tavily / Brave / Exa / Firecrawl / 元宝 / 豆包 / AnySearch），并支持显式多源并发融合。

    统一输出契约 + 查询操作符 + 轻量重排 + 多实例 fallback + TTL 缓存。
    未显式传 count/read_top 时使用 WebUI 运行期设置；显式参数仍优先。

    Args:
        query: 搜索关键词
        count: 返回结果数量 (1-100)；省略时使用 WebUI 的默认搜索结果数量
        language: 语言，如 zh-CN / en-US（留空表示不指定）
        time_range: 时间范围，固定档 day/week/month/year，或自定义相对档 <数字><h|d|w|mo|y>（如 12h、3d、2w、2mo、1y；空表示不限）。查询中的 after:/before: 绝对边界优先于相对档
        categories: 搜索分类，逗号分隔，如 general,news,images（空表示默认）
        safesearch: 安全搜索 0=关闭 1=中等 2=严格
        engines: 指定引擎，逗号分隔，如 google,bing（空表示 SearXNG 默认）
        read_top: 是否顺带读取前 N 条结果正文（0-5；0 表示不读）；省略时使用 WebUI 的默认即读正文条数
        content_max_chars: 每条正文最大字符数（0 表示不截断，默认 5000）
        provider: 搜索 provider：searxng/deepseek/tavily/brave/exa/firecrawl/yuanbao/doubao/anysearch，或路由 auto/free/priority/multi（balanced/deep 可作为 multi 简写）。
            留空时按 WebUI 默认策略 > SMART3W_SEARCH_PROVIDER > searxng 决定；显式 provider 优先于两者。
            WebUI 默认策略可将多源融合设为默认：multi（均衡，最多 3 个来源）或 deep（深度，最多 6 个来源），也可选择单源
            free/priority/auto/单个 provider；未显式传 provider 时按该默认进入单源或多源路径。
            priority 按 WebUI 卡片顺序选择首个已启用且配置完整的来源；auto 按查询特征选择；
            free 为免费优先策略：先按 WebUI 保存的免费清单，否则按 SMART3W_SEARCH_FREE_PROVIDERS
            （逗号分隔，默认 searxng），随后自动追加支持匿名免 key 的来源（Tavily/Exa/Firecrawl/AnySearch，
            free 模式强制走匿名档，不消耗已配置 key 的额度），全部失败后再按 fallback 及其余卡片顺序回退。
            multi 为显式多源并发融合：按 priority 链取前 N 个可用来源（有日期窗口且无 engines/categories
            时按时间能力排序），共享运行期预算并合并规范 URL；默认串行行为不变。
        fallback: 逗号分隔的 fallback 链；留空读 SMART3W_SEARCH_FALLBACKS
        intent: 原始问题/意图，用于本地重排；DeepSeek 会作为 ori_question（截断 128 字符）发送，不拼进搜索关键词
        need_content: 让支持正文的 provider 直接返回 content；read_top>0 时自动开启
        include_raw: 为 true 时每条 SearXNG 结果附带 raw（上游原始对象），默认 false
        fusion_mode: provider=multi（或 balanced/deep 简写、WebUI 默认策略为 multi）时的融合档位：balanced=最多 3 个来源，
            deep=最多 6 个来源；默认 balanced。WebUI 默认策略为 deep 时固定深度档。预算由 WebUI 运行设置 fusion_search_budget_seconds 控制。

    Returns:
        dict: {success, query, provider, engine, instance, params, results,
               result_count, pages_fetched?, has_more?, total_results?,
               read_top?, read_succeeded?, read_failed?, read_reused?,
               answers?, corrections?, suggestions?, infoboxes?, cached?, log,
                provider_failures?（按 provider 的失败分类、状态码与冷却剩余秒数），
                access_mode?, providers_tried?, providers_succeeded?, fusion?, time_filter?}
        每条 results 带 title/url/snippet/summary/score/authority/rerank_score；
        多源融合结果另带 seenIn/agreement_count/confidence/uncertain/provider/providers；
        时间过滤为近似/不支持时 time_filter.degraded=true，并列出各来源能力；
        低置信度（fusion.low_confidence=true）的融合结果不写入服务端搜索缓存。
        SearXNG 结果另带 category/engine/positions/extra，可能带
        engine_positions/published_at/published_at_source/published_raw/raw；
        pages_fetched/has_more/total_results 仅在 SearXNG 成功路径提供。
    """
    query = (query or "").strip() if isinstance(query, str) else ""
    language = language.strip() if isinstance(language, str) else ""
    categories = categories.strip() if isinstance(categories, str) else ""
    engines = engines.strip() if isinstance(engines, str) else ""
    provider = provider.strip() if isinstance(provider, str) else provider
    fallback = fallback.strip() if isinstance(fallback, str) else fallback
    intent = intent.strip() if isinstance(intent, str) else intent
    fusion_mode = fusion_mode.strip().lower() if isinstance(fusion_mode, str) else fusion_mode
    if time_range is not None and not isinstance(time_range, str):
        time_range = None
    if count is None:
        count = get_runtime_setting("search_count", 10)
    if read_top is None:
        read_top = get_runtime_setting("read_top", 0)
    if not query:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "query 不能为空",
            "error_code": "INVALID_ARGUMENT",
        }
    if not srv._is_int(count) or count < 1 or count > 100:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "count 必须是 1-100 的整数",
            "error_code": "INVALID_ARGUMENT",
        }
    if not srv._is_int(safesearch) or safesearch not in (0, 1, 2):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "safesearch 必须是 0/1/2",
            "error_code": "INVALID_ARGUMENT",
        }
    if time_range is None:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "time_range 必须是 day/week/month/year，或 <数字><h|d|w|mo|y>（如 12h、3d、2mo）之一或留空",
            "error_code": "INVALID_ARGUMENT",
        }
    try:
        time_range = validate_time_range(time_range)
    except ValueError as exc:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": str(exc),
            "error_code": "INVALID_ARGUMENT",
        }
    if not srv._is_int(read_top) or read_top < 0 or read_top > 5:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "read_top 必须是 0-5 的整数",
            "error_code": "INVALID_ARGUMENT",
        }
    if not srv._is_int(content_max_chars) or content_max_chars < 0 or content_max_chars > 200000:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "content_max_chars 必须是 0-200000 的整数（0 表示不截断）",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(provider, str) or len(provider) > 32:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "provider 必须是长度不超过 32 的字符串",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(fallback, str) or len(fallback) > 256:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "fallback 必须是长度不超过 256 的字符串",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(fusion_mode, str) or fusion_mode not in ("balanced", "deep"):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "fusion_mode 必须是 balanced 或 deep",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(intent, str) or len(intent) > 2000:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "intent 必须是长度不超过 2000 的字符串",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(need_content, bool):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "need_content 必须是布尔值",
            "error_code": "INVALID_ARGUMENT",
        }
    if not isinstance(include_raw, bool):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "include_raw 必须是布尔值",
            "error_code": "INVALID_ARGUMENT",
        }
    want_content = need_content or read_top > 0

    cache_key = (
        query,
        count,
        language,
        time_range,
        categories,
        safesearch,
        engines,
        provider,
        fallback,
        intent,
        want_content,
        include_raw,
        fusion_mode,
        search_routing_signature(provider),
    )
    cached_entry = srv.SEARCH_CACHE.get_with_age(cache_key)
    if cached_entry is not None:
        cached, age = cached_entry
        data = {**cached, "cached": True, "cache_age_seconds": round(age, 1)}
        return srv._attach_search_content(data, read_top, content_max_chars) if read_top else data

        # 直接调用核心模块：不再经过 fetch.sh / 子进程，减少一次进程与 JSON 往返
    instance = effective_searxng_instance()
    try:
        deadline = srv.request_deadline(
            get_runtime_setting("request_budget_seconds", srv.MAX_REQUEST_BUDGET_SECONDS)
        )
        data = srv.search_web(
            query,
            count,
            instance,
            language=language,
            time_range=time_range,
            categories=categories,
            safesearch=safesearch,
            engines=engines,
            provider=provider,
            fallback=fallback,
            intent=intent,
            need_content=want_content,
            deadline=deadline,
            include_raw=include_raw,
            fusion_mode=fusion_mode,
        )
    except Exception as exc:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": f"搜索失败: {exc}",
            "error_code": "SEARCH_FAILED",
        }
    if not isinstance(data, dict):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "搜索服务返回了非对象 JSON",
            "error_code": "SEARCH_FAILED",
        }
    fusion_info = data.get("fusion")
    low_confidence = isinstance(fusion_info, dict) and fusion_info.get("low_confidence") is True
    if data.get("success") and not low_confidence:
        if time_range in ("day", "week"):
            ttl = get_runtime_setting(
                "search_recent_cache_ttl", srv.SEARCH_CACHE_RECENT_TTL
            )
        else:
            ttl = get_runtime_setting("search_cache_ttl", srv.SEARCH_CACHE_TTL)
        srv.SEARCH_CACHE.put(cache_key, data, ttl=ttl)
    return srv._attach_search_content(data, read_top, content_max_chars) if read_top else data
