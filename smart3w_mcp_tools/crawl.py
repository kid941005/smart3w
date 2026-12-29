# 由 mcp_server.py 拆分出的 MCP 工具实现；通过 srv 动态访问 mcp_server 的全局对象，保持可测性。
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from smart3w_auth import current_owner
from smart3w_mcp_tools._server import srv
from smart3w_runtime_settings import get_runtime_setting


def _payload_bytes(result: dict) -> int:
    """估算抓取结果正文的字节数，用于请求级总输出预算。"""
    content = result.get("content")
    return len(content.encode("utf-8", "ignore")) if isinstance(content, str) else 0


def _crawl_site(
    seed_url: str,
    mode: str,
    compress: bool,
    timeout: int,
    max_length: int,
    respect_robots: bool,
    max_depth: int,
    max_pages: int,
    same_domain: bool,
    path_include: str,
    path_exclude: str,
    job: dict | None = None,
    concurrency: int = 3,
    owner: str | None = None,
) -> dict[str, object]:
    """从 seed_url 开始按层有界并行 BFS；每页先取原始 HTML 发现链接，再压缩正文。"""
    if owner is None:
        owner = current_owner()
    cancel_event = job.get("cancel_event") if job is not None else None

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    # frontier 始终为同一深度（或首批候选）的待抓取项；逐层推进保持确定性 BFS 顺序。
    frontier: list[tuple[str, int]] = [(seed_url, 0)]
    queued: set[str] = {srv.normalize_url(seed_url)}
    visited: set[str] = set()
    results: list[dict] = []
    invalid: list[str] = []
    # 队列上限按 max_pages 放大但仍封顶，防止宽站/站群把 URL 与原始 HTML 无界堆积
    queue_limit = max(100, min(5000, max_pages * 10))
    truncated = False
    deadline = time.monotonic() + get_runtime_setting(
        "max_crawl_seconds", srv.MAX_CRAWL_SECONDS
    )
    deadline_exceeded = False
    budget = srv.ByteBudget(srv.MAX_FETCH_OUTPUT_BYTES)
    budget_exceeded = False
    cancelled = False
    workers = max(1, min(8, concurrency))

    def _fetch_raw(url: str) -> dict:
        remaining = max(0.0, deadline - time.monotonic())
        per_fetch_timeout = max(1, min(timeout, int(remaining) or 1))
        return srv._run_fetch_file(
            url,
            mode,
            False,
            per_fetch_timeout,
            max_length=0,
            start_index=0,
            use_cache=True,
            respect_robots=respect_robots,
            cancel_event=cancel_event,
            deadline=deadline,
            owner=owner,
        )

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="smart3w-bfs") as pool:
        while frontier and len(results) < max_pages:
            if _cancelled():
                cancelled = True
                break
            if time.monotonic() >= deadline:
                deadline_exceeded = True
                break

            # 按发现顺序筛出本层候选；受剩余 max_pages 名额约束，超出部分留待未完成状态。
            wave: list[tuple[str, int]] = []
            for url, depth in frontier:
                if len(wave) >= max_pages - len(results):
                    # 本层尚有未处理候选，达到 max_pages 上限属于截断。
                    truncated = True
                    break
                key = srv.normalize_url(url)
                if key in visited:
                    continue
                if srv._validate_http_url(url):
                    # 非法 URL 不进入 visited 统计，避免 unique 与 succeeded+failed 不一致
                    if url not in invalid:
                        invalid.append(url)
                    continue
                visited.add(key)
                wave.append((url, depth))
            frontier = []
            if not wave:
                continue

            # 按发现顺序处理本层结果；提前退出时取消尚未启动的排队任务，避免预算耗尽后继续抓取。
            futures = [pool.submit(_fetch_raw, url) for url, _depth in wave]
            next_frontier: list[tuple[str, int]] = []
            processed = 0
            try:
                for (url, depth), future in zip(wave, futures):
                    processed += 1
                    if _cancelled():
                        cancelled = True
                        break
                    try:
                        raw = future.result()
                    except srv.FetchCancelledError:
                        cancelled = True
                        break
                    except srv.FetchTimeoutError as exc:
                        if time.monotonic() >= deadline or "预算已耗尽" in str(exc):
                            deadline_exceeded = True
                            break
                        results.append(
                            {
                                "success": False,
                                "url": url,
                                "mode": mode,
                                "error": str(exc),
                                "error_code": exc.error_code,
                                "depth": depth,
                            }
                        )
                        continue
                    if _cancelled():
                        cancelled = True
                        break
                    if not raw.get("success"):
                        item = dict(raw)
                        item["depth"] = depth
                        results.append(srv.apply_window(item, 0, max_length))
                        if raw.get("error_code") == "FETCH_TIMEOUT" and (
                            time.monotonic() >= deadline or "预算已耗尽" in str(raw.get("error", ""))
                        ):
                            deadline_exceeded = True
                            break
                        continue
                    html = raw.get("content", "")
                    if not budget.reserve(_payload_bytes(raw)):
                        budget_exceeded = True
                        break
                    content = html
                    if compress and not raw.get("format"):
                        if _cancelled():
                            cancelled = True
                            break
                        content = srv._compress_html_text(html) or html
                    item = dict(raw)
                    item["content"] = content
                    item["depth"] = depth
                    item["crawled_url"] = url
                    results.append(srv.apply_window(item, 0, max_length))

                    if depth >= max_depth or raw.get("format"):
                        continue
                    base = raw.get("effective_url") or url
                    for link in srv.extract_links(
                        html,
                        base,
                        same_domain=same_domain,
                        path_include=path_include,
                        path_exclude=path_exclude,
                        max_links=max(max_pages * 5, 100),
                    ):
                        link_key = srv.normalize_url(link["url"])
                        if link_key and link_key not in visited and link_key not in queued:
                            if len(next_frontier) >= queue_limit:
                                truncated = True
                                continue
                            queued.add(link_key)
                            next_frontier.append((link["url"], depth + 1))
                    if len(results) >= max_pages:
                        break
            finally:
                # 取消尚未被工作线程取走的任务；已在途任务受 deadline/cancel_event/预算长度约束。
                for pending in futures[processed:]:
                    pending.cancel()

            frontier = next_frontier
            if deadline_exceeded or budget_exceeded or cancelled:
                break
            if _cancelled():
                cancelled = True
                break

    succeeded = sum(1 for item in results if item.get("success"))
    out: dict[str, object] = {
        "success": succeeded > 0,
        "seed_url": seed_url,
        "mode": "site",
        "max_depth": max_depth,
        "max_pages": max_pages,
        "unique": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "truncated": bool(frontier) or truncated or deadline_exceeded or budget_exceeded,
        "results": results,
    }
    if deadline_exceeded:
        out["deadline_exceeded"] = True
    if budget_exceeded:
        out["truncated_by_budget"] = True
    if cancelled or _cancelled():
        out["cancelled"] = True
    if invalid:
        out["invalid"] = invalid
    if succeeded == 0:
        if cancelled or _cancelled():
            out["cancelled"] = True
        else:
            out["error"] = "递归抓取未取得任何页面"
            out["error_code"] = "CRAWL_FAILED"
    return out


def smart3w_crawl(
    urls: list[str] | None = None,
    mode: str = "get",
    compress: bool = True,
    timeout: int | None = None,
    max_length: int = 5000,
    concurrency: int = 3,
    respect_robots: bool = True,
    seed_url: str = "",
    max_depth: int | None = None,
    max_pages: int | None = None,
    same_domain: bool = True,
    path_include: str = "",
    path_exclude: str = "",
    run_async: bool = False,
) -> dict[str, object]:
    """Batch-fetch URL 列表，或从 seed_url 递归抓取站点（BFS，可选后台任务）。

    Args:
        urls: 显式 URL 列表（1-100 个）；与 seed_url 二选一
        mode: Fetch strategy — smart/get/fetch/stealthy
        compress: Whether to extract readable content (True) or raw HTML (False)
        timeout: Per-request timeout in seconds（省略时使用 WebUI 运行期设置）
        max_length: Maximum characters per result (0 = unlimited)
        concurrency: 并行工作线程数（1-8；显式列表模式控制批量并发，seed_url 递归模式控制每层并发）
        respect_robots: Whether to respect robots.txt (默认开启)
        seed_url: 递归抓取的种子 URL；提供时进入站点递归模式
        max_depth: 递归深度（1-5；seed_url 模式下显式 0 视为 1；省略时使用 WebUI 运行期设置）
        max_pages: 递归抓取最多页面数（1-500；省略时使用 WebUI 运行期设置）
        same_domain: 递归时是否只跟随同站（含子域名）链接
        path_include: 逗号分隔的路径包含模式，支持 * 通配符
        path_exclude: 逗号分隔的路径排除模式，支持 * 通配符
        run_async: 是否把递归抓取提交为后台任务（仅 seed_url 模式）

    Returns:
        dict: 显式列表模式返回 {success, requested, unique, duplicates_skipped,
               invalid?, succeeded, failed, mode, results: [...]}；
              递归模式返回 {success, seed_url, mode: site, unique, succeeded,
               failed, truncated, results: [...]}；
              每条结果在页面显式声明发布时间时带 published_at / published_at_source；
              run_async=true 时返回 {success, job_id, status}。
    """
    if timeout is None:
        timeout = get_runtime_setting("fetch_timeout", srv.DEFAULT_TIMEOUT)
    owner = current_owner()
    recursive_requested = max_depth is not None and max_depth > 0
    if max_depth is None:
        max_depth = get_runtime_setting("crawl_max_depth", 1)
    if max_pages is None:
        max_pages = get_runtime_setting("crawl_max_pages", 20)
    url_list = list(urls) if isinstance(urls, (list, tuple)) else []
    seed = seed_url.strip() if isinstance(seed_url, str) else ""
    if not srv._is_int(max_depth) or max_depth < 0 or max_depth > 5:
        return {"success": False, "error": "max_depth 必须是 0-5 的整数", "error_code": "INVALID_ARGUMENT"}
    if not srv._is_int(max_pages) or max_pages < 1 or max_pages > 500:
        return {"success": False, "error": "max_pages 必须是 1-500 的整数", "error_code": "INVALID_ARGUMENT"}
    # 省略 max_depth 时的运行期默认值只用于 seed_url 递归；显式 URL 列表仍按批量抓取处理。
    if not seed and recursive_requested:
        if len(url_list) == 1:
            seed = url_list[0].strip() if isinstance(url_list[0], str) else ""
            url_list = []
        elif url_list:
            return {
                "success": False,
                "error": "递归抓取请提供 seed_url，或只传一个 URL",
                "error_code": "INVALID_ARGUMENT",
            }

    if mode not in srv.FETCH_MODES:
        return {"success": False, "error": f"无效抓取模式: {mode}", "error_code": "INVALID_ARGUMENT"}
    if not srv._is_int(timeout) or timeout < 1 or timeout > 120:
        return {"success": False, "error": "timeout 必须是 1-120 的整数（秒）", "error_code": "INVALID_ARGUMENT"}
    if not srv._is_int(max_length) or max_length < 0 or max_length > 200000:
        return {"success": False, "error": "max_length 必须是 0-200000 的整数", "error_code": "INVALID_ARGUMENT"}
    if not srv._is_int(concurrency) or concurrency < 1 or concurrency > 8:
        return {"success": False, "error": "concurrency 必须是 1-8 的整数", "error_code": "INVALID_ARGUMENT"}
    for name, value in (
        ("compress", compress),
        ("respect_robots", respect_robots),
        ("same_domain", same_domain),
        ("run_async", run_async),
    ):
        bool_error = srv._bool_error(value, name)
        if bool_error:
            return {"success": False, "error": bool_error, "error_code": "INVALID_ARGUMENT"}

    if seed:
        if url_list:
            return {"success": False, "error": "seed_url 与 urls 不能同时使用", "error_code": "INVALID_ARGUMENT"}
        seed_error = srv._validate_http_url(seed)
        if seed_error:
            return {"success": False, "seed_url": seed, "error": seed_error, "error_code": "INVALID_ARGUMENT"}
        depth = 1 if max_depth == 0 else max_depth
        if run_async:
            try:
                job = srv._new_job()
            except srv.JobLimitError as exc:
                return {"success": False, "error": str(exc), "error_code": "JOB_LIMIT"}
            thread = threading.Thread(
                target=srv._run_job,
                args=(
                    job,
                    srv._crawl_site,
                    seed,
                    mode,
                    compress,
                    timeout,
                    max_length,
                    respect_robots,
                    depth,
                    max_pages,
                    same_domain,
                    path_include,
                    path_exclude,
                    job,
                    concurrency,
                    owner,
                ),
                daemon=True,
                name=f"smart3w-crawl-{job['job_id'][:8]}",
            )
            try:
                thread.start()
            except Exception as exc:
                with srv.JOBS_LOCK:
                    job["status"] = "failed"
                    job["error"] = f"后台任务启动失败: {exc}"
                    job["finished_at"] = time.time()
                    srv._persist_jobs_locked()
                return {
                    "success": False,
                    "job_id": job["job_id"],
                    "error": f"后台任务启动失败: {exc}",
                    "error_code": "INTERNAL_ERROR",
                }
            return {
                "success": True,
                "job_id": job["job_id"],
                "status": "queued",
                "seed_url": seed,
                "message": "任务已提交，请用 smart3w_job 查询进度和结果",
            }
        return srv._crawl_site(
            seed,
            mode,
            compress,
            timeout,
            max_length,
            respect_robots,
            depth,
            max_pages,
            same_domain,
            path_include,
            path_exclude,
            None,
            concurrency,
            owner,
        )

    if not url_list or len(url_list) > 100:
        return {
            "success": False,
            "error": "urls 必须是 1-100 个 URL，或提供 seed_url",
            "error_code": "INVALID_ARGUMENT",
        }

    invalid: list[str] = []
    valid: list[str] = []
    unique: list[str] = []
    seen: set[str] = set()
    for raw_url in url_list:
        if not isinstance(raw_url, str):
            invalid.append(repr(raw_url))
            continue
        url = raw_url.strip()
        if srv._validate_http_url(url):
            invalid.append(raw_url)
            continue
        valid.append(url)
        key = srv.normalize_url(url)
        if key in seen:
            continue
        seen.add(key)
        unique.append(url)

    base = {
        "requested": len(url_list),
        "unique": len(unique),
        "duplicates_skipped": max(0, len(valid) - len(unique)),
        "invalid_count": len(invalid),
        "mode": mode,
    }
    if invalid:
        base["invalid"] = invalid
    if not unique:
        return {
            **base,
            "success": False,
            "succeeded": 0,
            "failed": 0,
            "results": [],
            "error": "没有可抓取的合法 URL",
            "error_code": "INVALID_ARGUMENT",
        }

    deadline = srv.request_deadline(
        get_runtime_setting("request_budget_seconds", srv.MAX_REQUEST_BUDGET_SECONDS)
    )
    budget = srv.ByteBudget(srv.MAX_FETCH_OUTPUT_BYTES)
    state = {"budget_exceeded": False}

    def _crawl_one(url: str) -> dict:
        if state["budget_exceeded"] or time.monotonic() >= deadline:
            return {
                "success": False,
                "url": url,
                "mode": mode,
                "error": "请求预算已耗尽，未执行抓取",
                "error_code": "FETCH_TIMEOUT",
            }
        result: dict = {}
        page_cap = max_length if max_length > 0 else srv.MAX_FETCH_OUTPUT_BYTES
        for attempt in range(3):
            try:
                left = max(1, int(deadline - time.monotonic()) or 1)
                result = srv._run_fetch_file(
                    url,
                    mode,
                    compress,
                    min(timeout, left),
                    max_length=page_cap,
                    start_index=0,
                    use_cache=True,
                    respect_robots=respect_robots,
                    deadline=deadline,
                    owner=owner,
                )
            except Exception as exc:  # 单个 URL 的意外错误不应中断整批
                result = {
                    "success": False,
                    "url": url,
                    "mode": mode,
                    "error": str(exc),
                    "error_code": "INTERNAL_ERROR",
                }
            if result.get("success") or not srv.is_rate_limited(result.get("error", "")):
                break
            time.sleep(1 + attempt)
        if result.get("success") and not budget.reserve(_payload_bytes(result)):
            state["budget_exceeded"] = True
            return {
                "success": False,
                "url": url,
                "mode": mode,
                "error": "请求总输出超过预算，已停止剩余抓取",
                "error_code": "BUDGET_EXHAUSTED",
            }
        return result

    results_by_index: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        future_map = {pool.submit(_crawl_one, url): idx for idx, url in enumerate(unique)}
        for future in as_completed(future_map):
            idx = future_map[future]
            try:
                results_by_index[idx] = future.result()
            except Exception as exc:
                results_by_index[idx] = {
                    "success": False,
                    "url": unique[idx],
                    "mode": mode,
                    "error": str(exc),
                    "error_code": "INTERNAL_ERROR",
                }

    results = [srv.apply_window(results_by_index[idx], 0, max_length) for idx in range(len(unique))]
    succeeded = sum(1 for result in results if result.get("success"))
    out = {
        **base,
        "success": succeeded > 0,
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "results": results,
    }
    if state["budget_exceeded"]:
        out["truncated_by_budget"] = True
    if succeeded == 0:
        out["error"] = "所有 URL 抓取失败"
        out["error_code"] = "CRAWL_FAILED"
    return out
