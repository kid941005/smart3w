"""RobotsChecker 同 origin 冷加载 single-flight 的确定性并发回归测试。"""

import sys
import threading
import time
import urllib.robotparser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_fetch_utils import RobotsChecker  # noqa: E402


def _parser(*, disallow: str = "/private") -> urllib.robotparser.RobotFileParser:
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(["User-agent: *", f"Disallow: {disallow}"])
    return rp


def _start_callers(checker: RobotsChecker, urls: list[str]):
    results: list[bool | None] = [None] * len(urls)
    errors: list[BaseException | None] = [None] * len(urls)

    def call(index: int, url: str) -> None:
        try:
            results[index] = checker.allows(url)
        except BaseException as exc:  # noqa: BLE001 - 记录后在测试中断言
            errors[index] = exc

    threads = [
        threading.Thread(target=call, args=(index, url), daemon=True)
        for index, url in enumerate(urls)
    ]
    for thread in threads:
        thread.start()
    return threads, results, errors


def _join_callers(threads: list[threading.Thread], timeout: float = 5.0) -> None:
    for thread in threads:
        thread.join(timeout)
    assert not any(thread.is_alive() for thread in threads), "caller threads did not finish"


def _wait_for_waiters(checker: RobotsChecker, key: tuple[str, str], count: int, timeout: float = 5.0) -> None:
    """通过条件变量确定性等待 count 个调用方加入同一 origin 的在途加载（不靠 sleep）。"""
    with checker._cond:
        joined = checker._cond.wait_for(
            lambda: key in checker._inflight and checker._inflight[key].waiters >= count,
            timeout=timeout,
        )
    assert joined, f"waiters did not join in-flight load for {key}: {checker._inflight.get(key)}"


def test_concurrent_cold_load_same_origin_invokes_loader_once(monkeypatch):
    checker = RobotsChecker(ttl=1000)
    rp = _parser()
    release = threading.Event()
    started = threading.Event()
    calls: list[tuple[str, str]] = []

    def fake_load(scheme: str, origin: str):
        calls.append((scheme, origin))
        started.set()
        release.wait(5)
        return rp

    monkeypatch.setattr(checker, "_load", fake_load)
    urls = [
        "https://example.com/public",
        "https://example.com/private/secret",
        "https://example.com/ok",
        "https://example.com/private/a",
        "https://example.com/private/b",
        "https://example.com/another",
    ]
    expected = [rp.can_fetch(checker.user_agent, url) for url in urls]
    assert True in expected and False in expected

    threads, results, errors = _start_callers(checker, urls)
    try:
        assert started.wait(5.0), "loader was not invoked"
        _wait_for_waiters(checker, ("https", "example.com"), len(urls) - 1)
    finally:
        release.set()
        _join_callers(threads)

    assert calls == [("https", "example.com")]
    assert errors == [None] * len(urls)
    assert results == expected
    assert checker._inflight == {}
    # 解析结果进入按 origin 的缓存：后续调用不再触发加载
    assert checker._cache[("https", "example.com")][1] is rp
    assert checker.allows("https://example.com/private/after") is False
    assert calls == [("https", "example.com")]


def test_concurrent_load_exception_shared_then_retried(monkeypatch):
    checker = RobotsChecker(ttl=1000)
    rp = _parser()
    release = threading.Event()
    started = threading.Event()
    calls: list[tuple[str, str]] = []

    def fake_load(scheme: str, origin: str):
        calls.append((scheme, origin))
        if len(calls) == 1:
            started.set()
            release.wait(5)
            raise RuntimeError("robots boom")
        return rp

    monkeypatch.setattr(checker, "_load", fake_load)
    urls = [f"https://example.com/page-{index}" for index in range(6)]

    threads, results, errors = _start_callers(checker, urls)
    try:
        assert started.wait(5.0), "loader was not invoked"
        _wait_for_waiters(checker, ("https", "example.com"), len(urls) - 1)
    finally:
        release.set()
        _join_callers(threads)

    assert calls == [("https", "example.com")]
    assert results == [None] * len(urls)
    assert all(isinstance(exc, RuntimeError) and exc.args == ("robots boom",) for exc in errors)
    assert checker._inflight == {}
    # 异常不缓存：后续调用会重新加载并按 robots 规则生效
    assert checker.allows("https://example.com/private/after") is False
    assert len(calls) == 2
    # 成功结果随后按正常 TTL 缓存
    assert checker.allows("https://example.com/public") is True
    assert len(calls) == 2


def test_concurrent_unavailable_robots_allows_then_retries_after_failure_ttl(monkeypatch):
    state = {"now": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: state["now"])
    checker = RobotsChecker(ttl=300)
    rp = _parser()
    release = threading.Event()
    started = threading.Event()
    calls: list[tuple[str, str]] = []

    def fake_load(scheme: str, origin: str):
        calls.append((scheme, origin))
        if len(calls) == 1:
            started.set()
            release.wait(5)
            return None  # 网络异常/超时在 _load 中的既有表现：返回 None 并放行
        return rp

    monkeypatch.setattr(checker, "_load", fake_load)
    urls = [
        "https://flaky.example/public-a",
        "https://flaky.example/private/b",
        "https://flaky.example/public-c",
        "https://flaky.example/private/d",
    ]

    threads, results, errors = _start_callers(checker, urls)
    try:
        assert started.wait(5.0), "loader was not invoked"
        _wait_for_waiters(checker, ("https", "flaky.example"), len(urls) - 1)
    finally:
        release.set()
        _join_callers(threads)

    assert errors == [None] * len(urls)
    assert results == [True] * len(urls)
    assert calls == [("https", "flaky.example")]
    assert checker.failure_ttl == 60
    # failure_ttl 内命中失败缓存，不重复加载，仍按既有语义放行
    state["now"] += checker.failure_ttl - 1.0
    assert checker.allows("https://flaky.example/private/x") is True
    assert len(calls) == 1
    # 超过 failure_ttl 后重新加载，恢复按 robots 规则拒绝
    state["now"] += 2.0
    assert checker.allows("https://flaky.example/private/x") is False
    assert len(calls) == 2
    assert checker.allows("https://flaky.example/public-x") is True
    assert len(calls) == 2


def test_concurrent_load_coalesces_even_when_cache_disabled(monkeypatch):
    checker = RobotsChecker(ttl=0)
    rp = _parser()
    release = threading.Event()
    started = threading.Event()
    calls: list[tuple[str, str]] = []

    def fake_load(scheme: str, origin: str):
        calls.append((scheme, origin))
        started.set()
        release.wait(5)
        return rp

    monkeypatch.setattr(checker, "_load", fake_load)
    urls = [
        "https://nocache.example/public",
        "https://nocache.example/private/a",
        "https://nocache.example/private/b",
        "https://nocache.example/public-2",
    ]
    expected = [rp.can_fetch(checker.user_agent, url) for url in urls]
    assert True in expected and False in expected

    threads, results, errors = _start_callers(checker, urls)
    try:
        assert started.wait(5.0), "loader was not invoked"
        _wait_for_waiters(checker, ("https", "nocache.example"), len(urls) - 1)
    finally:
        release.set()
        _join_callers(threads)

    assert calls == [("https", "nocache.example")]
    assert errors == [None] * len(urls)
    assert results == expected
    assert checker._cache == {}
    # ttl=0 不缓存：批次结束后的调用重新加载
    assert checker.allows("https://nocache.example/private/after") is False
    assert len(calls) == 2
    assert checker.allows("https://nocache.example/public-after") is True
    assert len(calls) == 3


def test_different_origins_load_in_parallel_with_single_flight_each(monkeypatch):
    checker = RobotsChecker(ttl=1000)
    rps = {
        "a.example": _parser(disallow="/a-private"),
        "b.example": _parser(disallow="/b-private"),
    }
    release = threading.Event()
    both_loading = threading.Barrier(2)
    calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_load(scheme: str, origin: str):
        with calls_lock:
            calls.append(origin)
        # 两个 origin 的加载必须同时在场；若实现用全局锁串行加载会在此超时失败
        both_loading.wait(timeout=5)
        release.wait(5)
        return rps[origin]

    monkeypatch.setattr(checker, "_load", fake_load)
    urls = [
        "https://a.example/public",
        "https://a.example/a-private/x",
        "https://a.example/a-private/y",
        "https://b.example/public",
        "https://b.example/b-private/x",
        "https://b.example/b-private/y",
    ]
    expected = [rps[url.split("//", 1)[1].split("/", 1)[0]].can_fetch(checker.user_agent, url) for url in urls]

    threads, results, errors = _start_callers(checker, urls)
    try:
        _wait_for_waiters(checker, ("https", "a.example"), 2)
        _wait_for_waiters(checker, ("https", "b.example"), 2)
    finally:
        release.set()
        _join_callers(threads)

    assert errors == [None] * len(urls)
    assert results == expected
    assert sorted(calls) == ["a.example", "b.example"]
    assert checker._inflight == {}


def test_reentrant_allows_for_same_origin_does_not_deadlock(monkeypatch):
    checker = RobotsChecker(ttl=1000)
    rp = _parser(disallow="/private")
    calls: list[str] = []
    nested_results: list[bool] = []

    def fake_load(scheme: str, origin: str):
        calls.append(origin)
        if len(calls) == 1:
            # 同一线程在 _load 内部重入同 origin：等待自身会死锁，必须独立加载
            nested_results.append(checker.allows("https://same.example/private/nested"))
        return rp

    monkeypatch.setattr(checker, "_load", fake_load)
    outcome: list[bool] = []
    worker = threading.Thread(target=lambda: outcome.append(checker.allows("https://same.example/ok")), daemon=True)
    worker.start()
    worker.join(5.0)
    assert not worker.is_alive(), "reentrant allows() deadlocked"
    assert outcome == [True]
    assert nested_results == [False]
    assert len(calls) == 2
    # 外层加载结束后正常写入缓存
    assert checker.allows("https://same.example/private/after") is False
    assert len(calls) == 2


def test_reentrant_allows_for_other_origin_does_not_deadlock(monkeypatch):
    checker = RobotsChecker(ttl=1000)
    rp_inner = _parser(disallow="/inner-private")
    rp_outer = _parser(disallow="/outer-private")
    calls: list[str] = []
    nested_results: list[bool] = []

    def fake_load(scheme: str, origin: str):
        calls.append(origin)
        if origin == "outer.example":
            # 在 outer 加载中嵌套加载另一个 origin，不能因全局锁而阻塞/死锁
            nested_results.append(checker.allows("https://inner.example/inner-private/x"))
            return rp_outer
        return rp_inner

    monkeypatch.setattr(checker, "_load", fake_load)
    outcome: list[bool] = []
    worker = threading.Thread(target=lambda: outcome.append(checker.allows("https://outer.example/ok")), daemon=True)
    worker.start()
    worker.join(5.0)
    assert not worker.is_alive(), "nested different-origin allows() deadlocked"
    assert outcome == [True]
    assert nested_results == [False]
    assert calls == ["outer.example", "inner.example"]
    assert checker._inflight == {}
    assert checker.allows("https://outer.example/outer-private/z") is False
    assert checker.allows("https://inner.example/inner-private/z") is False
    assert len(calls) == 2

