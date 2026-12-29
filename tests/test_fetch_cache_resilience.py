"""Fetch 弹性优化回归：持久缓存、ETag/304、Retry-After、单飞与本地 HTTP 服务。"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import smart3w_http  # noqa: E402

import mcp_server  # noqa: E402
import smart3w_fetch_cache as fetch_cache  # noqa: E402

BASH = shutil.which("bash")


class _ServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.request_paths: list[str] = []
        self.headers: dict[str, dict[str, str]] = {}
        self.retry_count = 0


def _make_handler(state: _ServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args, **kwargs):
            pass

        def _reply(self, status: int, body: bytes = b"", **headers: str) -> None:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            if body:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            path = self.path
            incoming = {key.lower(): value for key, value in self.headers.items()}
            with state.lock:
                state.request_paths.append(path)
                state.headers.setdefault(path, {})
                for key in ("if-none-match", "if-modified-since"):
                    if key in incoming:
                        state.headers[path][key] = incoming[key]
            if path == "/etag":
                etag = '"v1"'
                if incoming.get("if-none-match") == etag:
                    self._reply(304, ETag=etag, Last_Modified="Wed, 21 Oct 2015 07:28:00 GMT")
                    return
                self._reply(
                    200,
                    b"first version",
                    Content_Type="text/plain; charset=utf-8",
                    ETag=etag,
                    Last_Modified="Wed, 21 Oct 2015 07:28:00 GMT",
                )
                return
            if path == "/e2e":
                etag = '"e2e-v1"'
                if incoming.get("if-none-match") == etag:
                    self._reply(304, ETag=etag)
                    return
                body = b"<html><body><h1>Hello</h1><p>Content for cache revalidation.</p></body></html>"
                self._reply(200, body, Content_Type="text/html; charset=utf-8", ETag=etag)
                return
            if path == "/hop":
                self._reply(302, Location="/etag")
                return
            if path == "/retry":
                with state.lock:
                    state.retry_count += 1
                    count = state.retry_count
                if count == 1:
                    self._reply(503, b"busy", Content_Type="text/plain", Retry_After="1")
                    return
                self._reply(200, b"recovered", Content_Type="text/plain")
                return
            self._reply(404)

    return Handler


@pytest.fixture()
def local_state(monkeypatch):
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    for key in (
        "SMART3W_PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.delenv("SMART3W_ALLOWED_HOSTS", raising=False)
    state = _ServerState()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", state
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _isolated_fetch_cache(monkeypatch):
    monkeypatch.delenv(fetch_cache.FETCH_CACHE_FILE_ENV, raising=False)
    mcp_server.FETCH_CACHE.clear()
    with mcp_server._FETCH_INFLIGHT_LOCK:
        mcp_server._FETCH_INFLIGHT.clear()
    monkeypatch.setattr(mcp_server.RATE_LIMITER, "wait", lambda url: None)
    yield
    mcp_server.FETCH_CACHE.clear()
    with mcp_server._FETCH_INFLIGHT_LOCK:
        mcp_server._FETCH_INFLIGHT.clear()


# ---------------------------------------------------------------------------
# 持久缓存单元测试
# ---------------------------------------------------------------------------


def test_persistent_cache_roundtrip_prunes_ephemeral_and_writes_atomically(tmp_path):
    path = tmp_path / "state" / "fetch_cache.json"
    store = fetch_cache.PersistentFetchCache(path, max_entries=4)
    payload = {
        "success": True,
        "content": "cached body",
        "url": "https://example.test/a",
        "cached": True,
        "cache_age": 12.5,
        "revalidated": True,
        "coalesced": True,
        "not_modified": True,
    }
    assert store.put(("https://example.test/a", "get", True, False), payload, now=1000.0) is True
    assert path.exists()
    assert not list(path.parent.glob(".*.tmp"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == fetch_cache.PERSISTENCE_VERSION
    only = next(iter(raw["entries"].values()))["result"]
    for ephemeral in ("cached", "cache_age", "revalidated", "coalesced", "not_modified"):
        assert ephemeral not in only
    assert only["content"] == "cached body"
    assert fetch_cache.PersistentFetchCache.key_for(("k",)) == fetch_cache.PersistentFetchCache.key_for(("k",))
    loaded = store.lookup(("https://example.test/a", "get", True, False), now=1060.0)
    assert loaded is not None
    result, age = loaded
    assert result["content"] == "cached body"
    assert age == pytest.approx(60.0)
    assert store.lookup(("https://example.test/a", "get", True, False), now=1000.0 + 604801) is None
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_persistent_cache_rejects_failures_and_oversized_entries(tmp_path):
    store = fetch_cache.PersistentFetchCache(tmp_path / "cache.json")
    assert store.put("k", {"success": False, "content": "error"}) is False
    assert not store.path.exists()
    huge = {"success": True, "content": "x" * (9 * 1024 * 1024)}
    assert store.put("huge", huge) is False
    assert not store.path.exists()
    assert store.lookup("missing") is None


def test_persistent_cache_prunes_oldest_bad_and_expired_entries(tmp_path):
    path = tmp_path / "cache.json"
    store = fetch_cache.PersistentFetchCache(path, max_entries=2)
    assert store.put("old", {"success": True, "content": "old"}, now=100.0)
    assert store.put("mid", {"success": True, "content": "mid"}, now=200.0)
    assert store.put("new", {"success": True, "content": "new"}, now=300.0)
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == 2
    assert store.lookup("old", now=300.0) is None
    assert store.lookup("mid", now=300.0) is not None
    # 手工注入过期/损坏条目后，下一次写入会清理它们
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"]["bad"] = {"stored_at": "nope", "result": {"content": "x"}}
    data["entries"]["expired"] = {"stored_at": 1.0, "result": {"success": True, "content": "y"}}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert store.put("fresh", {"success": True, "content": "fresh"}, now=400.0)
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert "bad" not in entries and "expired" not in entries
    assert len(entries) == 2


def test_persistent_cache_corrupt_or_unwritable_files_do_not_raise(tmp_path, monkeypatch, caplog):
    path = tmp_path / "cache.json"
    path.write_bytes(b"{not json")
    store = fetch_cache.PersistentFetchCache(path)
    assert store.lookup("k") is None
    assert store.put("k", {"success": True, "content": "v"}) is False
    assert path.read_bytes() == b"{not json"
    assert store.snapshot()["ok"] is False
    assert store.get_metrics()["store_rejections"] == 1
    # 清理损坏文件后可重新写入；写入阶段故障只告警并返回 False。
    path.unlink()
    assert store.put("k", {"success": True, "content": "v"}) is True
    assert store.lookup("k") is not None
    # 写入阶段故障只告警并返回 False，不把异常抛给抓取主流程
    monkeypatch.setattr(fetch_cache.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("disk readonly")))
    assert store.put("k2", {"success": True, "content": "v2"}) is False
    assert not list(tmp_path.glob(".*.tmp"))
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(path))
    assert fetch_cache.PersistentFetchCache.from_env() is not None
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, "  ")
    assert fetch_cache.PersistentFetchCache.from_env() is None


def test_clear_persistent_fetch_cache_respects_env(tmp_path, monkeypatch):
    path = tmp_path / "cache.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(path))
    assert fetch_cache.clear_persistent_fetch_cache() is True
    assert not path.exists()
    monkeypatch.delenv(fetch_cache.FETCH_CACHE_FILE_ENV, raising=False)
    assert fetch_cache.clear_persistent_fetch_cache() is False


# ---------------------------------------------------------------------------
# MCP 缓存 / 条件刷新 / 单飞
# ---------------------------------------------------------------------------


def test_mcp_conditional_revalidation_merges_304_and_survives_memory_clear(tmp_path, monkeypatch):
    url = "https://example.test/revalidate"
    cache_file = tmp_path / "fetch_cache.json"
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache_file))
    calls: list[dict] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append({"url": target, "conditional": kwargs.get("conditional")})
        if len(calls) == 1:
            return {
                "success": True,
                "url": target,
                "mode": mode,
                "method": "python-http",
                "content": "cached page text",
                "etag": '"abc1"',
                "last_modified": "Wed, 21 Oct 2015 07:28:00 GMT",
                "effective_url": target,
            }
        return {
            "success": True,
            "not_modified": True,
            "url": target,
            "mode": mode,
            "method": "python-http",
            "etag": '"abc2"',
            "effective_url": target,
        }

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    first = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert first["success"] is True and first["content"] == "cached page text"
    assert first.get("cached") is not True
    assert calls[0]["conditional"] is None
    assert cache_file.exists()

    second = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False, max_age_seconds=0)
    assert calls[1]["conditional"] == {
        "if_none_match": '"abc1"',
        "if_modified_since": "Wed, 21 Oct 2015 07:28:00 GMT",
    }
    assert second["success"] is True
    assert second["content"] == "cached page text"
    assert second["revalidated"] is True and second["cached"] is True
    assert second["cache_age"] == 0.0 and second["cache_source"] == "revalidated"
    assert second["etag"] == '"abc2"'
    assert second["method"] == "python-http"

    # 清除内存缓存并从持久文件命中时，保留最新 ETag/正文，但仍新鲜不触发上游
    mcp_server.FETCH_CACHE.clear()
    third = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert len(calls) == 2
    assert third["cached"] is True and third["cache_source"] == "disk"
    assert third["content"] == "cached page text"
    assert third["etag"] == '"abc2"'


def test_mcp_persistent_disk_hit_after_memory_clear(tmp_path, monkeypatch):
    url = "https://example.test/disk-hit"
    cache_file = tmp_path / "fetch_cache.json"
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache_file))
    calls = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(kwargs)
        return {"success": True, "url": target, "mode": mode, "content": "persisted body"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    one = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert one["success"] is True and len(calls) == 1
    mcp_server.FETCH_CACHE.clear()
    two = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert two["success"] is True and two["cached"] is True
    assert two["cache_source"] == "disk"
    assert two["content"] == "persisted body"
    assert len(calls) == 1


def test_mcp_corrupt_persistent_cache_falls_back_to_fetch(tmp_path, monkeypatch):
    url = "https://example.test/corrupt-cache"
    cache_file = tmp_path / "fetch_cache.json"
    cache_file.write_bytes(b"corrupt{")
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache_file))
    calls = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(target)
        return {"success": True, "url": target, "mode": mode, "content": "recovered body"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    result = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert result["success"] is True and result["content"] == "recovered body"
    assert len(calls) == 1
    # 抓取照常成功，但损坏的持久缓存文件不能被新结果覆盖。
    assert cache_file.read_bytes() == b"corrupt{"


def test_mcp_conditional_only_sent_for_stale_cache_and_unsafe_validators_are_dropped(monkeypatch):
    url = "https://example.test/validators"
    calls: list[dict] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(kwargs)
        return {
            "success": True,
            "url": target,
            "mode": mode,
            "content": "body",
            "etag": "bad\r\nInjected: 1",
            "last_modified": "x" * 2000,
        }

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    first = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
    assert first["success"] is True
    second = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False, max_age_seconds=0)
    assert second["success"] is True
    assert calls[1]["conditional"] is None
    # 绕过缓存再次读取新内容时不应读取陈旧结果或发送条件头
    third = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False, use_cache=False)
    assert third["success"] is True and calls[2]["conditional"] is None


def test_mcp_304_without_stale_content_is_handled_as_failure(monkeypatch):
    url = "https://example.test/unexpected-304"

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        return {"success": True, "not_modified": True, "url": target, "mode": mode, "method": "python-http"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    result = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False, use_cache=False)
    assert result["success"] is False
    assert result["error_code"] == "FETCH_FAILED"
    assert "304" in result["error"]


def test_mcp_single_flight_coalesces_concurrent_identical_fetches(monkeypatch):
    url = "https://example.test/single-flight"
    started = threading.Event()
    release = threading.Event()
    calls = []
    lock = threading.Lock()

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        with lock:
            calls.append(target)
        started.set()
        assert release.wait(3)
        return {"success": True, "url": target, "mode": mode, "content": "shared body"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    barrier = threading.Barrier(6)
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        barrier.wait(2)
        try:
            results.append(mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    assert started.wait(2)
    # 让其余调用进入同一 in-flight 等待；之后释放 leader
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and len([t for t in threads if t.is_alive()]) < 6:
        time.sleep(0.01)
    time.sleep(0.35)
    release.set()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert not errors
    assert len(calls) == 1
    assert len(results) == 6
    assert all(r["success"] and r["content"] == "shared body" for r in results)
    shared = [r for r in results if r.get("coalesced") is True or r.get("cached") is True]
    assert len(shared) >= 4, results
    assert mcp_server._FETCH_INFLIGHT == {}


def test_mcp_single_flight_keeps_different_cache_keys_separate(monkeypatch):
    started = threading.Barrier(2)
    calls: list[str] = []
    lock = threading.Lock()

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        with lock:
            calls.append(target)
        started.wait(2)
        time.sleep(0.15)
        return {"success": True, "url": target, "mode": mode, "content": target}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker(target):
        try:
            results.append(mcp_server._run_fetch_file(target, "get", True, 5, 0, 0, respect_robots=False))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    a = "https://example.test/separate-a"
    b = "https://example.test/separate-b"
    threads = [threading.Thread(target=worker, args=(a,)), threading.Thread(target=worker, args=(b,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert not errors
    assert sorted(calls) == [a, b]
    assert {r["content"] for r in results} == {a, b}
    assert all(r.get("coalesced") is not True for r in results)
    assert mcp_server._FETCH_INFLIGHT == {}


def test_mcp_single_flight_leader_cancel_allows_follower_takeover(monkeypatch):
    url = "https://example.test/cancel-takeover"
    leader_started = threading.Event()
    leader_cancel = threading.Event()
    follower_cancel = threading.Event()
    calls: list[int] = []
    lock = threading.Lock()

    def fake_fetch(target, mode, compress, timeout, cancel_event=None, **kwargs):
        with lock:
            calls.append(1)
            call_number = len(calls)
        if call_number == 1:
            leader_started.set()
            assert cancel_event is leader_cancel
            assert leader_cancel.wait(2)
            raise mcp_server.FetchCancelledError("leader cancelled")
        return {"success": True, "url": target, "mode": mode, "content": "follower completed"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    outcomes: dict[str, dict | BaseException] = {}

    def leader():
        try:
            outcomes["leader"] = mcp_server._run_fetch_file(
                url, "get", True, 5, 0, 0, respect_robots=False, cancel_event=leader_cancel
            )
        except BaseException as exc:  # noqa: BLE001
            outcomes["leader"] = exc

    def follower():
        try:
            outcomes["follower"] = mcp_server._run_fetch_file(
                url, "get", True, 5, 0, 0, respect_robots=False, cancel_event=follower_cancel
            )
        except BaseException as exc:  # noqa: BLE001
            outcomes["follower"] = exc

    leader_thread = threading.Thread(target=leader)
    leader_thread.start()
    assert leader_started.wait(2)
    follower_thread = threading.Thread(target=follower)
    follower_thread.start()
    time.sleep(0.15)
    leader_cancel.set()
    leader_thread.join(timeout=3)
    follower_thread.join(timeout=3)
    assert not leader_thread.is_alive() and not follower_thread.is_alive()
    assert isinstance(outcomes["leader"], mcp_server.FetchCancelledError)
    assert isinstance(outcomes["follower"], dict)
    assert outcomes["follower"]["success"] is True
    assert outcomes["follower"]["content"] == "follower completed"
    assert len(calls) == 2
    assert mcp_server._FETCH_INFLIGHT == {}


def test_mcp_single_flight_shares_fetch_failure(monkeypatch):
    url = "https://example.test/shared-failure"
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(2)
        raise mcp_server.FetchTimeoutError("upstream timed out")

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    threads[0].start()
    assert started.wait(2)
    for thread in threads[1:]:
        thread.start()
    time.sleep(0.15)
    release.set()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert not errors
    assert len(results) == 3 and len(calls) == 1
    assert all(r["success"] is False and r["error_code"] == "FETCH_TIMEOUT" for r in results)
    assert mcp_server._FETCH_INFLIGHT == {}


# ---------------------------------------------------------------------------
# HTTP helper 条件请求 / Retry-After / 元数据
# ---------------------------------------------------------------------------


def test_http_helper_meta_writes_validators_and_304_keeps_existing_output(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "page.txt"
    meta = tmp_path / "page.http.json"
    smart3w_http.fetch_url(base + "/etag", str(output), timeout=5, http_meta_path=str(meta))
    assert output.read_text(encoding="utf-8") == "first version"
    first_meta = json.loads(meta.read_text(encoding="utf-8"))
    assert first_meta["status"] == 200
    assert first_meta["etag"] == '"v1"'
    assert first_meta["last_modified"] == "Wed, 21 Oct 2015 07:28:00 GMT"
    assert first_meta["content_type"].startswith("text/plain")
    assert first_meta["final_url"].endswith("/etag")

    output.write_text("keep this output", encoding="utf-8")
    with pytest.raises(smart3w_http.HTTPNotModified):
        smart3w_http.fetch_url(
            base + "/etag",
            str(output),
            timeout=5,
            if_none_match='"v1"',
            http_meta_path=str(meta),
        )
    assert output.read_text(encoding="utf-8") == "keep this output"
    second_meta = json.loads(meta.read_text(encoding="utf-8"))
    assert second_meta["status"] == 304
    assert second_meta["etag"] == '"v1"'
    assert state.headers["/etag"]["if-none-match"] == '"v1"'
    assert not list(tmp_path.glob("*.part"))


def test_http_helper_conditional_headers_only_on_first_hop(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "page.txt"
    meta = tmp_path / "redirect.http.json"
    smart3w_http.fetch_url(
        base + "/hop",
        str(output),
        timeout=5,
        if_none_match='"v1"',
        http_meta_path=str(meta),
    )
    assert output.read_text(encoding="utf-8") == "first version"
    assert state.headers["/hop"]["if-none-match"] == '"v1"'
    assert "if-none-match" not in state.headers.get("/etag", {})
    assert json.loads(meta.read_text(encoding="utf-8"))["status"] == 200


def test_http_helper_writes_retry_after_meta_on_503(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "retry.txt"
    meta = tmp_path / "retry.http.json"
    with pytest.raises(Exception):
        smart3w_http.fetch_url(base + "/retry", str(output), timeout=5, http_meta_path=str(meta))
    assert not output.exists()
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["status"] == 503
    assert data["retry_after"] == 1
    assert state.retry_count == 1


def test_http_helper_cli_304_exit_code_four(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "cli.txt"
    meta = tmp_path / "cli.http.json"
    code = smart3w_http.main(
        [
            base + "/etag",
            str(output),
            "--timeout",
            "5",
            "--if-none-match",
            '"v1"',
            "--http-meta",
            str(meta),
        ]
    )
    assert code == 4
    assert not output.exists()
    assert json.loads(meta.read_text(encoding="utf-8"))["status"] == 304


def test_http_helper_rejects_crlf_conditional_headers():
    for bad in ("abc\r\nX: y", "abc\nX: y", "trailing\r\n", "trailing\n"):
        with pytest.raises(ValueError):
            smart3w_http._clean_conditional_header(bad, "If-None-Match")
    with pytest.raises(ValueError):
        smart3w_http.fetch_url("http://127.0.0.1:1/", engine="python", if_none_match="bad\r\n")
    assert smart3w_http._retry_after_seconds("1") == 1
    assert smart3w_http._retry_after_seconds("9999") == 300
    assert smart3w_http._retry_after_seconds("garbage") == 0


@pytest.mark.skipif(shutil.which("curl") is None, reason="需要 curl")
def test_http_helper_curl_engine_conditional_and_304_meta(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "curl.txt"
    meta = tmp_path / "curl.http.json"
    with pytest.raises(smart3w_http.HTTPNotModified):
        smart3w_http.fetch_url(
            base + "/etag",
            str(output),
            timeout=10,
            engine="curl",
            if_none_match='"v1"',
            http_meta_path=str(meta),
        )
    assert not output.exists()
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["status"] == 304 and data["etag"] == '"v1"'


# ---------------------------------------------------------------------------
# fetch.sh：条件请求 304、Retry-After 退避、真实本地服务
# ---------------------------------------------------------------------------


def _run_fetch_cli(*args, extra_env=None):
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "SMART3W_PYTHON": sys.executable,
        "SMART3W_ALLOW_PRIVATE_IPS": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "SMART3W_PROXY_URL": "",
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "ALL_PROXY": "",
        "http_proxy": "",
        "https_proxy": "",
        "all_proxy": "",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [BASH, "scripts/fetch.sh", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


@pytest.mark.skipif(not BASH, reason="需要 bash 才能测试 fetch.sh")
def test_fetch_sh_304_returns_success_without_overwriting_output(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "page.txt"
    output.write_text("LOCAL CACHED BODY", encoding="utf-8")
    meta = tmp_path / "page.http.json"
    result = _run_fetch_cli(
        "get",
        base + "/etag",
        str(output),
        "--no-compress",
        "--timeout",
        "10",
        "--retry",
        "1",
        "--http-meta",
        str(meta),
        extra_env={"SMART3W_HTTP_IF_NONE_MATCH": '"v1"'},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "304" in result.stdout + result.stderr
    assert "python-http" in result.stdout
    assert output.read_text(encoding="utf-8") == "LOCAL CACHED BODY"
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["status"] == 304 and data["etag"] == '"v1"'


@pytest.mark.skipif(not BASH, reason="需要 bash 才能测试 fetch.sh")
def test_fetch_sh_retry_honors_retry_after_and_returns_meta(local_state, tmp_path):
    base, state = local_state
    output = tmp_path / "retry.txt"
    meta = tmp_path / "retry.http.json"
    started = time.monotonic()
    result = _run_fetch_cli(
        "get",
        base + "/retry",
        str(output),
        "--no-compress",
        "--timeout",
        "10",
        "--retry",
        "2",
        "--http-meta",
        str(meta),
        extra_env={
            "SMART3W_RETRY_BASE_MS": "0",
            "SMART3W_RETRY_MAX_MS": "0",
            "SMART3W_RETRY_AFTER_MAX_MS": "900",
        },
    )
    elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text(encoding="utf-8") == "recovered"
    assert state.retry_count == 2
    assert elapsed >= 0.75, elapsed
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["status"] == 200 and data["retry_after"] == 0


def test_mcp_real_fetch_sh_revalidates_with_etag_and_reuses_cached_body(local_state):
    base, state = local_state
    url = base + "/e2e"
    first = mcp_server._run_fetch_file(
        url,
        "get",
        False,
        10,
        0,
        0,
        use_cache=True,
        respect_robots=False,
        max_age_seconds=0,
    )
    assert first["success"] is True, first
    assert first["method"] == "python-http"
    assert first["etag"] == '"e2e-v1"'
    assert "Hello" in first["content"]
    second = mcp_server._run_fetch_file(
        url,
        "get",
        False,
        10,
        0,
        0,
        use_cache=True,
        respect_robots=False,
        max_age_seconds=0,
    )
    assert second["success"] is True, second
    assert second["content"] == first["content"]
    assert second["cached"] is True and second["revalidated"] is True
    assert second["cache_source"] == "revalidated"
    assert second["method"] == "python-http"
    assert second["etag"] == '"e2e-v1"'
    assert state.request_paths.count("/e2e") == 2
    assert state.headers["/e2e"]["if-none-match"] == '"e2e-v1"'


def test_unreadable_existing_cache_is_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "unreadable-cache.json"
    store = fetch_cache.PersistentFetchCache(path, max_entries=10)
    old = {"success": True, "url": "https://example.test/old", "content": "old body"}
    assert store.put("old", old, now=time.time()) is True
    before = path.read_bytes()
    real_open = open

    def deny_cache_read(file, mode="r", *args, **kwargs):
        if Path(file) == path:
            raise PermissionError("denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(fetch_cache, "open", deny_cache_read, raising=False)
    assert store.lookup("old") is None
    assert store.put("new", {"success": True, "content": "new body"}, now=time.time()) is False
    snap = store.snapshot()
    assert snap["ok"] is False and snap["error_code"] == "CACHE_UNAVAILABLE"
    monkeypatch.setattr(fetch_cache, "open", real_open, raising=False)
    # 读失败期间不得用仅含新条目的内容覆盖原文件，旧条目仍可命中。
    assert path.read_bytes() == before
    restored = store.lookup("old")
    assert restored is not None and restored[0]["content"] == "old body"
    assert store.get_metrics()["store_rejections"] == 1


def test_oversized_cache_file_is_not_loaded_or_overwritten(tmp_path):
    path = tmp_path / "oversized-cache.json"
    store = fetch_cache.PersistentFetchCache(path, max_entries=10, max_bytes=4096)
    assert store.max_read_bytes <= fetch_cache.MAX_CACHE_FILE_BYTES
    old = {"success": True, "url": "https://example.test/old", "content": "x" * 200}
    assert store.put("old", old, now=time.time()) is True
    before = path.read_bytes()
    store.max_read_bytes = len(before) - 1
    assert store.lookup("old") is None
    assert store.put("new", {"success": True, "content": "new body"}) is False
    snap = store.snapshot()
    assert snap["ok"] is False and snap["error_code"] == "CACHE_UNAVAILABLE"
    assert "超过读取上限" in snap["error"]
    assert path.read_bytes() == before
    assert store.get_metrics()["store_rejections"] == 1
