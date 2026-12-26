"""seed_url 递归抓取：按层有界并行、顺序、失败隔离与取消回归测试。"""

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402


def _patch_crawl_env(monkeypatch):
    monkeypatch.setattr(mcp_server, "_validate_http_url", lambda url: None)
    monkeypatch.setattr(mcp_server, "_compress_html_text", lambda html: html)
    monkeypatch.setattr(mcp_server, "MAX_CRAWL_SECONDS", 10)


def _links(*names):
    return {"success": True, "content": "".join(f'<a href="/{n}">{n}</a>' for n in names)}


def test_crawl_site_parallel_wave_is_bounded_and_preserves_order(monkeypatch):
    _patch_crawl_env(monkeypatch)
    lock = threading.Lock()
    reached = threading.Event()
    state = {"active": 0, "max_active": 0}
    children = [f"p{i}" for i in range(1, 7)]

    def fake_fetch(url, *args, **kwargs):
        if url == "https://example.com/":
            return _links(*children)
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            if state["active"] >= 3:
                reached.set()
        if not reached.wait(2.0):
            raise AssertionError("子页面未并行执行到 3 个")
        with lock:
            state["active"] -= 1
        return {"success": True, "content": url, "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    result = mcp_server.smart3w_crawl(
        seed_url="https://example.com/", max_depth=1, max_pages=10, compress=False, concurrency=3
    )

    assert result["success"] is True
    assert result["succeeded"] == 7
    assert result["truncated"] is False
    assert state["max_active"] == 3
    assert [item["crawled_url"] for item in result["results"]] == [
        "https://example.com/",
        *[f"https://example.com/{name}" for name in children],
    ]


def test_crawl_site_max_pages_limits_wave_and_marks_truncated(monkeypatch):
    _patch_crawl_env(monkeypatch)
    children = [f"p{i}" for i in range(1, 7)]

    def fake_fetch(url, *args, **kwargs):
        if url == "https://example.com/":
            return _links(*children)
        return {"success": True, "content": url, "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    result = mcp_server.smart3w_crawl(
        seed_url="https://example.com/", max_depth=1, max_pages=3, compress=False, concurrency=3
    )

    assert result["unique"] == 3
    assert result["truncated"] is True
    assert [item["crawled_url"] for item in result["results"]] == [
        "https://example.com/",
        "https://example.com/p1",
        "https://example.com/p2",
    ]


def test_crawl_site_failure_isolated_and_bfs_depths(monkeypatch):
    _patch_crawl_env(monkeypatch)

    def fake_fetch(url, *args, **kwargs):
        if url == "https://example.com/":
            return _links("p1", "p2")
        if url.endswith("/p1"):
            return {"success": False, "url": url, "error": "boom", "error_code": "FETCH_FAILED"}
        if url.endswith("/p2"):
            return {"success": True, "content": '<a href="/deep">deep</a>', "effective_url": url}
        return {"success": True, "content": "deep", "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    result = mcp_server.smart3w_crawl(
        seed_url="https://example.com/", max_depth=2, max_pages=10, compress=False, concurrency=2
    )

    assert result["success"] is True
    assert result["unique"] == 4
    assert result["succeeded"] == 3
    assert result["failed"] == 1
    assert result["truncated"] is False
    assert [
        (item.get("crawled_url") or item.get("url"), item["depth"])
        for item in result["results"]
    ] == [
        ("https://example.com/", 0),
        ("https://example.com/p1", 1),
        ("https://example.com/p2", 1),
        ("https://example.com/deep", 2),
    ]


def test_crawl_site_cancel_stops_result_collection(monkeypatch):
    _patch_crawl_env(monkeypatch)
    cancel_event = threading.Event()
    lock = threading.Lock()
    reached = threading.Event()
    state = {"active": 0}

    def fake_fetch(url, *args, **kwargs):
        if url == "https://example.com/":
            return _links("p1", "p2", "p3")
        with lock:
            state["active"] += 1
            if state["active"] >= 3:
                reached.set()
        if not reached.wait(2.0):
            raise AssertionError("取消测试的子页面未并行执行")
        if url.endswith("/p1"):
            cancel_event.set()
        return {"success": True, "content": url, "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    result = mcp_server._crawl_site(
        "https://example.com/",
        "get",
        False,
        5,
        0,
        True,
        1,
        10,
        True,
        "",
        "",
        {"cancel_event": cancel_event},
        3,
    )

    assert result.get("cancelled") is True
    assert [item["crawled_url"] for item in result["results"]] == ["https://example.com/"]


def test_crawl_site_handles_fetch_cancelled_error(monkeypatch):
    _patch_crawl_env(monkeypatch)
    reached = threading.Event()
    lock = threading.Lock()
    state = {"active": 0}

    def fake_fetch(url, *args, **kwargs):
        if url == "https://example.com/":
            return _links("p1", "p2", "p3")
        with lock:
            state["active"] += 1
            if state["active"] >= 3:
                reached.set()
        if not reached.wait(2.0):
            raise AssertionError("取消测试的子页面未并行执行")
        if url.endswith("/p1"):
            raise mcp_server.FetchCancelledError("任务已取消")
        return {"success": True, "content": url, "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    result = mcp_server.smart3w_crawl(
        seed_url="https://example.com/", max_depth=1, max_pages=10, compress=False, concurrency=3
    )

    assert result.get("cancelled") is True
    assert result["unique"] == 1
    assert result["succeeded"] == 1


def test_crawl_site_budget_exhaustion_cancels_queued_wave(monkeypatch):
    """预算耗尽提前退出时，未启动的同层排队任务不应继续抓取。"""
    _patch_crawl_env(monkeypatch)
    monkeypatch.setattr(mcp_server, "MAX_FETCH_OUTPUT_BYTES", 1000)
    workers = 3
    children = [f"p{i}" for i in range(1, 21)]
    cond = threading.Condition()
    release = threading.Event()
    calls = []
    active_children = 0

    def fake_fetch(url, *args, **kwargs):
        nonlocal active_children
        if url == "https://example.com/":
            return _links(*children)
        with cond:
            calls.append(url)
            active_children += 1
            cond.notify_all()
            if url.endswith("/p1"):
                cond.wait_for(lambda: active_children >= workers, timeout=2.0)
        if url.endswith("/p1"):
            return {"success": True, "content": "x" * 2000, "effective_url": url}
        release.wait(0.2)
        return {"success": True, "content": url, "effective_url": url}

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    try:
        result = mcp_server._crawl_site(
            "https://example.com/",
            "get",
            False,
            5,
            0,
            True,
            1,
            30,
            True,
            "",
            "",
            None,
            workers,
        )
    finally:
        release.set()

    assert result["truncated"] is True
    assert result.get("truncated_by_budget") is True
    assert [item["crawled_url"] for item in result["results"]] == ["https://example.com/"]
    # 一个已取走的结果 + 至多 workers 个在途/刚被工作线程取走的子任务；其余排队 future 已取消。
    assert len(calls) <= workers + 1
