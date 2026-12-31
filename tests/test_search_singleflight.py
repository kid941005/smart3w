"""smart3w_search 冷缓存未命中按 cache_key 单飞（single-flight）的并发回归测试。"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402
import smart3w_budget  # noqa: E402
import smart3w_mcp_tools.search as search_mod  # noqa: E402
from smart3w_fetch_utils import TTLCache  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_search_cache(monkeypatch):
    """每个用例使用独立搜索缓存，并清空在途单飞表，避免跨用例串扰。"""
    monkeypatch.setattr(mcp_server, "SEARCH_CACHE", TTLCache(ttl=300, max_size=64))
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()
    yield
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()


def _payload(query: str, rows: list[dict] | None = None) -> dict:
    results = rows if rows is not None else [{"title": "t", "url": "https://example.com/a", "snippet": "s"}]
    return {
        "success": True,
        "query": query,
        "results": results,
        "result_count": len(results),
    }


def _find_flight(query: str, *, waiters: int, timeout: float = 5.0) -> tuple[object, object]:
    """按 query 找到在途 flight，并等待已登记的跟随者达到 waiters。

    cache_key 的第一个元素就是清洗后的 query。用真实登记计数做同步点，
    不依赖 sleep 猜测其它线程是否已经加入同一在途请求。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with search_mod._SEARCH_FLIGHT_LOCK:
            for key, flight in search_mod._SEARCH_FLIGHTS.items():
                if key[0] == query and flight.waiters >= waiters:
                    return key, flight
        time.sleep(0.005)
    with search_mod._SEARCH_FLIGHT_LOCK:
        state = {key[0]: flight.waiters for key, flight in search_mod._SEARCH_FLIGHTS.items()}
    raise AssertionError(f"flight for {query!r} did not reach {waiters} waiters: {state!r}")


def _start_threads(targets: list) -> list[threading.Thread]:
    threads = [threading.Thread(target=target, daemon=True) for target in targets]
    for thread in threads:
        thread.start()
    return threads


def _join_threads(threads: list[threading.Thread], timeout: float = 5.0) -> None:
    for thread in threads:
        thread.join(timeout)
    assert not any(thread.is_alive() for thread in threads), "caller threads did not finish"


def test_concurrent_cold_misses_coalesce_to_one_upstream_and_cache(monkeypatch):
    query = "sf-coalesce-success"
    started = threading.Event()
    release = threading.Event()
    calls: list[object] = []
    payload = _payload(query)

    def fake_search(*args, **kwargs):
        calls.append((args, kwargs))
        started.set()
        assert release.wait(5)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    caller_count = 6
    results: list[dict | None] = [None] * caller_count
    errors: list[BaseException | None] = [None] * caller_count

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001 - 记录后在测试中断言
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5), "leader did not start upstream search"
    followers = _start_threads([lambda i=i: call(i) for i in range(1, caller_count)])
    _find_flight(query, waiters=caller_count - 1)
    release.set()
    _join_threads([leader, *followers])

    assert errors == [None] * caller_count
    assert len(calls) == 1
    assert all(result is not None and result["success"] is True for result in results)
    assert all(result is not None and result["results"][0]["title"] == "t" for result in results)
    assert all(result is not None and "cached" not in result for result in results)
    assert search_mod._SEARCH_FLIGHTS == {}

    # 成功后结果已进缓存：后续请求直接命中，不再调用上游。
    hit = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert hit["cached"] is True
    assert len(calls) == 1

    # 各调用方拿到的是独立对象，篡改一个结果不影响兄弟结果或缓存。
    assert len({id(result["results"]) for result in results if result is not None}) == caller_count
    assert len({id(result["results"][0]) for result in results if result is not None}) == caller_count
    results[0]["results"][0]["title"] = "mutated"
    assert results[1]["results"][0]["title"] == "t"
    assert hit["results"][0]["title"] == "t"
    again = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert again["results"][0]["title"] == "t"


def test_upstream_failure_shared_not_cached_and_retry_works(monkeypatch):
    query = "sf-failure-retry"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            raise RuntimeError("boom")
        return _payload(query)

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    follower_count = 3
    results: list[dict | None] = [None] * (follower_count + 1)
    errors: list[BaseException | None] = [None] * (follower_count + 1)

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in range(1, follower_count + 1)])
    _find_flight(query, waiters=follower_count)
    release.set()
    _join_threads([leader, *followers])

    assert errors == [None] * (follower_count + 1)
    assert len(calls) == 1
    for result in results:
        assert result is not None
        assert result["success"] is False
        assert result["error_code"] == "SEARCH_FAILED"
        assert "boom" in result["error"]
    assert search_mod._SEARCH_FLIGHTS == {}

    # 失败不写缓存：下一次调用真正重试并成功。
    retry = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert retry["success"] is True
    assert "cached" not in retry
    assert len(calls) == 2
    hit = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert hit["cached"] is True
    assert len(calls) == 2


def test_non_dict_upstream_result_shared_as_failure_and_not_cached(monkeypatch):
    query = "sf-non-dict-result"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            return ["not", "a", "dict"]
        return _payload(query)

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    results: list[dict | None] = [None, None, None]
    errors: list[BaseException | None] = [None, None, None]

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in (1, 2)])
    _find_flight(query, waiters=2)
    release.set()
    _join_threads([leader, *followers])

    assert errors == [None, None, None]
    assert len(calls) == 1
    for result in results:
        assert result is not None
        assert result["success"] is False
        assert result["error_code"] == "SEARCH_FAILED"
        assert "非对象 JSON" in result["error"]
    assert search_mod._SEARCH_FLIGHTS == {}

    retry = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert retry["success"] is True
    assert len(calls) == 2


def test_low_confidence_coalesces_but_never_enters_cache(monkeypatch):
    query = "sf-low-confidence"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []
    payload = {
        "success": True,
        "query": query,
        "fusion": {"low_confidence": True},
        "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}],
        "result_count": 1,
    }

    def fake_search(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    results: list[dict | None] = [None, None, None, None]
    errors: list[BaseException | None] = [None, None, None, None]

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in (1, 2, 3)])
    _find_flight(query, waiters=3)
    release.set()
    _join_threads([leader, *followers])

    assert errors == [None, None, None, None]
    assert len(calls) == 1
    assert all(result is not None and result["success"] is True for result in results)
    assert all(result["fusion"]["low_confidence"] is True for result in results if result is not None)
    assert search_mod._SEARCH_FLIGHTS == {}

    # 低置信度结果不缓存：下一调用重新走上游，且不作为 cached 命中返回。
    again = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert again["success"] is True
    assert "cached" not in again
    assert len(calls) == 2


def test_base_exception_still_wakes_followers_and_cleans_flight(monkeypatch):
    class _UpstreamAbort(BaseException):
        pass

    query = "sf-base-exception"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            raise _UpstreamAbort("abort")
        return _payload(query)

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    results: list[dict | None] = [None, None, None]
    errors: list[BaseException | None] = [None, None, None]

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in (1, 2)])
    _find_flight(query, waiters=2)
    release.set()
    _join_threads([leader, *followers])

    # 非 Exception 的 BaseException 穿透 leader，但 finally 必须先唤醒并清理在途项。
    assert isinstance(errors[0], _UpstreamAbort)
    assert errors[1:] == [None, None]
    assert len(calls) == 1
    for result in results[1:]:
        assert result is not None
        assert result["success"] is False
        assert result["error_code"] == "SEARCH_FAILED"
        assert "中断" in result["error"]
    assert search_mod._SEARCH_FLIGHTS == {}

    retry = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert retry["success"] is True
    assert len(calls) == 2


def test_cache_write_exception_propagates_to_leader_and_releases_waiters(monkeypatch):
    query = "sf-cache-put-failure"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return _payload(query)

    def broken_put(*args, **kwargs):
        raise RuntimeError("cache write boom")

    real_put = mcp_server.SEARCH_CACHE.put
    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    monkeypatch.setattr(mcp_server.SEARCH_CACHE, "put", broken_put)
    results: list[dict | None] = [None, None, None]
    errors: list[BaseException | None] = [None, None, None]

    def call(index: int) -> None:
        try:
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in (1, 2)])
    _find_flight(query, waiters=2)
    release.set()
    _join_threads([leader, *followers])

    # 保留原行为：leader 收到缓存写入异常；跟随者收到共享失败结果而非挂起。
    assert isinstance(errors[0], RuntimeError)
    assert "cache write boom" in str(errors[0])
    assert errors[1:] == [None, None]
    assert len(calls) == 1
    assert results[0] is None
    for result in results[1:]:
        assert result is not None
        assert result["success"] is False
        assert result["error_code"] == "SEARCH_FAILED"
        assert "cache write boom" in result["error"]
    assert search_mod._SEARCH_FLIGHTS == {}

    # 缓存写入恢复后，后续调用重新请求上游并正常写入缓存。
    monkeypatch.setattr(mcp_server.SEARCH_CACHE, "put", real_put)
    retry = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert retry["success"] is True
    assert len(calls) == 2
    hit = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert hit["cached"] is True
    assert len(calls) == 2


def test_deadline_failure_returns_search_failed_without_upstream(monkeypatch):
    query = "sf-deadline-failure"
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        return _payload(query)

    def broken_deadline(*args, **kwargs):
        raise RuntimeError("deadline boom")

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    monkeypatch.setattr(mcp_server, "request_deadline", broken_deadline)
    result = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert result["success"] is False
    assert result["error_code"] == "SEARCH_FAILED"
    assert "deadline boom" in result["error"]
    assert calls == []
    assert search_mod._SEARCH_FLIGHTS == {}


def test_different_cache_keys_run_in_parallel(monkeypatch):
    started_a = threading.Event()
    release_a = threading.Event()
    done_b = threading.Event()
    calls: list[str] = []
    payload_a = _payload("sf-parallel-a")
    payload_b = _payload("sf-parallel-b")

    def fake_search(query, *args, **kwargs):
        calls.append(query)
        if query == "sf-parallel-a":
            started_a.set()
            assert release_a.wait(5)
            return payload_a
        done_b.set()
        return payload_b

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def call(query: str) -> None:
        try:
            results[query] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread_a = threading.Thread(target=call, args=("sf-parallel-a",), daemon=True)
    thread_a.start()
    assert started_a.wait(5)
    _find_flight("sf-parallel-a", waiters=0)

    thread_b = threading.Thread(target=call, args=("sf-parallel-b",), daemon=True)
    thread_b.start()
    # A 仍被上游阻塞时，不同 cache_key 的 B 必须能独立完成。
    assert done_b.wait(5), "different cache_key was serialized behind the in-flight leader"
    thread_b.join(5)
    assert not thread_b.is_alive()
    assert thread_a.is_alive()
    assert "sf-parallel-b" in results and results["sf-parallel-b"]["query"] == "sf-parallel-b"
    assert "sf-parallel-a" not in results

    release_a.set()
    thread_a.join(5)
    assert not thread_a.is_alive()
    assert errors == []
    assert results["sf-parallel-a"]["query"] == "sf-parallel-a"
    assert len(calls) == 2
    assert len(set(calls)) == 2
    assert search_mod._SEARCH_FLIGHTS == {}


def test_coalesced_callers_get_isolated_read_top_enrichment(monkeypatch):
    query = "sf-read-top-isolation"
    rows = [
        {"title": "one", "url": "https://example.com/one", "snippet": "s1"},
        {"title": "two", "url": "https://example.com/two", "snippet": "s2"},
    ]
    payload = _payload(query, rows)
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_search(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return payload

    fetched: list[tuple[str, int]] = []
    fetch_lock = threading.Lock()

    def fake_fetch(url, *args, **kwargs):
        max_chars = args[3] if len(args) > 3 else 0
        with fetch_lock:
            fetched.append((url, max_chars))
        full = f"body-for-{url.rsplit('/', 1)[-1]}"
        content = full[:max_chars] if max_chars else full
        return {
            "success": True,
            "content": content,
            "truncated": bool(max_chars and len(full) > max_chars),
            "total_length": len(full),
        }

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    monkeypatch.setattr(mcp_server, "_run_fetch_file", fake_fetch)
    # 三者共享同一 cache_key（want_content 均为 True），但 read_top/content_max_chars 不同。
    specs = [(1, 3), (2, 4), (2, 0)]
    results: list[dict | None] = [None, None, None]
    errors: list[BaseException | None] = [None, None, None]

    def call(index: int) -> None:
        read_top, max_chars = specs[index]
        try:
            results[index] = mcp_server.smart3w_search(query, 2, read_top=read_top, content_max_chars=max_chars, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    leader = threading.Thread(target=call, args=(0,), daemon=True)
    leader.start()
    assert started.wait(5)
    followers = _start_threads([lambda i=i: call(i) for i in (1, 2)])
    _find_flight(query, waiters=2)
    release.set()
    _join_threads([leader, *followers])

    assert errors == [None, None, None]
    assert len(calls) == 1
    r0, r1, r2 = results
    assert r0 is not None and r1 is not None and r2 is not None

    assert r0["read_top"] == 1 and r0["read_succeeded"] == 1 and r0["read_failed"] == 0
    assert r0["results"][0]["content"] == "bod"
    assert r0["results"][0]["content_truncated"] is True
    assert r0["results"][0]["content_total_length"] == len("body-for-one")
    assert "content" not in r0["results"][1]

    assert r1["read_top"] == 2 and r1["read_succeeded"] == 2 and r1["read_failed"] == 0
    assert [row["content"] for row in r1["results"]] == ["body", "body"]
    assert all(row["content_truncated"] is True for row in r1["results"])

    assert r2["read_top"] == 2 and r2["read_succeeded"] == 2 and r2["read_reused"] == 0
    assert [row["content"] for row in r2["results"]] == ["body-for-one", "body-for-two"]
    assert all(row["content_truncated"] is False for row in r2["results"])

    # 每个调用方的 results 列表与行 dict 都是独立对象。
    assert len({id(r["results"]) for r in (r0, r1, r2)}) == 3
    assert len({id(r["results"][0]) for r in (r0, r1, r2)}) == 3
    r0["results"][0]["content"] = "tampered-leader"
    assert r1["results"][0]["content"] == "body"
    assert r2["results"][0]["content"] == "body-for-one"

    # 缓存里保存的是未注入正文的基础结果，leader 的 read_top 补充没有污染缓存。
    # need_content=True + read_top=0 与 read_top>0 共享 want_content 缓存键，但不做正文注入。
    hit_plain = mcp_server.smart3w_search(query, 2, need_content=True, response_mode="full")
    assert hit_plain["cached"] is True
    assert all("content" not in row for row in hit_plain["results"])
    assert len(calls) == 1

    # 缓存命中按本次调用的 read_top/content_max_chars 独立补充，且不反向写入缓存。
    hit_two = mcp_server.smart3w_search(query, 2, read_top=2, content_max_chars=5, response_mode="full")
    assert hit_two["cached"] is True
    assert [row["content"] for row in hit_two["results"]] == ["body-", "body-"]
    hit_two["results"][0]["content"] = "tampered-cache"
    hit_two_again = mcp_server.smart3w_search(query, 2, read_top=2, content_max_chars=5, response_mode="full")
    assert [row["content"] for row in hit_two_again["results"]] == ["body-", "body-"]
    hit_plain_again = mcp_server.smart3w_search(query, 2, need_content=True, response_mode="full")
    assert hit_plain_again["cached"] is True
    assert all("content" not in row for row in hit_plain_again["results"])
    assert len(calls) == 1


def test_cache_hit_bypasses_flight_and_returns_isolated_copies(monkeypatch):
    query = "sf-cache-hit-bypass"
    calls: list[int] = []
    payload = _payload(query)

    def fake_search(*args, **kwargs):
        calls.append(1)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    first = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert first["success"] is True
    assert "cached" not in first
    assert len(calls) == 1

    caller_count = 5
    barrier = threading.Barrier(caller_count)
    results: list[dict | None] = [None] * caller_count
    errors: list[BaseException | None] = [None] * caller_count

    def call(index: int) -> None:
        try:
            barrier.wait(timeout=5)
            results[index] = mcp_server.smart3w_search(query, 3, response_mode="full")
        except BaseException as exc:  # noqa: BLE001
            errors[index] = exc

    _join_threads(_start_threads([lambda i=i: call(i) for i in range(caller_count)]))

    assert errors == [None] * caller_count
    assert len(calls) == 1
    assert all(result is not None and result["cached"] is True for result in results)
    assert all(result is not None and result["results"][0]["title"] == "t" for result in results)
    assert search_mod._SEARCH_FLIGHTS == {}
    assert len({id(result["results"]) for result in results if result is not None}) == caller_count
    assert len({id(result["results"][0]) for result in results if result is not None}) == caller_count
    results[0]["results"][0]["title"] = "mutated"
    assert results[1]["results"][0]["title"] == "t"
    assert mcp_server.smart3w_search(query, 3, response_mode="full")["results"][0]["title"] == "t"


def test_late_follower_rechecks_cache_after_leader_populated_it(monkeypatch):
    query = "sf-late-cache-recheck"
    calls: list[int] = []
    payload = _payload(query)

    def fake_search(*args, **kwargs):
        calls.append(1)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    cache = mcp_server.SEARCH_CACHE
    real_get = cache.get_with_age
    follower_checked = threading.Event()
    allow_follower = threading.Event()
    follower_name = "late-flight-follower"

    def gated_get(key):
        # follower 在 leader 写缓存之前取得 miss 结果，然后停在锁外；
        # leader 完成后放行，follower 必须靠锁内复查缓存而不是重新打上游。
        entry = real_get(key)
        if threading.current_thread().name == follower_name:
            follower_checked.set()
            assert allow_follower.wait(5)
        return entry

    monkeypatch.setattr(cache, "get_with_age", gated_get)
    follower_results: list[dict] = []
    follower_errors: list[BaseException] = []

    def follower() -> None:
        try:
            follower_results.append(mcp_server.smart3w_search(query, 3, response_mode="full"))
        except BaseException as exc:  # noqa: BLE001
            follower_errors.append(exc)

    thread = threading.Thread(target=follower, name=follower_name, daemon=True)
    thread.start()
    assert follower_checked.wait(5), "late follower did not reach initial cache check"

    leader_result = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert leader_result["success"] is True
    assert "cached" not in leader_result
    assert len(calls) == 1

    allow_follower.set()
    thread.join(5)
    assert not thread.is_alive(), "late follower did not finish after leader populated cache"
    assert follower_errors == []
    assert len(follower_results) == 1
    late_result = follower_results[0]
    assert late_result["cached"] is True
    assert late_result["success"] is True
    assert late_result["results"][0]["title"] == "t"
    # 关键：follower 复用 leader 已写入的缓存，上游仍只调用一次。
    assert len(calls) == 1
    assert search_mod._SEARCH_FLIGHTS == {}


def test_follower_waits_only_until_its_own_deadline(monkeypatch):
    query = "sf-follower-timeout"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []
    payload = _payload(query)

    def fake_search(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)

    def run_with_deadline(output: list, deadline_seconds: float | None = None) -> None:
        token = None
        if deadline_seconds is not None:
            token = smart3w_budget.set_deadline(deadline_seconds)
        try:
            output.append(mcp_server.smart3w_search(query, 3, response_mode="full"))
        except BaseException as exc:  # noqa: BLE001
            output.append(exc)
        finally:
            if token is not None:
                smart3w_budget.reset_deadline(token)

    leader_output: list = []
    leader = threading.Thread(target=run_with_deadline, args=(leader_output,), daemon=True)
    leader.start()
    assert started.wait(5)

    follower_output: list = []
    follower = threading.Thread(target=run_with_deadline, args=(follower_output, 0.08), daemon=True)
    follower.start()
    _find_flight(query, waiters=1)
    follower.join(3)
    assert not follower.is_alive(), "follower waited past its own request deadline"
    assert len(follower_output) == 1
    timed_out = follower_output[0]
    assert isinstance(timed_out, dict)
    assert timed_out["success"] is False
    assert timed_out["error_code"] == "SEARCH_FAILED"
    assert "超时" in timed_out["error"]
    assert len(calls) == 1
    assert leader.is_alive(), "leader must remain blocked while follower gives up waiting"

    release.set()
    leader.join(5)
    assert not leader.is_alive()
    assert len(leader_output) == 1
    assert isinstance(leader_output[0], dict)
    assert leader_output[0]["success"] is True
    assert len(calls) == 1
    # leader 随后完成并写缓存，flight 表保持干净。
    assert search_mod._SEARCH_FLIGHTS == {}
    hit = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert hit["cached"] is True
    assert len(calls) == 1


def test_only_boolean_true_low_confidence_skips_cache(monkeypatch):
    query = "sf-low-confidence-non-boolean"
    calls: list[int] = []
    payload = {
        "success": True,
        "query": query,
        "fusion": {"low_confidence": "yes"},
        "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}],
        "result_count": 1,
    }

    def fake_search(*args, **kwargs):
        calls.append(1)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    first = mcp_server.smart3w_search(query, 3, response_mode="full")
    second = mcp_server.smart3w_search(query, 3, response_mode="full")
    assert first["success"] is True
    assert second["success"] is True
    assert second.get("cached") is True
    assert len(calls) == 1
