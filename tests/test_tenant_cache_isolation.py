"""P1-4 回归：抓取缓存、单飞、全文检索与后台任务的租户隔离。"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager

import pytest

import mcp_server
import smart3w_auth as auth
import smart3w_fetch_cache as fetch_cache


@contextmanager
def _as_owner(owner: str):
    token = auth.set_owner(owner)
    try:
        yield
    finally:
        auth.reset_owner(token)


@pytest.fixture()
def isolated_cache(monkeypatch, tmp_path):
    path = tmp_path / "fetch-cache.json"
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(path))
    mcp_server.FETCH_CACHE.clear()
    with mcp_server._FETCH_INFLIGHT_LOCK:
        mcp_server._FETCH_INFLIGHT.clear()
    monkeypatch.setattr(mcp_server.RATE_LIMITER, "wait", lambda url: None)
    yield path
    mcp_server.FETCH_CACHE.clear()
    with mcp_server._FETCH_INFLIGHT_LOCK:
        mcp_server._FETCH_INFLIGHT.clear()


def test_fetch_cache_single_flight_and_fulltext_are_tenant_scoped(isolated_cache, monkeypatch):
    owner_a = auth.token_owner("token-a")
    owner_b = auth.token_owner("token-b")
    calls: list[str] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(target)
        return {
            "success": True,
            "url": target,
            "mode": mode,
            "content": f"TENANT-SECRET-BODY-{len(calls)}",
        }

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    url = "https://example.test/private-page"

    with _as_owner(owner_a):
        first = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
        second = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
        search_a = mcp_server.smart3w_cache_search("TENANT-SECRET-BODY")
    with _as_owner(owner_b):
        third = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
        fourth = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
        search_b = mcp_server.smart3w_cache_search("TENANT-SECRET-BODY")
    with _as_owner(auth.OWNER_LOCAL):
        search_local = mcp_server.smart3w_cache_search("TENANT-SECRET-BODY")

    assert first["content"] == "TENANT-SECRET-BODY-1" and not first.get("cached")
    assert second["content"] == "TENANT-SECRET-BODY-1" and second.get("cached") is True
    assert third["content"] == "TENANT-SECRET-BODY-2" and not third.get("cached")
    assert fourth["content"] == "TENANT-SECRET-BODY-2" and fourth.get("cached") is True
    assert len(calls) == 2

    store = fetch_cache.PersistentFetchCache(isolated_cache)
    entries = store.snapshot_entries()
    assert len(entries) == 2
    assert {entry["owner"] for entry in entries.values()} == {owner_a, owner_b}
    assert {entry["result"]["content"] for entry in entries.values()} == {
        "TENANT-SECRET-BODY-1",
        "TENANT-SECRET-BODY-2",
    }

    for search, own_body, other_body in (
        (search_a, "TENANT-SECRET-BODY-1", "TENANT-SECRET-BODY-2"),
        (search_b, "TENANT-SECRET-BODY-2", "TENANT-SECRET-BODY-1"),
    ):
        assert search["success"] is True
        assert search["result_count"] == 1
        assert search["cache_entries"] == 1
        assert search["searched_entries"] == 1
        serialized = json.dumps(search, ensure_ascii=False)
        assert own_body in serialized and other_body not in serialized
    assert search_local["result_count"] == 0
    assert search_local["cache_entries"] == 0
    assert search_local["searched_entries"] == 0
    assert "TENANT-SECRET-BODY" not in json.dumps(search_local, ensure_ascii=False)


def test_legacy_cache_entries_without_owner_are_local_only(isolated_cache, monkeypatch):
    store = fetch_cache.PersistentFetchCache(isolated_cache)
    legacy_entry = {
        "stored_at": time.time(),
        "result": {
            "success": True,
            "url": "https://example.test/legacy",
            "mode": "get",
            "content": "LEGACY-ONLY-BODY-XYZ",
        },
    }
    isolated_cache.write_text(
        json.dumps({"version": fetch_cache.PERSISTENCE_VERSION, "entries": {store.key_for("legacy"): legacy_entry}}),
        encoding="utf-8",
    )
    with _as_owner(auth.token_owner("token-a")):
        hidden = mcp_server.smart3w_cache_search("LEGACY-ONLY-BODY-XYZ")
    with _as_owner(auth.OWNER_LOCAL):
        visible = mcp_server.smart3w_cache_search("LEGACY-ONLY-BODY-XYZ")
    assert hidden["success"] is True
    assert hidden["result_count"] == 0 and hidden["cache_entries"] == 0
    assert visible["success"] is True
    assert visible["result_count"] == 1 and visible["cache_entries"] == 1
    assert "LEGACY-ONLY-BODY-XYZ" in json.dumps(visible, ensure_ascii=False)


def test_invalid_explicit_owner_entry_is_rejected(tmp_path):
    cache = tmp_path / "invalid-owner.json"
    store = fetch_cache.PersistentFetchCache(cache)
    payload = {"success": True, "url": "https://example.test/x", "content": "body"}
    assert store.put("key", payload, owner="") is False
    entries = store.snapshot_entries()
    assert entries == {}


def test_crawl_worker_threads_write_cache_into_callers_tenant_bucket(isolated_cache, monkeypatch):
    owner_a = auth.token_owner("token-a")
    owner_b = auth.token_owner("token-b")
    calls: list[str] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(target)
        return {"success": True, "url": target, "mode": mode, "content": "TENANT-A-CRAWL-BODY"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    monkeypatch.setattr(mcp_server, "url_policy_error", lambda *args, **kwargs: None)
    url = "https://tenant-a.example/page"
    with _as_owner(owner_a):
        result = mcp_server.smart3w_crawl(urls=[url], mode="get", timeout=5, respect_robots=False)
        own_search = mcp_server.smart3w_cache_search("TENANT-A-CRAWL-BODY")
    with _as_owner(owner_b):
        other_search = mcp_server.smart3w_cache_search("TENANT-A-CRAWL-BODY")

    assert result["success"] is True and result["succeeded"] == 1
    assert calls == [url]
    store = fetch_cache.PersistentFetchCache(isolated_cache)
    entries = store.snapshot_entries()
    assert len(entries) == 1
    assert next(iter(entries.values()))["owner"] == owner_a
    assert own_search["result_count"] == 1
    assert other_search["result_count"] == 0 and other_search["cache_entries"] == 0


def test_background_job_restores_job_owner_context(monkeypatch):
    monkeypatch.setattr(mcp_server, "_persist_jobs_locked", lambda: None)
    seen: list[str] = []

    def job_target():
        seen.append(auth.current_owner())
        return {"success": True, "owner": auth.current_owner()}

    job = mcp_server._new_job("tenant-background")
    try:
        mcp_server._run_job(job, job_target)
        assert job["status"] == "completed"
        assert seen == ["tenant-background"]
        assert job["result"]["owner"] == "tenant-background"
        assert auth.current_owner() == auth.OWNER_LOCAL
    finally:
        with mcp_server.JOBS_LOCK:
            mcp_server.JOBS.pop(job["job_id"], None)


def test_robots_policy_is_part_of_fetch_cache_key(isolated_cache, monkeypatch):
    owner = auth.token_owner("token-a")
    calls: list[int] = []

    def fake_fetch(target, mode, compress, timeout, **kwargs):
        calls.append(1)
        return {"success": True, "url": target, "mode": mode, "content": f"BODY-{len(calls)}"}

    monkeypatch.setattr(mcp_server, "_do_fetch_file", fake_fetch)
    monkeypatch.setattr(mcp_server.ROBOTS_CHECKER, "allows", lambda url: True)
    url = "https://example.test/robots-policy"
    with _as_owner(owner):
        off = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=False)
        on = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=True)
        on_again = mcp_server._run_fetch_file(url, "get", True, 5, 0, 0, respect_robots=True)
    assert off["content"] == "BODY-1"
    assert on["content"] == "BODY-2"
    assert on_again["content"] == "BODY-2" and on_again.get("cached") is True
    assert len(calls) == 2
