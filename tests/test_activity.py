"""轻量活动轨迹单元与集成测试（离线，所有 provider 均 monkeypatch）。"""

from __future__ import annotations

import gzip
import json
import threading
import time
import uuid

import pytest

import mcp_server
import smart3w_activity as activity
import smart3w_core as core
from smart3w_auth import current_owner
from smart3w_mcp_tools import search as search_mod
from smart3w_provider_health import ProviderHealthStore
from smart3w_search_providers import ProviderError

_ENV_KEYS = (
    "SMART3W_ACTIVITY_MAX_ENTRIES",
    "SMART3W_ACTIVITY_MAX_BYTES",
    "SMART3W_ACTIVITY_LOG",
    "SMART3W_ACTIVITY_LOG_MAX_BYTES",
    "SMART3W_ACTIVITY_LOG_MAX_ARCHIVES",
    "SMART3W_SEARCH_PROVIDER",
    "SMART3W_SEARCH_FALLBACKS",
)

_CALL_KEYS = {
    "id",
    "timestamp",
    "kind",
    "name",
    "owner",
    "status",
    "resultCount",
    "latencyMs",
    "cached",
    "provider",
    "queryPreview",
    "queryLength",
    "errorCode",
    "category",
}
_ENGINE_KEYS = {
    "id",
    "timestamp",
    "kind",
    "name",
    "provider",
    "callId",
    "owner",
    "status",
    "resultCount",
    "latencyMs",
    "cached",
    "category",
    "errorCode",
    "phase",
}


@pytest.fixture(autouse=True)
def _isolated_activity(monkeypatch):
    for name in _ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    activity.reset_activity()
    yield
    activity.reset_activity()


def _unique_query(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex}"


def _good_row(provider: str, query: str = "rust async runtime") -> dict:
    return {
        "title": f"Understanding {query} async functions",
        "url": f"https://{provider}.example/page",
        "snippet": f"Detailed {query} scheduling for beginners with practical examples of concurrent tasks",
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _template_row(provider: str) -> dict:
    return {
        "title": "Just a moment",
        "url": "https://template.example/a",
        "snippet": "Access Denied",
        "content": "rust async runtime guide with detailed notes",
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _fusion_row(provider: str, url: str) -> dict:
    return {
        "title": f"Rust async runtime {provider}",
        "url": url,
        "snippet": f"Rust async runtime guide from {provider} with concurrent examples",
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _call_records(snap: dict) -> list[dict]:
    return [item for item in snap["recent"] if item["kind"] == "call"]


def _engine_records(snap: dict) -> list[dict]:
    return [item for item in snap["recent"] if item["kind"] == "engine"]


# ---------------------------------------------------------------------------
# 存储、配置与有界性
# ---------------------------------------------------------------------------


def test_default_config_and_snapshot_shape():
    snap = activity.activity_snapshot()
    assert snap["enabled"] is True
    assert snap["capacity"] == 256
    assert snap["maxBytes"] == 131072
    assert snap["storedCount"] == 0
    assert snap["droppedCount"] == 0
    assert snap["totals"] == {
        "calls": 0,
        "engines": 0,
        "byStatus": {"ok": 0, "empty": 0, "failed": 0, "cached": 0},
        "byProvider": {},
    }
    assert snap["recent"] == []
    assert json.loads(json.dumps(snap)) == snap


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "1.5", "", "nan"])
def test_invalid_env_falls_back_to_defaults(monkeypatch, raw):
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_ENTRIES", raw)
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_BYTES", raw)
    activity.reset_activity()
    snap = activity.activity_snapshot()
    assert snap["capacity"] == 256
    assert snap["maxBytes"] == 131072


def test_env_config_overrides(monkeypatch):
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_ENTRIES", "7")
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_BYTES", "4096")
    activity.reset_activity()
    snap = activity.activity_snapshot()
    assert snap["capacity"] == 7
    assert snap["maxBytes"] == 4096


def test_entry_capacity_evicts_oldest_and_tracks_dropped(monkeypatch):
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_ENTRIES", "3")
    activity.reset_activity()
    for index in range(5):
        with activity.activity_call(f"query-{index}", owner="core") as call:
            call.finish(status="ok", result_count=1, latency_ms=1)
    snap = activity.activity_snapshot(limit=10)
    assert snap["storedCount"] == 3
    assert snap["droppedCount"] == 2
    assert [item["queryPreview"] for item in snap["recent"]] == [
        "query-2",
        "query-3",
        "query-4",
    ]
    assert snap["totals"]["calls"] == 5
    assert snap["totals"]["byStatus"]["ok"] == 5


def test_byte_capacity_evicts_oldest_and_single_oversized_record(monkeypatch):
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_ENTRIES", "100")
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_BYTES", "600")
    activity.reset_activity()
    for index in range(6):
        with activity.activity_call(f"byte-query-{index}", owner="core") as call:
            call.finish(status="ok", result_count=1, latency_ms=1)
    snap = activity.activity_snapshot(limit=10)
    assert 0 < snap["storedCount"] < 6
    assert snap["droppedCount"] == 6 - snap["storedCount"]
    total = sum(
        len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) for item in snap["recent"]
    )
    assert total <= 600
    # 单条记录本身超过字节上限时也不能留存，并计入 droppedCount。
    activity.reset_activity()
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_BYTES", "10")
    activity.reset_activity()
    with activity.activity_call("oversized", owner="core") as call:
        call.finish(status="ok", result_count=1, latency_ms=1)
    snap = activity.activity_snapshot()
    assert snap["storedCount"] == 0
    assert snap["droppedCount"] == 1
    assert snap["totals"]["calls"] == 1


def test_snapshot_limit_validation_and_slicing():
    for index in range(5):
        with activity.activity_call(f"limit-{index}", owner="core") as call:
            call.finish(status="ok", result_count=1, latency_ms=1)
    assert [item["queryPreview"] for item in activity.activity_snapshot(limit=2)["recent"]] == [
        "limit-3",
        "limit-4",
    ]
    assert activity.activity_snapshot(limit=0)["recent"] == []
    assert len(activity.activity_snapshot(limit=-5)["recent"]) == 5
    assert len(activity.activity_snapshot(limit=True)["recent"]) == 5


def test_thread_safety_concurrent_calls_and_engines(monkeypatch):
    monkeypatch.setenv("SMART3W_ACTIVITY_MAX_ENTRIES", "1000")
    activity.reset_activity()
    errors: list[BaseException] = []

    def worker(worker_id: int) -> None:
        try:
            for index in range(30):
                with activity.activity_call(f"thread-{worker_id}-{index}", owner="core") as call:
                    activity.record_engine("tavily", status="ok", result_count=2, latency_ms=1)
                    call.finish(status="ok", result_count=2, latency_ms=1)
        except BaseException as exc:  # pragma: no cover - 测试失败时暴露线程异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    snap = activity.activity_snapshot(limit=0)
    assert snap["totals"]["calls"] == 240
    assert snap["totals"]["engines"] == 240
    assert snap["totals"]["byProvider"]["tavily"]["ok"] == 240
    assert snap["storedCount"] == 480
    assert snap["droppedCount"] == 0
    recent = activity.activity_snapshot(limit=500)["recent"]
    ids = [item["id"] for item in recent]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------------------
# 摘要脱敏与字段白名单
# ---------------------------------------------------------------------------


def test_no_body_or_secret_leak_in_records(monkeypatch):
    env_secret = "TEST_ENV_SECRET_BETA_98765"
    monkeypatch.setenv("TAVILY_API_KEY", env_secret)
    secret = "TEST_QUERY_SECRET_ALPHA_12345"
    long_body = "BODY_SENTINEL_" + "y" * 200
    query = f"find api_key={secret} {env_secret} " + "x" * 120 + " " + long_body
    with activity.activity_call(query, owner="mcp") as call:
        activity.record_engine(
            "tavily",
            status="failed",
            result_count=0,
            latency_ms=12,
            error=ProviderError(
                f"boom {secret} Authorization: Bearer {secret}",
                code="sk-leak",
                status=401,
            ),
        )
        call.finish(
            status="failed",
            result_count=0,
            latency_ms=20,
            error=RuntimeError(f"key={secret} body={long_body}"),
        )
    snap = activity.activity_snapshot(limit=10)
    text = json.dumps(snap, ensure_ascii=False)
    for forbidden in (secret, env_secret, long_body, "BODY_SENTINEL", "boom"):
        assert forbidden not in text
    call_record = _call_records(snap)[0]
    assert len(call_record["queryPreview"]) <= 80
    assert call_record["queryLength"] == len(query)
    assert call_record["status"] == "failed"
    assert call_record["errorCode"] == "RuntimeError"
    assert set(call_record) == _CALL_KEYS
    engine_record = _engine_records(snap)[0]
    assert engine_record["status"] == "failed"
    assert engine_record["category"] == "auth"
    assert engine_record["errorCode"] == "ProviderError"
    assert set(engine_record) == _ENGINE_KEYS


def test_result_content_is_never_stored():
    payload = {
        "success": True,
        "provider": "searxng",
        "result_count": 1,
        "results": [
            {
                "title": "TITLE_SENTINEL",
                "url": "https://example.com/URL_SENTINEL",
                "snippet": "SNIPPET_SENTINEL",
                "content": "CONTENT_SENTINEL",
            }
        ],
    }
    with activity.activity_call("summary only", owner="mcp") as call:
        call.finish_from_result(payload)
    text = json.dumps(activity.activity_snapshot(limit=10), ensure_ascii=False)
    for forbidden in (
        "TITLE_SENTINEL",
        "URL_SENTINEL",
        "SNIPPET_SENTINEL",
        "CONTENT_SENTINEL",
    ):
        assert forbidden not in text
    record = _call_records(activity.activity_snapshot(limit=10))[0]
    assert record["status"] == "ok"
    assert record["resultCount"] == 1
    assert record["provider"] == "searxng"


def test_query_preview_truncates_and_redacts():
    long_query = "q" * 200
    with activity.activity_call(long_query, owner="core") as call:
        call.finish(status="ok", result_count=1, latency_ms=1)
    record = activity.activity_snapshot(limit=5)["recent"][-1]
    assert len(record["queryPreview"]) == 80
    assert record["queryPreview"].endswith("…")
    assert record["queryLength"] == 200
    with activity.activity_call("api_key=TEST_PREVIEW_SECRET_GAMMA", owner="core") as call:
        call.finish(status="ok", result_count=1, latency_ms=1)
    preview = activity.activity_snapshot(limit=5)["recent"][-1]["queryPreview"]
    assert "TEST_PREVIEW_SECRET_GAMMA" not in preview


# ---------------------------------------------------------------------------
# 状态分类与上下文
# ---------------------------------------------------------------------------


def test_engine_status_classification_ok_empty_failed():
    with activity.activity_call("status probe", owner="core") as call:
        activity.record_engine("searxng", status="ok", result_count=3, latency_ms=5)
        activity.record_engine("tavily", status="empty", result_count=0, latency_ms=4)
        activity.record_engine(
            "brave",
            status="failed",
            result_count=0,
            latency_ms=6,
            error=ProviderError("boom", code="PROVIDER_ERROR", status=503),
        )
        activity.record_engine(
            "exa",
            status="failed",
            result_count=0,
            latency_ms=7,
            error=ProviderError("nope", code="HTTP_401", status=401),
        )
        activity.record_engine(
            "deepseek",
            status="failed",
            result_count=0,
            latency_ms=8,
            error=ProviderError("slow", code="PROVIDER_TIMEOUT"),
        )
        call.finish(status="ok", result_count=3, latency_ms=10)
    snap = activity.activity_snapshot(limit=20)
    by_name = {item["name"]: item for item in _engine_records(snap)}
    assert by_name["searxng"]["status"] == "ok"
    assert by_name["searxng"]["resultCount"] == 3
    assert by_name["tavily"]["status"] == "empty"
    assert by_name["tavily"]["category"] is None
    assert by_name["tavily"]["errorCode"] is None
    assert by_name["brave"]["status"] == "failed"
    assert by_name["brave"]["category"] == "server_error"
    assert by_name["brave"]["errorCode"] == "PROVIDER_ERROR"
    assert by_name["exa"]["category"] == "auth"
    assert by_name["exa"]["errorCode"] == "HTTP_401"
    assert by_name["deepseek"]["category"] == "timeout"
    assert by_name["deepseek"]["errorCode"] == "PROVIDER_TIMEOUT"
    assert snap["totals"]["engines"] == 5
    assert snap["totals"]["calls"] == 1
    assert snap["totals"]["byStatus"] == {
        "ok": 2,
        "empty": 1,
        "failed": 3,
        "cached": 0,
    }
    assert snap["totals"]["byProvider"]["brave"] == {
        "ok": 0,
        "empty": 0,
        "failed": 1,
        "cached": 0,
    }
    call_record = _call_records(snap)[0]
    assert call_record["status"] == "ok"
    for item in _engine_records(snap):
        assert item["callId"] == call_record["id"]
        assert item["owner"] == "core"


def test_activity_call_exception_records_failed_and_reraises():
    secret = "TEST_EXCEPTION_SECRET_DELTA_123"
    with pytest.raises(RuntimeError, match="provider down"):
        with activity.activity_call("boom query", owner="core") as _call:
            raise RuntimeError(f"provider down {secret}")
    snap = activity.activity_snapshot(limit=10)
    record = _call_records(snap)[0]
    assert record["status"] == "failed"
    assert record["category"] == "unknown"
    assert record["errorCode"] == "RuntimeError"
    assert secret not in json.dumps(snap, ensure_ascii=False)


def test_cached_engine_attribution_and_cached_flag():
    with activity.activity_call("cache probe", owner="mcp") as call:
        activity.record_engine(
            "tavily",
            status="ok",
            result_count=2,
            latency_ms=0,
            cached=True,
            phase="cache",
        )
        call.finish(status="ok", result_count=2, latency_ms=0, cached=True, provider="tavily")
    snap = activity.activity_snapshot(limit=10)
    engine = _engine_records(snap)[0]
    assert engine["name"] == "tavily"
    assert engine["cached"] is True
    assert engine["phase"] == "cache"
    assert engine["status"] == "ok"
    call_record = _call_records(snap)[0]
    assert call_record["cached"] is True
    assert call_record["provider"] == "tavily"
    assert snap["totals"]["byStatus"]["cached"] == 2
    assert snap["totals"]["byProvider"]["tavily"]["cached"] == 1


# ---------------------------------------------------------------------------
# 可选 JSONL 持久化
# ---------------------------------------------------------------------------


def test_optional_jsonl_persistence_rotation_and_gzip(tmp_path, monkeypatch):
    log_path = tmp_path / "nested" / "activity.jsonl"
    monkeypatch.setenv("SMART3W_ACTIVITY_LOG", str(log_path))
    monkeypatch.setenv("SMART3W_ACTIVITY_LOG_MAX_BYTES", "320")
    monkeypatch.setenv("SMART3W_ACTIVITY_LOG_MAX_ARCHIVES", "2")
    activity.reset_activity()
    for index in range(8):
        with activity.activity_call(f"persist-query-{index}-" + "x" * 20, owner="core") as call:
            activity.record_engine("tavily", status="ok", result_count=1, latency_ms=1)
            call.finish(status="ok", result_count=1, latency_ms=1)
    assert log_path.is_file()
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines
    for record in lines:
        assert record["kind"] in ("call", "engine")
        assert set(record) <= (_CALL_KEYS | _ENGINE_KEYS)
    archives = sorted(log_path.parent.glob(log_path.name + ".*.gz"))
    assert 1 <= len(archives) <= 2
    for archive in archives:
        with gzip.open(archive, "rt", encoding="utf-8") as handle:
            content = handle.read()
        assert content.strip()
        for line in content.splitlines():
            parsed = json.loads(line)
            assert parsed["kind"] in ("call", "engine")
            assert set(parsed) <= (_CALL_KEYS | _ENGINE_KEYS)
    # 轮转后活动文件仍可继续追加。
    with activity.activity_call("after-rotation", owner="core") as call:
        call.finish(status="ok", result_count=1, latency_ms=1)
    assert "after-rotation" in log_path.read_text(encoding="utf-8")


def test_log_write_failure_does_not_affect_activity_or_search(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("SMART3W_ACTIVITY_LOG", str(blocker / "activity.jsonl"))
    activity.reset_activity()
    with activity.activity_call("log failure probe", owner="core") as call:
        activity.record_engine("tavily", status="ok", result_count=1, latency_ms=1)
        call.finish(status="ok", result_count=1, latency_ms=1)
    snap = activity.activity_snapshot(limit=10)
    assert snap["storedCount"] == 2
    assert snap["totals"]["calls"] == 1


def test_activity_recording_failure_does_not_break_search(monkeypatch):
    monkeypatch.setattr(
        core,
        "record_engine",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("activity boom")),
    )
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "engine": "searxng",
            "results": [_good_row("searxng")],
        },
    )
    out = core.search_web("rust async runtime", count=5, provider="searxng")
    assert out["success"] is True
    assert out["result_count"] == 1


# ---------------------------------------------------------------------------
# core 集成：单源 fallback、空结果、低质回退、异常语义
# ---------------------------------------------------------------------------


def test_core_fallback_chain_records_statuses_without_raw_error(monkeypatch):
    secret = "TEST_UPSTREAM_SECRET_EPSILON_123"
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng", "brave"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": False,
            "error": f"upstream boom {secret}",
            "error_code": "TIMEOUT",
        },
    )
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: [_good_row(name)],
    )
    out = core.search_web("rust async runtime", count=5, provider="priority")
    assert out["success"] is True
    assert out["provider"] == "brave"
    snap = activity.activity_snapshot(limit=20)
    calls = _call_records(snap)
    assert len(calls) == 1
    call_record = calls[0]
    assert call_record["owner"] == current_owner()
    assert call_record["status"] == "ok"
    assert call_record["provider"] == "brave"
    assert call_record["resultCount"] == 1
    engines = _engine_records(snap)
    assert [(item["name"], item["status"]) for item in engines] == [
        ("searxng", "failed"),
        ("brave", "ok"),
    ]
    searxng = engines[0]
    assert searxng["category"] == "timeout"
    assert searxng["errorCode"] == "TIMEOUT"
    assert searxng["callId"] == call_record["id"]
    assert engines[1]["resultCount"] == 1
    assert engines[1]["callId"] == call_record["id"]
    text = json.dumps(snap, ensure_ascii=False)
    assert secret not in text
    assert "upstream boom" not in text


def test_core_empty_provider_records_empty_not_failed(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["brave"], []))
    monkeypatch.setattr(core, "search_external", lambda *args, **kwargs: [])
    out = core.search_web("rust async runtime", count=5, provider="priority")
    assert out["success"] is False
    snap = activity.activity_snapshot(limit=10)
    engines = _engine_records(snap)
    assert len(engines) == 1
    assert engines[0]["name"] == "brave"
    assert engines[0]["status"] == "empty"
    assert engines[0]["resultCount"] == 0
    assert engines[0]["category"] is None
    call_record = _call_records(snap)[0]
    assert call_record["status"] == "failed"


def test_core_low_quality_fallback_records_both_engines_ok(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["exa", "brave"], []))
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: [_template_row(name) if name == "exa" else _good_row(name)],
    )
    out = core.search_web("rust async runtime", count=5, provider="priority")
    assert out["success"] is True
    assert out["provider"] == "brave"
    engines = _engine_records(activity.activity_snapshot(limit=10))
    assert [(item["name"], item["status"], item["resultCount"]) for item in engines] == [
        ("exa", "ok", 1),
        ("brave", "ok", 1),
    ]


def test_core_provider_exception_records_failed_and_preserves_exception(monkeypatch):
    secret = "TEST_PROVIDER_SECRET_ZETA_123"

    def boom(*args, **kwargs):
        raise RuntimeError(f"provider exploded {secret}")

    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng"], []))
    monkeypatch.setattr(core, "_search_searxng", boom)
    with pytest.raises(RuntimeError, match="provider exploded"):
        core.search_web("rust async runtime", count=5, provider="searxng")
    snap = activity.activity_snapshot(limit=10)
    engines = _engine_records(snap)
    assert len(engines) == 1
    assert engines[0]["name"] == "searxng"
    assert engines[0]["status"] == "failed"
    assert engines[0]["category"] == "unknown"
    assert engines[0]["errorCode"] == "RuntimeError"
    call_record = _call_records(snap)[0]
    assert call_record["status"] == "failed"
    assert call_record["errorCode"] == "RuntimeError"
    assert secret not in json.dumps(snap, ensure_ascii=False)


# ---------------------------------------------------------------------------
# MCP 集成：缓存命中、单飞跟随、无重复 call
# ---------------------------------------------------------------------------


def test_mcp_cache_hit_records_original_provider_cached(monkeypatch):
    query = _unique_query("activity cache probe")
    calls: list[object] = []
    payload = {
        "success": True,
        "query": query,
        "provider": "searxng",
        "engine": "searxng",
        "results": [{"title": "t", "url": "https://example.com/cache", "snippet": "s"}],
        "result_count": 1,
        "search_quality": {"low_quality": False, "low_confidence": False},
    }
    monkeypatch.setattr(
        mcp_server,
        "search_web",
        lambda *args, **kwargs: calls.append(args) or payload,
    )
    first = mcp_server.smart3w_search(query, 5)
    second = mcp_server.smart3w_search(query, 5)
    assert len(calls) == 1
    assert first["success"] is True
    assert second["cached"] is True
    snap = activity.activity_snapshot(limit=20)
    calls_recorded = _call_records(snap)
    assert len(calls_recorded) == 2
    first_call, second_call = calls_recorded
    assert first_call["owner"] == current_owner() and first_call["cached"] is False
    assert second_call["owner"] == current_owner() and second_call["cached"] is True
    cached_engines = [item for item in _engine_records(snap) if item["cached"] is True]
    assert len(cached_engines) == 1
    engine = cached_engines[0]
    assert engine["name"] == "searxng"
    assert engine["phase"] == "cache"
    assert engine["status"] == "ok"
    assert engine["resultCount"] == 1
    assert engine["callId"] == second_call["id"]
    assert snap["totals"]["byProvider"]["searxng"]["cached"] == 1


def test_mcp_validation_failure_records_failed_call_and_redacts_query():
    secret = "TEST_VALIDATION_SECRET_ETA_123"
    out = mcp_server.smart3w_search(f"secret query api_key={secret}", count=0)
    assert out["success"] is False
    assert out["error_code"] == "INVALID_ARGUMENT"
    snap = activity.activity_snapshot(limit=10)
    calls = _call_records(snap)
    assert len(calls) == 1
    record = calls[0]
    assert record["owner"] == current_owner()
    assert record["status"] == "failed"
    assert record["errorCode"] == "INVALID_ARGUMENT"
    assert len(record["queryPreview"]) <= 80
    assert secret not in json.dumps(snap, ensure_ascii=False)
    assert _engine_records(snap) == []


def test_mcp_and_core_share_one_call_without_duplicate(monkeypatch):
    query = _unique_query("activity nodup probe")
    row = _good_row("searxng", query=query)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "engine": "searxng",
            "instance": "https://searx.example",
            "results": [row],
            "result_count": 1,
        },
    )
    out = mcp_server.smart3w_search(query, count=5, provider="searxng")
    assert out["success"] is True
    snap = activity.activity_snapshot(limit=20)
    calls = _call_records(snap)
    assert len(calls) == 1
    call_record = calls[0]
    assert call_record["owner"] == current_owner()
    assert call_record["status"] == "ok"
    engines = _engine_records(snap)
    assert len(engines) == 1
    assert engines[0]["name"] == "searxng"
    assert engines[0]["status"] == "ok"
    assert engines[0]["callId"] == call_record["id"]
    assert engines[0]["owner"] == current_owner()


def test_mcp_singleflight_follower_records_reused_engine(monkeypatch):
    query = _unique_query("activity singleflight probe")
    started = threading.Event()
    release = threading.Event()
    payload = {
        "success": True,
        "query": query,
        "provider": "tavily",
        "engine": "tavily",
        "results": [{"title": "t", "url": "https://example.com/sf", "snippet": "s"}],
        "result_count": 1,
        "search_quality": {"low_quality": False, "low_confidence": False},
    }

    def fake_search_web(*args, **kwargs):
        started.set()
        release.wait(3.0)
        return payload

    monkeypatch.setattr(mcp_server, "search_web", fake_search_web)
    results: list[dict] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(mcp_server.smart3w_search(query, 3))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    leader = threading.Thread(target=run)
    leader.start()
    assert started.wait(2.0)
    # 等待 leader 登记 in-flight 后启动 follower。
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with search_mod._SEARCH_FLIGHT_LOCK:
            flights = list(search_mod._SEARCH_FLIGHTS.values())
        if flights:
            break
        time.sleep(0.005)
    follower = threading.Thread(target=run)
    follower.start()
    while time.monotonic() < deadline:
        with search_mod._SEARCH_FLIGHT_LOCK:
            if any(flight.waiters >= 1 for flight in search_mod._SEARCH_FLIGHTS.values()):
                break
        time.sleep(0.005)
    release.set()
    leader.join(timeout=5)
    follower.join(timeout=5)
    assert errors == []
    assert len(results) == 2
    snap = activity.activity_snapshot(limit=30)
    calls = _call_records(snap)
    assert len(calls) == 2
    engines = _engine_records(snap)
    reused = [item for item in engines if item["phase"] == "singleflight"]
    assert len(reused) == 1
    assert reused[0]["name"] == "tavily"
    assert reused[0]["cached"] is True
    assert reused[0]["status"] == "ok"
    assert reused[0]["callId"] in {item["id"] for item in calls}


# ---------------------------------------------------------------------------
# fusion 并发初始尝试、top_up 与超时
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_health(monkeypatch) -> ProviderHealthStore:
    store = ProviderHealthStore(path="")
    monkeypatch.setattr(core, "get_provider_health_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(core, "_intended_search_access_mode", lambda name, requested: "anonymous")
    return store


def _patch_fusion(monkeypatch, chain, results):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "engine": "searxng",
            "results": results["searxng"](),
        },
    )
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: results[name](),
    )


def test_fusion_initial_and_top_up_attempts_attributed(monkeypatch, isolated_health):
    shared = "https://shared.example/page"
    results = {
        "searxng": lambda: [_fusion_row("searxng", shared)],
        "tavily": lambda: [_fusion_row("tavily", "https://tavily.example/page")],
        "brave": lambda: [_fusion_row("brave", "https://brave.example/page")],
        "exa": lambda: [_fusion_row("exa", shared)],
    }
    _patch_fusion(monkeypatch, ["searxng", "tavily", "brave", "exa"], results)
    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")
    assert out["success"] is True
    assert out["fusion"]["top_up"]["attempted"] == ["exa"]
    snap = activity.activity_snapshot(limit=30)
    calls = _call_records(snap)
    assert len(calls) == 1
    call_record = calls[0]
    engines = _engine_records(snap)
    by_name = {item["name"]: item for item in engines}
    assert set(by_name) == {"searxng", "tavily", "brave", "exa"}
    assert by_name["searxng"]["phase"] == "initial"
    assert by_name["tavily"]["phase"] == "initial"
    assert by_name["brave"]["phase"] == "initial"
    assert by_name["exa"]["phase"] == "top_up"
    for engine in engines:
        assert engine["status"] == "ok"
        assert engine["resultCount"] == 1
        assert engine["callId"] == call_record["id"]
    assert call_record["owner"] == current_owner()
    assert call_record["status"] == "ok"


def test_fusion_initial_and_top_up_failures_are_classified(monkeypatch, isolated_health):
    def failing(name, status, code="PROVIDER_ERROR"):
        def _raise():
            raise ProviderError(f"{name} failed with sk-test-fusion-1234567890", status=status, code=code)

        return _raise

    results = {
        "searxng": lambda: [_fusion_row("searxng", "https://searxng.example/page")],
        "tavily": failing("tavily", 429),
        "brave": lambda: [_fusion_row("brave", "https://brave.example/page")],
        "exa": failing("exa", 503),
    }
    _patch_fusion(monkeypatch, ["searxng", "tavily", "brave", "exa"], results)
    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")
    assert out["success"] is True
    assert out["fusion"]["top_up"]["attempted"] == ["exa"]
    snap = activity.activity_snapshot(limit=30)
    engines = _engine_records(snap)
    by_name = {item["name"]: item for item in engines}
    assert set(by_name) == {"searxng", "tavily", "brave", "exa"}
    assert by_name["searxng"]["status"] == "ok"
    assert by_name["brave"]["status"] == "ok"
    assert by_name["tavily"]["status"] == "failed"
    assert by_name["tavily"]["category"] == "rate_limit"
    assert by_name["tavily"]["phase"] == "initial"
    assert by_name["exa"]["status"] == "failed"
    assert by_name["exa"]["category"] == "server_error"
    assert by_name["exa"]["phase"] == "top_up"
    assert "sk-test-fusion-1234567890" not in json.dumps(snap, ensure_ascii=False)


def test_fusion_timeout_records_failed_once(monkeypatch, isolated_health):
    release = threading.Event()
    started_count = 0
    lock = threading.Lock()
    started = threading.Event()

    def blocking_searxng(*args, **kwargs):
        nonlocal started_count
        with lock:
            started_count += 1
            if started_count >= 3:
                started.set()
        release.wait(2.0)
        return {
            "success": True,
            "engine": "searxng",
            "results": [_fusion_row("searxng", "https://searxng.example/page")],
        }

    def blocking_external(name, *args, **kwargs):
        nonlocal started_count
        with lock:
            started_count += 1
            if started_count >= 3:
                started.set()
        release.wait(2.0)
        return [_fusion_row(name, f"https://{name}.example/page")]

    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng", "tavily", "brave"], []))
    monkeypatch.setattr(core, "_search_searxng", blocking_searxng)
    monkeypatch.setattr(core, "search_external", blocking_external)
    monkeypatch.setattr(core, "get_fusion_budget_seconds", lambda: 0.05)
    try:
        out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")
        assert started.wait(1.0)
        assert out["success"] is False
        snap = activity.activity_snapshot(limit=20)
        engines = _engine_records(snap)
        assert {item["name"] for item in engines} == {"searxng", "tavily", "brave"}
        for engine in engines:
            assert engine["status"] == "failed"
            assert engine["category"] == "timeout"
            assert engine["errorCode"] == "TIMEOUT"
            assert engine["phase"] == "initial"
    finally:
        release.set()
    time.sleep(0.1)
    # 后台线程稍后完成时，已记超时的尝试不重复记录。
    engines_after = _engine_records(activity.activity_snapshot(limit=20))
    assert len(engines_after) == 3


# ---------------------------------------------------------------------------
# doctor 摘要
# ---------------------------------------------------------------------------


def test_doctor_includes_activity_summary(monkeypatch, tmp_path):
    from smart3w_mcp_tools import doctor as doctor_mod

    class _FakeCache:
        @classmethod
        def from_env(cls, **kwargs: object) -> None:
            return None

    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "dependency report\n")
    monkeypatch.setattr(doctor_mod.srv, "provider_health_status", lambda: [])
    monkeypatch.setattr(doctor_mod.srv, "PersistentFetchCache", _FakeCache)
    monkeypatch.setattr(doctor_mod.srv, "get_runtime_setting", lambda key, default: default)
    monkeypatch.setattr("smart3w_cache_metrics.snapshot", lambda store: {"ok": True})
    monkeypatch.setattr("smart3w_rust.doctor", lambda: {"available": False, "mode": "missing"})
    with activity.activity_call("doctor activity probe", owner=current_owner()) as call:
        activity.record_engine("tavily", status="ok", result_count=1, latency_ms=1)
        call.finish(status="ok", result_count=1, latency_ms=1)
    out = doctor_mod.smart3w_doctor()
    assert out["success"] is True
    assert out["activity"]["enabled"] is True
    assert out["activity"]["storedCount"] == 2
    assert out["activity"]["recent"][-1]["queryPreview"] == "doctor activity probe"
    assert set(out["activity"]) >= {
        "enabled",
        "capacity",
        "maxBytes",
        "storedCount",
        "droppedCount",
        "totals",
        "recent",
    }
    text_out = doctor_mod.smart3w_doctor(format="text")
    assert text_out["success"] is True
    assert "doctor activity probe" not in str(text_out["diagnostics"])
