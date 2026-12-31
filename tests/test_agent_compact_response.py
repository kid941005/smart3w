"""Agent-facing compact search contract: projection, trust marker, cache and budget."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402
import smart3w_mcp_tools.search as search_mod  # noqa: E402
from smart3w_mcp_boundary import wrap_mcp_tool_output  # noqa: E402
from smart3w_rank import to_public_response, to_public_result  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(mcp_server, "SEARCH_CACHE", mcp_server.TTLCache(ttl=300, max_size=64))
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()
    yield
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()


def _rows(n: int = 10) -> list[dict]:
    return [
        {
            "title": f"压电风扇 厂商观察 {i}",
            "url": f"https://news{i}.example.cn/industry/piezo-{i}",
            "site_name": f"行业媒体{i}",
            "published_at": "2026-05-29T08:00:00+08:00" if i == 0 else "",
            "provider": "deepseek",
            "snippet": ("压电风扇散热技术与厂商进展 " * 25) + str(i),
            "summary": "重复摘要不应进入 compact",
            "content": f"PROVIDER-BODY-{i}",
            "rerank_score": round(2.9 - i * 0.1, 3),
            "score": 2.9,
            "rank_breakdown": {"secret_heavy": "x" * 1000},
            "search_quality": {"score": 0.9},
            "rank_reason": "internal reason",
            "extra": {"internal": True},
        }
        for i in range(n)
    ]


def _payload(query: str, n: int = 10) -> dict:
    rows = _rows(n)
    return {
        "success": True,
        "query": query,
        "provider": "deepseek",
        "provider_requested": "deepseek",
        "providers_succeeded": ["deepseek"],
        "engine": "deepseek",
        "result_count": len(rows),
        "results": rows,
        "low_confidence": False,
        "params": {"provider": "deepseek", "count": n},
        "search_quality": {"low_quality": False, "flags": []},
        "rank_reason": "top-level diagnostic",
    }


def test_compact_projection_read_top_and_boundary_marker(monkeypatch):
    monkeypatch.setattr(mcp_server, "search_web", lambda *a, **k: _payload("压电风扇"))
    out = mcp_server.smart3w_search("压电风扇", 10, read_top=2, content_max_chars=5)
    assert out["success"] and out["response_mode"] == "compact"
    assert out["result_count"] == 10
    assert [row["url"] for row in out["results"]] == [row["url"] for row in _rows()]
    assert [row.get("content") for row in out["results"][:2]] == ["PROVI", "PROVI"]
    assert all("content" not in row for row in out["results"][2:])
    allowed = {"title", "url", "site_name", "published_at", "provider", "snippet", "rerank_score", "duplicates", "content", "trust"}
    for row in out["results"]:
        assert set(row) <= allowed
        assert row["trust"] == "untrusted"
        assert len(row["snippet"]) <= 300
        assert "untrusted-web-content" not in row["title"] and "untrusted-web-content" not in row["snippet"]
        for removed in ("rank_breakdown", "search_quality", "rank_reason", "summary", "extra"):
            assert removed not in row
    top_allowed = {"success", "query", "provider", "provider_requested", "providers_succeeded", "result_count", "results", "cached", "cache_age_seconds", "low_confidence", "truncated", "has_more", "response_mode", "error", "error_code"}
    assert set(out) <= top_allowed
    assert out["cached"] is False and out["truncated"] is False and out["has_more"] is False
    assert "resultMeta" not in out and "params" not in out and "search_quality" not in out
    compact_json = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    assert len(compact_json) <= 12000
    wrapped = wrap_mcp_tool_output(out)
    assert wrapped["results"][0]["title"] == out["results"][0]["title"]
    assert wrapped["results"][0]["snippet"] == out["results"][0]["snippet"]
    assert wrapped["results"][0]["content"] == "PROVI"
    assert wrapped["results"][0]["trust"] == "untrusted"


def test_full_and_debug_keep_all_diagnostic_fields(monkeypatch):
    monkeypatch.setattr(mcp_server, "search_web", lambda *a, **k: _payload("压电风扇"))
    full = mcp_server.smart3w_search("压电风扇", 10, response_mode="full")
    debug = mcp_server.smart3w_search("压电风扇", 10, response_mode="debug")
    for out in (full, debug):
        assert out["params"]["provider"] == "deepseek"
        assert out["search_quality"]["low_quality"] is False
        assert out["resultMeta"]["engineUsed"] == "deepseek"
        assert out["results"][0]["rank_breakdown"] == {"secret_heavy": "x" * 1000}
        assert out["results"][0]["search_quality"] == {"score": 0.9}
        assert out["results"][0]["rank_reason"] == "internal reason"
        assert out["results"][0]["summary"] == "重复摘要不应进入 compact"
        assert out["results"][0]["score"] == 2.9
        assert out["results"][0]["trust"] == "untrusted"
        assert "raw" in out["results"][0]["rank_reason"] or out["results"][0]["rank_reason"] == "internal reason"
    assert "cached" not in full  # fresh full response retains legacy shape
    assert len(full["results"]) == 10 and len(debug["results"]) == 10


def test_response_mode_is_post_cache_projection(monkeypatch):
    calls = []

    def fake_search(*args, **kwargs):
        calls.append(kwargs)
        return _payload("cache-mode-query")

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    compact = mcp_server.smart3w_search("cache-mode-query", 10)
    full = mcp_server.smart3w_search("cache-mode-query", 10, response_mode="full")
    debug = mcp_server.smart3w_search("cache-mode-query", 10, response_mode="debug")
    assert len(calls) == 1
    assert compact["cached"] is False
    assert full["cached"] is True and full["resultMeta"]["failureReason"] is None
    assert debug["cached"] is True and "rank_breakdown" in debug["results"][0]
    assert all("rank_breakdown" not in row for row in compact["results"])
    assert all(call.get("response_mode") is None for call in calls)  # never forwarded upstream


def test_total_budget_drops_whole_tail_and_marks_truncated(monkeypatch):
    monkeypatch.setattr(mcp_server, "search_web", lambda *a, **k: _payload("budget-query"))
    full = mcp_server.smart3w_search("budget-query", 10, response_mode="full")
    compact = mcp_server.smart3w_search("budget-query", 10, max_total_chars=1200)
    assert compact["truncated"] is True and compact["has_more"] is True
    assert 0 < compact["result_count"] < 10
    assert compact["result_count"] == len(compact["results"])
    assert [row["url"] for row in compact["results"]] == [row["url"] for row in full["results"][: compact["result_count"]]]
    assert len(json.dumps(compact, ensure_ascii=False, separators=(",", ":"))) <= 1200


def test_projection_helpers_omit_empty_fields_and_accumulate_duplicates_marker():
    base = {"title": "T", "url": "https://example.com/", "summary": "", "content": "", "duplicates": 2, "provider": "deepseek"}
    compact = to_public_result(base, "compact", index=0, read_top=3)
    assert compact == {"title": "T", "url": "https://example.com/", "provider": "deepseek", "duplicates": 2, "trust": "untrusted"}
    assert base == {"title": "T", "url": "https://example.com/", "summary": "", "content": "", "duplicates": 2, "provider": "deepseek"}
    assert to_public_response({}, "full")["results"] == []
    with pytest.raises(ValueError):
        to_public_result(base, "unknown")


def test_invalid_response_mode_and_budget_are_rejected_before_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server, "search_web", lambda *a, **k: calls.append(1) or _payload("invalid-mode"))
    for kwargs in ({"response_mode": "raw"}, {"max_total_chars": 0}, {"max_total_chars": True}):
        out = mcp_server.smart3w_search("invalid-mode", 10, **kwargs)
        assert out["success"] is False and out["error_code"] == "INVALID_ARGUMENT"
    assert calls == []
