"""P3 robots 契约测试：浏览器路径 robots 检查、响应上限、等待预算/取消。"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server  # noqa: E402
import smart3w_fetch_pipeline as pipeline  # noqa: E402
import smart3w_fetch_utils as utils  # noqa: E402
import smart3w_interact as interact_module  # noqa: E402


def _paths(tmp_path: Path):
    out = tmp_path / "page.md"
    effective = tmp_path / "page.effective"
    meta = tmp_path / "page.meta.json"
    http_meta = tmp_path / "page.http.json"
    return out, effective, meta, http_meta


class _FakeChecker:
    """仅实现旧单参 allows(url) 的检查器，验证向后兼容与调用次数。"""

    def __init__(self, denied=(), *, allow: bool = True):
        self.denied = set(denied)
        self.allow = allow
        self.calls: list[str] = []

    def allows(self, url: str) -> bool:
        self.calls.append(url)
        if not self.allow:
            return False
        return url not in self.denied


# ---------------------------------------------------------------------------
# P3-11 浏览器路径 robots 检查
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["fetch", "stealthy"])
def test_browser_modes_check_robots_before_launch(mode, tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    url = "http://127.0.0.1:9/page"
    checker = _FakeChecker(allow=False)
    browser_calls = []
    monkeypatch.setattr(pipeline, "_browser_once", lambda *a, **k: browser_calls.append((a, k)) or (0, ""))
    with pytest.raises(pipeline.PipelineError) as exc:
        pipeline.fetch_to_file(
            url,
            mode,
            str(out),
            compress=False,
            timeout=5,
            max_attempts=1,
            respect_robots=True,
            robots_checker=checker,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert exc.value.error_code == "ROBOTS_BLOCKED"
    assert browser_calls == []
    assert checker.calls == [url]


def test_browser_mode_respect_robots_disabled_keeps_default_no_check(tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    url = "http://127.0.0.1:9/page"
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    checker = _FakeChecker(allow=False)
    launched = []

    def fake_browser_once(kind, target, out_path, effective_path, **kwargs):
        launched.append((kind, target))
        Path(out_path).write_text("<html><body><p>ok</p></body></html>", encoding="utf-8")
        Path(effective_path).write_text(target, encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    result = pipeline.fetch_to_file(
        url,
        "fetch",
        str(out),
        compress=False,
        timeout=5,
        max_attempts=1,
        respect_robots=False,
        robots_checker=checker,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )
    assert result["success"] is True
    assert launched == [("fetch", url)]
    assert checker.calls == []


def test_browser_redirect_final_url_is_rechecked_for_robots(tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    start = "http://127.0.0.1:9/start"
    redirect = "http://127.0.0.1:9/private"
    checker = _FakeChecker(denied=[redirect])
    browser_calls = []

    def fake_browser_once(kind, target, out_path, effective_path, **kwargs):
        browser_calls.append((kind, target))
        Path(out_path).write_text("<html><body><article><p>secret</p></article></body></html>", encoding="utf-8")
        Path(effective_path).write_text(redirect, encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    with pytest.raises(pipeline.PipelineError) as exc:
        pipeline.fetch_to_file(
            start,
            "fetch",
            str(out),
            compress=False,
            timeout=5,
            max_attempts=1,
            respect_robots=True,
            robots_checker=checker,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert exc.value.error_code == "ROBOTS_BLOCKED"
    assert browser_calls == [("fetch", start)]
    assert checker.calls == [start, redirect]
    assert not out.exists()
    assert not effective.exists()


def test_smart_quality_gate_browser_upgrade_respects_robots(tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    url = "http://127.0.0.1:9/shell"

    def fake_http_via(engine_name, target, out_path, effective_path, http_meta_path, **kwargs):
        Path(out_path).write_text("<html><body>Loading...</body></html>", encoding="utf-8")
        Path(effective_path).write_text(target, encoding="utf-8")
        return "ok", "python-http", "text/html; charset=utf-8"

    monkeypatch.setattr(pipeline, "_http_via", fake_http_via)
    monkeypatch.setattr(pipeline, "assess_page_quality", lambda *_args, **_kwargs: {"verdict": "suspect"})
    checker = _FakeChecker(allow=False)
    browser_calls = []
    monkeypatch.setattr(pipeline, "_browser_once", lambda *a, **k: browser_calls.append((a, k)) or (0, ""))
    with pytest.raises(pipeline.PipelineError) as exc:
        pipeline.fetch_to_file(
            url,
            "smart",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=1,
            respect_robots=True,
            robots_checker=checker,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert exc.value.error_code == "ROBOTS_BLOCKED"
    assert browser_calls == []
    assert checker.calls == [url]


def test_smart_http_failure_browser_upgrade_respects_robots(tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    url = "http://127.0.0.1:9/unreachable"
    monkeypatch.setattr(pipeline, "_http_via", lambda engine_name, *a, **k: ("failed", engine_name, "network down"))
    checker = _FakeChecker(allow=False)
    browser_calls = []
    monkeypatch.setattr(pipeline, "_browser_once", lambda *a, **k: browser_calls.append((a, k)) or (0, ""))
    with pytest.raises(pipeline.PipelineError) as exc:
        pipeline.fetch_to_file(
            url,
            "smart",
            str(out),
            compress=False,
            timeout=5,
            max_attempts=1,
            respect_robots=True,
            robots_checker=checker,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert exc.value.error_code == "ROBOTS_BLOCKED"
    assert browser_calls == []
    assert checker.calls == [url]


class _UrlChecker:
    def __init__(self, denied=()):
        self.denied = set(denied)
        self.calls: list[str] = []

    def allows(self, url: str) -> bool:
        self.calls.append(url)
        return url not in self.denied


def _patch_interact(monkeypatch, checker, run_interaction):
    monkeypatch.setattr(mcp_server, "_validate_http_url", lambda url: None)
    monkeypatch.setattr(interact_module, "ssrf_blocked", lambda url: None)
    monkeypatch.setattr(mcp_server, "ROBOTS_CHECKER", checker)
    monkeypatch.setattr(mcp_server, "request_deadline", lambda budget: time.monotonic() + 30)
    monkeypatch.setattr(mcp_server, "run_interaction", run_interaction)


def test_interact_goto_target_blocked_by_robots_before_browser(monkeypatch):
    start = "https://allowed.example/start"
    blocked = "https://blocked.example/next"
    checker = _UrlChecker([blocked])
    called = []
    _patch_interact(monkeypatch, checker, lambda *a, **k: called.append(1) or {})
    result = asyncio.run(mcp_server.smart3w_interact(start, [{"type": "goto", "url": blocked}]))
    assert result["success"] is False
    assert result["error_code"] == "ROBOTS_BLOCKED"
    assert checker.calls == [start, blocked]
    assert called == []


def test_interact_final_url_blocked_by_robots(monkeypatch):
    start = "https://allowed.example/start"
    final = "https://blocked.example/final"
    checker = _UrlChecker([final])
    called = []

    def fake_run(*a, **k):
        called.append(1)
        return {
            "url": start,
            "final_url": final,
            "title": "secret",
            "content": "secret",
            "content_format": "markdown",
            "content_total_length": 6,
            "content_truncated": False,
            "actions": [],
            "action_count": 0,
            "profile": "",
            "duration_ms": 1,
        }

    _patch_interact(monkeypatch, checker, fake_run)
    result = asyncio.run(mcp_server.smart3w_interact(start))
    assert result["success"] is False
    assert result["error_code"] == "ROBOTS_BLOCKED"
    assert result["final_url"] == final
    assert "content" not in result
    assert checker.calls == [start, final]
    assert called == [1]


def test_interact_final_url_equal_to_start_is_not_rechecked(monkeypatch):
    start = "https://allowed.example/start"
    checker = _UrlChecker()
    called = []

    def fake_run(url, *a, **k):
        called.append(1)
        return {
            "url": url,
            "final_url": url,
            "title": "ok",
            "content": "hello",
            "content_format": "markdown",
            "content_total_length": 5,
            "content_truncated": False,
            "actions": [],
            "action_count": 0,
            "profile": "",
            "duration_ms": 1,
        }

    _patch_interact(monkeypatch, checker, fake_run)
    result = asyncio.run(mcp_server.smart3w_interact(start))
    assert result["success"] is True
    assert result["content"] == "hello"
    assert checker.calls == [start]
    assert called == [1]


def test_interact_respect_robots_false_skips_checks(monkeypatch):
    start = "https://blocked.example/start"
    checker = _UrlChecker([start, "https://blocked.example/next"])
    called = []

    def fake_run(*a, **k):
        called.append(1)
        return {
            "url": start,
            "final_url": start,
            "title": "ok",
            "content": "hello",
            "content_format": "markdown",
            "content_total_length": 5,
            "content_truncated": False,
            "actions": [],
            "action_count": 0,
            "profile": "",
            "duration_ms": 1,
        }

    _patch_interact(monkeypatch, checker, fake_run)
    result = asyncio.run(
        mcp_server.smart3w_interact(
            start,
            [{"type": "goto", "url": "https://blocked.example/next"}],
            respect_robots=False,
        )
    )
    assert result["success"] is True
    assert checker.calls == []
    assert called == [1]


# ---------------------------------------------------------------------------
# P3-12 robots.txt 读取上限
# ---------------------------------------------------------------------------


class _FakeRobotsResponse:
    def __init__(self, data: bytes):
        self.data = data
        self.read_sizes: list[int] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if size is None or size < 0:
            return self.data
        return self.data[:size]


class _FakeRobotsOpener:
    def __init__(self, response: _FakeRobotsResponse):
        self.response = response
        self.calls: list[tuple[str, object]] = []

    def open(self, req, timeout=None):
        self.calls.append((req.full_url, timeout))
        return self.response


def _checker_with_response(monkeypatch, data: bytes):
    checker = utils.RobotsChecker()
    response = _FakeRobotsResponse(data)
    opener = _FakeRobotsOpener(response)
    monkeypatch.setattr(checker, "_opener", opener)
    return checker, response, opener


def test_robots_load_rejects_oversized_response(monkeypatch, caplog):
    data = b"User-agent: *\nAllow: /\n" + b"x" * (utils.MAX_ROBOTS_BYTES + 1)
    checker, response, opener = _checker_with_response(monkeypatch, data)
    with caplog.at_level(logging.WARNING, logger="smart3w"):
        allowed = checker.allows("http://example.test/page")
    assert allowed is False
    assert response.read_sizes == [utils.MAX_ROBOTS_BYTES + 1]
    assert opener.calls and opener.calls[0][0].endswith("/robots.txt")
    assert any(
        "robots.txt" in record.getMessage() and str(utils.MAX_ROBOTS_BYTES) in record.getMessage()
        for record in caplog.records
    )


def test_robots_load_accepts_response_at_limit(monkeypatch):
    prefix = b"User-agent: *\nDisallow: /private\n"
    data = prefix + b"#" * (utils.MAX_ROBOTS_BYTES - len(prefix))
    assert len(data) == utils.MAX_ROBOTS_BYTES
    checker, response, _opener = _checker_with_response(monkeypatch, data)
    assert checker.allows("http://example.test/public") is True
    assert checker.allows("http://example.test/private") is False
    assert response.read_sizes == [utils.MAX_ROBOTS_BYTES + 1]


# ---------------------------------------------------------------------------
# P3-13 预算与取消
# ---------------------------------------------------------------------------


def test_allows_immediate_cancel_and_expired_deadline_skip_load(monkeypatch):
    checker = utils.RobotsChecker()
    loads = []
    monkeypatch.setattr(checker, "_load", lambda *a: loads.append(a) or None)
    with pytest.raises(utils.FetchWaitCancelled):
        checker.allows("https://example.test/", is_cancelled=lambda: True)
    with pytest.raises(TimeoutError):
        checker.allows("https://example.test/", deadline=time.monotonic() - 1)
    assert loads == []


def test_allows_waiting_loader_is_cancellable(monkeypatch):
    checker = utils.RobotsChecker()
    release = threading.Event()
    started = threading.Event()
    loads = []

    def slow_load(scheme, origin):
        loads.append((scheme, origin))
        started.set()
        release.wait(2)
        return None

    monkeypatch.setattr(checker, "_load", slow_load)
    leader_results = []
    leader = threading.Thread(
        target=lambda: leader_results.append(checker.allows("https://example.test/")),
        daemon=True,
    )
    leader.start()
    timer = None
    try:
        assert started.wait(2)
        cancelled = {"value": False}
        timer = threading.Timer(0.08, lambda: cancelled.__setitem__("value", True))
        timer.start()
        started_at = time.monotonic()
        with pytest.raises(utils.FetchWaitCancelled):
            checker.allows("https://example.test/", is_cancelled=lambda: cancelled["value"])
        assert time.monotonic() - started_at < 1.0
    finally:
        if timer is not None:
            timer.cancel()
        release.set()
        leader.join(timeout=3)
    assert not leader.is_alive()
    assert loads == [("https", "example.test")]
    assert leader_results == [True]


def test_allows_waiting_loader_honors_deadline(monkeypatch):
    checker = utils.RobotsChecker()
    release = threading.Event()
    started = threading.Event()
    loads = []

    def slow_load(scheme, origin):
        loads.append((scheme, origin))
        started.set()
        release.wait(2)
        return None

    monkeypatch.setattr(checker, "_load", slow_load)
    leader_results = []
    leader = threading.Thread(
        target=lambda: leader_results.append(checker.allows("https://example.test/")),
        daemon=True,
    )
    leader.start()
    try:
        assert started.wait(2)
        started_at = time.monotonic()
        with pytest.raises(TimeoutError):
            checker.allows("https://example.test/", deadline=started_at + 0.1)
        assert time.monotonic() - started_at < 1.0
    finally:
        release.set()
        leader.join(timeout=3)
    assert not leader.is_alive()
    assert loads == [("https", "example.test")]
    assert leader_results == [True]


def _install_fake_clock(monkeypatch):
    state = {"now": 100.0, "sleeps": []}

    def monotonic():
        return state["now"]

    def sleep(seconds):
        state["sleeps"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(utils, "time", types.SimpleNamespace(monotonic=monotonic, sleep=sleep))
    return state


def test_rate_limiter_wait_immediate_cancel_and_deadline(monkeypatch):
    state = _install_fake_clock(monkeypatch)
    limiter = utils.DomainRateLimiter(min_interval=10.0)
    with pytest.raises(utils.FetchWaitCancelled):
        limiter.wait("https://example.test/a", is_cancelled=lambda: True)
    with pytest.raises(TimeoutError):
        limiter.wait("https://example.test/a", deadline=99.0)
    assert state["sleeps"] == []


def test_rate_limiter_wait_cancels_during_sleep(monkeypatch):
    state = _install_fake_clock(monkeypatch)
    limiter = utils.DomainRateLimiter(min_interval=10.0)
    limiter.wait("https://example.test/a")
    state["sleeps"].clear()

    def is_cancelled():
        return len(state["sleeps"]) >= 2

    with pytest.raises(utils.FetchWaitCancelled):
        limiter.wait("https://example.test/a", is_cancelled=is_cancelled)
    assert len(state["sleeps"]) == 2
    assert all(seconds <= 0.05 + 1e-9 for seconds in state["sleeps"])
    assert sum(state["sleeps"]) < 10.0


def test_rate_limiter_wait_stops_at_deadline(monkeypatch):
    state = _install_fake_clock(monkeypatch)
    limiter = utils.DomainRateLimiter(min_interval=5.0)
    limiter.wait("https://example.test/a")
    state["sleeps"].clear()
    with pytest.raises(TimeoutError):
        limiter.wait("https://example.test/a", deadline=100.2)
    assert state["sleeps"]
    assert len(state["sleeps"]) <= 6
    assert all(seconds <= 0.05 + 1e-9 for seconds in state["sleeps"])
    assert sum(state["sleeps"]) < 5.0


def test_wait_with_budget_forwards_budget_and_keeps_single_arg_compat():
    modern_calls = []

    class _ModernLimiter:
        def wait(self, url, *, deadline=None, is_cancelled=None):
            modern_calls.append((url, deadline, is_cancelled))

    marker = lambda: False  # noqa: E731
    utils.wait_with_budget(_ModernLimiter(), "https://example.test/", deadline=123.0, is_cancelled=marker)
    assert modern_calls == [("https://example.test/", 123.0, marker)]

    legacy_calls = []

    class _LegacyLimiter:
        def wait(self, url):
            legacy_calls.append(url)

    utils.wait_with_budget(_LegacyLimiter(), "https://example.test/", deadline=123.0, is_cancelled=marker)
    assert legacy_calls == ["https://example.test/"]


@pytest.mark.parametrize(
    ("exc_type", "mapped"),
    [
        (utils.FetchWaitCancelled, mcp_server.FetchCancelledError),
        (TimeoutError, mcp_server.FetchTimeoutError),
    ],
)
def test_mcp_run_fetch_file_robots_budget_is_mapped(monkeypatch, exc_type, mapped):
    calls = []

    class _BudgetChecker:
        def allows(self, url, *, deadline=None, is_cancelled=None):
            calls.append((url, deadline, is_cancelled))
            raise exc_type("robots 等待被中断")

    monkeypatch.setattr(mcp_server, "ROBOTS_CHECKER", _BudgetChecker())
    deadline = time.monotonic() + 30
    url = "https://example.test/robots-budget"
    with pytest.raises(mapped):
        mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=True, use_cache=False, deadline=deadline)
    assert len(calls) == 1
    checked_url, passed_deadline, is_cancelled = calls[0]
    assert checked_url == url
    assert passed_deadline == deadline
    assert callable(is_cancelled) and is_cancelled() is False


@pytest.mark.parametrize(
    ("exc_type", "mapped"),
    [
        (utils.FetchWaitCancelled, mcp_server.FetchCancelledError),
        (TimeoutError, mcp_server.FetchTimeoutError),
    ],
)
def test_mcp_run_fetch_file_rate_limiter_budget_is_mapped(monkeypatch, exc_type, mapped):
    calls = []

    class _BudgetLimiter:
        def wait(self, url, *, deadline=None, is_cancelled=None):
            calls.append((url, deadline, is_cancelled))
            raise exc_type("限速等待被中断")

    monkeypatch.setattr(mcp_server, "RATE_LIMITER", _BudgetLimiter())
    deadline = time.monotonic() + 30
    url = "https://example.test/rate-budget"
    with pytest.raises(mapped):
        mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False, use_cache=False, deadline=deadline)
    assert len(calls) == 1
    waited_url, passed_deadline, is_cancelled = calls[0]
    assert waited_url == url
    assert passed_deadline == deadline
    assert callable(is_cancelled) and is_cancelled() is False
