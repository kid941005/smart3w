"""第2批搜索回归：融合空结果/低置信缓存与 auto 回退标记。"""

from __future__ import annotations

import mcp_server
import smart3w_core as core
import smart3w_mcp_tools.search as search_mod
from smart3w_fetch_utils import TTLCache
from smart3w_provider_health import ProviderHealthStore
from smart3w_search_providers import ProviderError

_GOOD_ROWS = {
    "tavily": ("Asynchronous Rust runtime tutorial", "Explore concurrent tasks with practical code samples"),
    "brave": ("Understanding Rust async functions", "Detailed look at runtime scheduling for beginners"),
    "exa": ("Async runtime patterns in Rust", "Patterns for concurrent execution in Rust"),
}


def _row(provider: str, url: str) -> dict:
    title, snippet = _GOOD_ROWS[provider]
    return {
        "title": title,
        "url": url,
        "snippet": snippet,
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _isolate(monkeypatch) -> ProviderHealthStore:
    store = ProviderHealthStore(path="")
    monkeypatch.setattr(core, "get_provider_health_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(core, "_intended_search_access_mode", lambda name, requested: "anonymous")
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)
    return store


def test_fusion_results_all_filtered_out_is_failure_not_cached_empty(monkeypatch):
    _isolate(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily", "brave"], []))

    def fake_external(name, *args, **kwargs):
        # 原始结果存在但域名不符合查询操作符 site:example.com，最终被 finalize 过滤为空。
        return [_row(name, f"https://{name}.other.test/page")]

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("rust async runtime site:example.com", count=5, provider="multi", fusion_mode="balanced")
    assert out["success"] is False
    assert out["results"] == [] and out["result_count"] == 0
    assert out["low_confidence"] is True
    assert out["search_quality"]["low_confidence"] is True
    assert out["error"]
    assert out["fallback_used"] is False


def test_fusion_success_exposes_top_level_quality_and_access_mode(monkeypatch):
    _isolate(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily", "brave"], []))
    shared_url = "https://example.com/shared"
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: [_row(name, shared_url)],
    )
    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")
    assert out["success"] is True and out["result_count"] == 1
    assert out["low_confidence"] is False
    assert out["search_quality"]["low_confidence"] is False
    assert out["search_quality"]["average_score"] > 0
    assert out["access_mode"] in ("anonymous", "mixed")
    assert out["fusion"]["low_confidence"] is False


def test_top_level_low_confidence_and_empty_results_skip_search_cache(monkeypatch):
    monkeypatch.setattr(mcp_server, "SEARCH_CACHE", TTLCache(ttl=300, max_size=64))
    with search_mod._SEARCH_FLIGHT_LOCK:
        search_mod._SEARCH_FLIGHTS.clear()
    calls: list[str] = []
    payloads = {
        "batch2-low-confidence": {
            "success": True,
            "query": "batch2-low-confidence",
            "low_confidence": True,
            "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}],
            "result_count": 1,
        },
        "batch2-empty": {
            "success": True,
            "query": "batch2-empty",
            "low_confidence": False,
            "results": [],
            "result_count": 0,
        },
    }

    def fake_search(query, *args, **kwargs):
        calls.append(query)
        return dict(payloads[query])

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    try:
        for query in ("batch2-low-confidence", "batch2-empty"):
            first = mcp_server.smart3w_search(query, 3)
            second = mcp_server.smart3w_search(query, 3)
            assert first["success"] is True
            assert second.get("cached") is not True
        assert calls.count("batch2-low-confidence") == 2
        assert calls.count("batch2-empty") == 2
    finally:
        with search_mod._SEARCH_FLIGHT_LOCK:
            search_mod._SEARCH_FLIGHTS.clear()


def test_auto_fallback_used_reflects_actual_chain_position(monkeypatch):
    _isolate(monkeypatch)
    chain = ["exa", "brave"]
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))
    calls: list[str] = []

    def fake_external(name, *args, **kwargs):
        calls.append(name)
        if name == "exa":
            raise ProviderError("temporary upstream failure", code="HTTP_503", status=503, retryable=True)
        return [_row(name, "https://example.com/brave")]

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("rust async runtime", count=5, provider="auto")
    assert out["success"] is True and out["provider"] == "brave"
    assert calls == ["exa", "brave"]
    assert out["fallback_used"] is True

    calls.clear()
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: calls.append(name) or [_row(name, f"https://example.com/{name}")],
    )
    primary = core.search_web("rust async runtime", count=5, provider="auto")
    assert primary["success"] is True and primary["provider"] == "exa"
    assert calls == ["exa"]
    assert primary["fallback_used"] is False
