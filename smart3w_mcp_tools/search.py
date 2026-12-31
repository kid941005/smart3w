# 由 mcp_server.py 拆分出的 MCP 工具实现；通过 srv 动态访问 mcp_server 的全局对象，保持可测性。
import copy
import functools
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import cast

from smart3w_activity import activity_call, record_engine
from smart3w_auth import current_owner
from smart3w_mcp_tools._server import srv
from smart3w_provider_config import (
    canonical_provider,
    canonical_provider_chain,
    effective_searxng_instance,
    search_routing_signature,
)
from smart3w_rank import to_public_response
from smart3w_result_meta import attach_result_meta
from smart3w_runtime_settings import get_runtime_setting, runtime_settings_digest
from smart3w_time_capabilities import validate_time_range

# 影响搜索结果/写入 TTL 的运行期设置；只读回时使用的 content_max_chars 另行处理。
SEARCH_CACHE_RUNTIME_KEYS: tuple[str, ...] = (
    "search_count",
    "read_top",
    "read_top_timeout",
    "search_cache_ttl",
    "search_recent_cache_ttl",
    "fusion_search_budget_seconds",
    "request_budget_seconds",
)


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
        owner = current_owner()
        deadline = srv.request_deadline(get_runtime_setting("request_budget_seconds", srv.MAX_REQUEST_BUDGET_SECONDS))
        read_timeout = max(
            1,
            int(get_runtime_setting("read_top_timeout", getattr(srv, "READ_TOP_TIMEOUT", 8))),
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
                    owner=owner,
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
                            "content_truncated": bool(fetched.get("truncated") or fetched.get("content_truncated")),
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


class _SearchFlight:
    """同一个 cache_key 的一次在途冷启动搜索；跟随者等待 event 并复用 outcome。"""

    __slots__ = ("event", "outcome", "waiters")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.outcome: tuple[str, object] | None = None
        self.waiters = 0


# 仅在登记/摘除在途请求和发布结果时持有；绝不在上游 search_web 或正文抓取期间持有。
_SEARCH_FLIGHT_LOCK = threading.Lock()
_SEARCH_FLIGHTS: dict[object, _SearchFlight] = {}


def _clone_search_data(data: dict) -> dict:
    """返回调用方独占的结果副本，避免调用方修改缓存/在途共享对象。"""
    return copy.deepcopy(data)


def _search_failure(query: str, error: str) -> dict[str, object]:
    return {
        "success": False,
        "query": query,
        "results": [],
        "result_count": 0,
        "error": error,
        "error_code": "SEARCH_FAILED",
    }


def _search_from_cache(cached_entry: tuple[object, float], read_top: int, content_max_chars: int) -> dict:
    cached, age = cached_entry
    data = _clone_search_data(cast(dict, cached))
    data["cached"] = True
    data["cache_age_seconds"] = round(age, 1)
    _record_reused_engine(data, phase="cache")
    return srv._attach_search_content(data, read_top, content_max_chars) if read_top else data


def _record_reused_engine(data: object, *, phase: str) -> None:
    """缓存命中/单飞跟随复用结果时，按原结果 provider 记一条 cached engine。"""
    try:
        if not isinstance(data, dict):
            record_engine(
                "unknown",
                status="failed",
                result_count=0,
                latency_ms=0,
                error_code="INVALID_RESPONSE",
                category="invalid_response",
                cached=True,
                phase=phase,
            )
            return
        success = bool(data.get("success"))
        raw_count = data.get("result_count")
        if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
            raw_results = data.get("results")
            raw_count = len(raw_results) if isinstance(raw_results, list) else 0
        if success:
            status = "ok" if raw_count > 0 else "empty"
            error_code = ""
        else:
            status = "failed"
            error_code = data.get("error_code") or "SEARCH_FAILED"
        raw_provider = data.get("provider") or data.get("engine") or "unknown"
        provider = raw_provider if isinstance(raw_provider, str) and raw_provider else "unknown"
        record_engine(
            provider,
            status=status,
            result_count=raw_count,
            latency_ms=0,
            error_code=error_code,
            cached=True,
            phase=phase,
        )
    except Exception:
        return


def _record_follower_failure(error_code: str, category: str) -> None:
    """单飞跟随失败/超时记录一条 engine 摘要（不保存原始错误文本）。"""
    try:
        record_engine(
            "singleflight",
            status="failed",
            result_count=0,
            latency_ms=0,
            error_code=error_code,
            category=category,
            cached=False,
            phase="singleflight",
        )
    except Exception:
        return


def _cache_search_result(cache_key: object, data: dict, time_range: str) -> None:
    fusion_info = data.get("fusion")
    fusion_low = isinstance(fusion_info, dict) and fusion_info.get("low_confidence") is True
    # 单源/融合都可能给出顶层 low_confidence（仅布尔 True 视为低置信）；
    # 空结果也不应进入缓存，否则后续查询会把“无可用结果”当成命中。
    low_confidence = data.get("low_confidence") is True or fusion_low
    results = data.get("results")
    has_results = isinstance(results, list) and len(results) > 0
    config_degraded = data.get("config_degraded") is True
    if data.get("success") and has_results and not low_confidence and not config_degraded:
        if time_range in ("day", "week"):
            ttl = get_runtime_setting("search_recent_cache_ttl", srv.SEARCH_CACHE_RECENT_TTL)
        else:
            ttl = get_runtime_setting("search_cache_ttl", srv.SEARCH_CACHE_TTL)
        srv.SEARCH_CACHE.put(cache_key, data, ttl=ttl)


def _run_search_flight(
    cache_key: object,
    flight: _SearchFlight,
    query: str,
    count: int,
    instance: object,
    deadline: float,
    *,
    language: str,
    time_range: str,
    categories: str,
    safesearch: int,
    engines: str,
    provider: str,
    fallback: str,
    intent: str,
    want_content: bool,
    include_raw: bool,
    fusion_mode: str,
) -> tuple[str, object]:
    """执行一次上游搜索、按策略写缓存并把同一 outcome 发布给等待者。

    缓存写入先于从在途表摘除，这样在锁内复查缓存的后来者不会在 leader 刚写完
    缓存时误判为无在途请求而重复发起上游搜索。任何异常都会在 finally 中摘除
    登记并唤醒等待者，避免遗留永久在途项。
    """
    outcome: tuple[str, object] | None = None
    cache_error: Exception | None = None
    try:
        try:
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
            outcome = ("error", f"搜索失败: {exc}")
        else:
            if not isinstance(data, dict):
                outcome = ("error", "搜索服务返回了非对象 JSON")
            else:
                outcome = ("data", data)
                try:
                    _cache_search_result(cache_key, data, time_range)
                except Exception as exc:
                    # 保留原行为：缓存写入异常向 leader 调用方传播；先记录失败结果，
                    # finally 会唤醒并清理在途项，跟随者不会永久挂起。
                    outcome = ("error", f"搜索失败: {exc}")
                    cache_error = exc
    finally:
        if outcome is None:
            outcome = ("error", "搜索失败: 上游搜索被中断")
        with _SEARCH_FLIGHT_LOCK:
            if _SEARCH_FLIGHTS.get(cache_key) is flight:
                _SEARCH_FLIGHTS.pop(cache_key, None)
            flight.outcome = outcome
            flight.event.set()
    if cache_error is not None:
        raise cache_error
    return outcome


def _smart3w_search_impl(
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
    response_mode: str = "compact",
    max_total_chars: int = 20000,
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
        response_mode: 返回体视图：compact（MCP 默认，仅保留检索必需字段与显式 trust 标记）、
            full（保留全部既有字段）、debug（完整诊断视图，目前包含 full 的全部字段）。
            此参数只影响返回前裁剪，不进入搜索缓存键；同一缓存可服务三种视图。
        max_total_chars: compact 返回的整体 JSON 字符预算，默认 20000；超出时按排名截掉尾部整条结果，
            并以 truncated=true、has_more=true 标明。full/debug 不受该预算裁剪。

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
    response_mode = response_mode.strip().lower() if isinstance(response_mode, str) else response_mode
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
    if not isinstance(response_mode, str) or response_mode not in ("compact", "full", "debug"):
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "response_mode 必须是 compact、full 或 debug",
            "error_code": "INVALID_ARGUMENT",
        }
    if not srv._is_int(max_total_chars) or max_total_chars < 200 or max_total_chars > 1000000:
        return {
            "success": False,
            "query": query,
            "results": [],
            "result_count": 0,
            "error": "max_total_chars 必须是 200-1000000 的整数",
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
        canonical_provider(provider),
        canonical_provider_chain(fallback),
        intent,
        want_content,
        include_raw,
        fusion_mode,
        search_routing_signature(provider),
        runtime_settings_digest(SEARCH_CACHE_RUNTIME_KEYS),
    )
    cached_entry = srv.SEARCH_CACHE.get_with_age(cache_key)
    if cached_entry is not None:
        return _search_from_cache(cached_entry, read_top, content_max_chars)

    try:
        deadline = srv.request_deadline(get_runtime_setting("request_budget_seconds", srv.MAX_REQUEST_BUDGET_SECONDS))
    except Exception as exc:
        return _search_failure(query, f"搜索失败: {exc}")
    # 直接调用核心模块：不再经过 fetch.sh / 子进程，减少一次进程与 JSON 往返
    instance = effective_searxng_instance()
    flight: _SearchFlight | None = None
    cached_entry = None
    leader = False
    with _SEARCH_FLIGHT_LOCK:
        flight = _SEARCH_FLIGHTS.get(cache_key)
        if flight is None:
            # 锁内复查缓存：leader 先写缓存再从在途表摘除，避免刚写完缓存时重复搜索。
            cached_entry = srv.SEARCH_CACHE.get_with_age(cache_key)
            if cached_entry is None:
                flight = _SearchFlight()
                _SEARCH_FLIGHTS[cache_key] = flight
                leader = True
        else:
            # 在登记锁内计数，测试与诊断可确定性观测到已加入的跟随者数量。
            flight.waiters += 1
    if cached_entry is not None:
        return _search_from_cache(cached_entry, read_top, content_max_chars)
    assert flight is not None

    outcome: tuple[str, object] | None
    if leader:
        outcome = _run_search_flight(
            cache_key,
            flight,
            query,
            count,
            instance,
            deadline,
            language=language,
            time_range=time_range,
            categories=categories,
            safesearch=safesearch,
            engines=engines,
            provider=provider,
            fallback=fallback,
            intent=intent,
            want_content=want_content,
            include_raw=include_raw,
            fusion_mode=fusion_mode,
        )
    else:
        # 跟随者只等待 leader 的结果事件，不执行上游；用自己的请求截止时间兜底。
        if not flight.event.is_set():
            remaining = deadline - time.monotonic()
            if remaining > 0:
                flight.event.wait(remaining)
        outcome = flight.outcome if flight.event.is_set() else None
        if outcome is None:
            _record_follower_failure("SINGLEFLIGHT_TIMEOUT", "timeout")
            return _search_failure(query, "搜索失败: 等待同键在途搜索超时")

    kind, payload = outcome
    if kind == "error":
        if not leader:
            _record_follower_failure("SINGLEFLIGHT_FAILED", "unknown")
        return _search_failure(query, str(payload))
    if not isinstance(payload, dict):
        if not leader:
            _record_follower_failure("INVALID_RESPONSE", "invalid_response")
        return _search_failure(query, "搜索服务返回了非对象 JSON")
    data = _clone_search_data(payload)
    if not leader:
        _record_reused_engine(data, phase="singleflight")
    return srv._attach_search_content(data, read_top, content_max_chars) if read_top else data


@functools.wraps(_smart3w_search_impl)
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
    response_mode: str = "compact",
    max_total_chars: int = 20000,
) -> dict[str, object]:
    started = time.perf_counter()
    with activity_call(query, owner=current_owner()) as activity:
        result = _smart3w_search_impl(
            query,
            count=count,
            language=language,
            time_range=time_range,
            categories=categories,
            safesearch=safesearch,
            engines=engines,
            read_top=read_top,
            content_max_chars=content_max_chars,
            provider=provider,
            fallback=fallback,
            intent=intent,
            need_content=need_content,
            include_raw=include_raw,
            fusion_mode=fusion_mode,
            response_mode=response_mode,
            max_total_chars=max_total_chars,
        )
        activity.finish_from_result(result)
    latency_ms = (time.perf_counter() - started) * 1000.0
    enriched = attach_result_meta(result, latency_ms=latency_ms)
    effective_read_top = enriched.get("read_top", 0)
    normalized_mode = response_mode.strip().lower() if isinstance(response_mode, str) else "compact"
    if normalized_mode not in ("compact", "full", "debug"):
        normalized_mode = "compact"
    return to_public_response(
        enriched,
        normalized_mode,
        read_top=effective_read_top if isinstance(effective_read_top, int) and not isinstance(effective_read_top, bool) else 0,
        max_total_chars=max_total_chars if isinstance(max_total_chars, int) and not isinstance(max_total_chars, bool) else 20000,
    )


# functools.wraps 会复制被包装函数的名称；MCP 以函数 __name__ 注册工具，
# 必须显式恢复公开工具名，否则会注册成 _smart3w_search_impl。
smart3w_search.__name__ = "smart3w_search"
smart3w_search.__qualname__ = "smart3w_search"
