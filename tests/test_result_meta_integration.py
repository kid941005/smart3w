"""resultMeta 在核心与 MCP 搜索出口的接入回归。"""

from __future__ import annotations

import mcp_server
import smart3w_core as core
from smart3w_mcp_tools._server import _ServerProxy
from smart3w_provider_health import ProviderHealthStore
from smart3w_result_meta import RESULT_META_KEY


def _clear_search_env(monkeypatch) -> None:
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)


def test_core_single_source_success_carries_result_meta(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *a, **k: (["searxng"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *a, **k: {
            "success": True,
            "engine": "searxng",
            "instance": "https://searx.example",
            "results": [
                {
                    "title": "Understanding Rust async functions",
                    "url": "https://doc.rust-lang.org/book/ch16-00-concurrency.html",
                    "snippet": "Detailed look at runtime scheduling for beginners with practical examples of concurrent tasks",
                }
            ],
            "result_count": 1,
        },
    )

    out = core.search_web("rust async runtime", count=5, provider="searxng")

    assert out["success"] is True
    meta = out[RESULT_META_KEY]
    assert meta["engineUsed"] == "searxng"
    assert meta["fallbackChain"] == ["searxng"]
    assert meta["resultCount"] == 1
    assert meta["degraded"] is False
    assert meta["failureReason"] is None
    assert isinstance(meta["latencyMs"], int) and meta["latencyMs"] >= 0
    assert meta["quality"]["level"] == "high"
    assert meta["uncertainty"]["level"] == "low"


def test_core_failure_carries_result_meta_with_reason(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *a, **k: (["searxng"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *a, **k: {"success": False, "error": "upstream boom", "error_code": "UPSTREAM"},
    )

    out = core.search_web("q", count=5, provider="searxng")

    assert out["success"] is False
    meta = out[RESULT_META_KEY]
    assert meta["engineUsed"] == ""
    assert meta["fallbackChain"] == ["searxng"]
    assert meta["resultCount"] == 0
    assert meta["degraded"] is True
    assert meta["failureReason"] == "searxng: upstream boom"
    assert meta["quality"]["level"] == "low"
    assert meta["uncertainty"]["level"] == "high"
    assert "search_failed" in meta["quality"]["reasons"]


def test_core_fusion_success_marks_fusion_engine(monkeypatch):
    _clear_search_env(monkeypatch)
    store = ProviderHealthStore(path="")
    monkeypatch.setattr(core, "get_provider_health_store", lambda *a, **k: store)
    monkeypatch.setattr(core, "_intended_search_access_mode", lambda name, requested: "anonymous")
    monkeypatch.setattr(core, "resolve_chain", lambda *a, **k: (["searxng", "tavily"], []))
    shared = "https://shared.example/page"
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *a, **k: {
            "success": True,
            "engine": "searxng",
            "results": [
                {
                    "title": "Rust async runtime guide",
                    "url": shared,
                    "snippet": "Concurrent tasks and futures in Rust with examples",
                    "provider": "searxng",
                    "engines": ["searxng"],
                }
            ],
        },
    )
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *a, **k: [
            {
                "title": "Rust async runtime tutorial",
                "url": shared,
                "snippet": "Concurrent tasks and futures in Rust with examples",
                "provider": "tavily",
                "engines": ["tavily"],
            }
        ],
    )

    out = core.search_web("rust async runtime", count=5, provider="multi")

    assert out["success"] is True
    assert out["provider"] == "fusion"
    meta = out[RESULT_META_KEY]
    assert meta["engineUsed"] == "fusion"
    assert meta["fallbackChain"] == ["searxng", "tavily"]
    assert meta["resultCount"] == len(out["results"])
    assert isinstance(meta["latencyMs"], int) and meta["latencyMs"] >= 0
    assert meta["quality"]["level"] in ("high", "medium")
    assert meta["uncertainty"]["level"] in ("low", "medium")


def test_mcp_search_validation_failure_carries_result_meta():
    out = mcp_server.smart3w_search("", count=5, response_mode="full")

    assert out["success"] is False
    assert out["error_code"] == "INVALID_ARGUMENT"
    meta = out[RESULT_META_KEY]
    assert meta["degraded"] is True
    assert meta["resultCount"] == 0
    assert meta["failureReason"] == "query 不能为空"
    assert meta["quality"]["level"] == "low"
    assert meta["uncertainty"]["level"] == "high"
    assert isinstance(meta["latencyMs"], int) and meta["latencyMs"] >= 0


def test_mcp_search_success_and_cache_hit_carry_result_meta(monkeypatch):
    payload = {
        "success": True,
        "query": "meta-cache-probe",
        "engine": "searxng",
        "results": [{"title": "t", "url": "https://example.com/x", "snippet": "s"}],
        "result_count": 1,
        "search_quality": {"low_quality": False, "low_confidence": False},
    }
    calls = []
    monkeypatch.setattr(
        mcp_server,
        "search_web",
        lambda *a, **k: calls.append(a) or payload,
    )

    first = mcp_server.smart3w_search("meta-cache-probe", 5, response_mode="full")
    second = mcp_server.smart3w_search("meta-cache-probe", 5, response_mode="full")

    assert len(calls) == 1
    assert first["success"] is True
    assert first[RESULT_META_KEY]["engineUsed"] == "searxng"
    assert first[RESULT_META_KEY]["resultCount"] == 1
    assert first[RESULT_META_KEY]["quality"]["level"] == "high"
    assert second["cached"] is True
    assert second[RESULT_META_KEY]["resultCount"] == 1
    assert isinstance(second[RESULT_META_KEY]["latencyMs"], int)
    assert second[RESULT_META_KEY]["latencyMs"] >= 0


def test_server_proxy_restore_does_not_shadow_later_module_patch(monkeypatch):
    proxy = _ServerProxy()
    original = mcp_server.MAX_REQUEST_BUDGET_SECONDS

    with monkeypatch.context() as patch:
        patch.setattr(proxy, "MAX_REQUEST_BUDGET_SECONDS", 999)
        assert mcp_server.MAX_REQUEST_BUDGET_SECONDS == 999
        patch.setattr(mcp_server, "MAX_REQUEST_BUDGET_SECONDS", 888)
        assert proxy.MAX_REQUEST_BUDGET_SECONDS == 888

    assert mcp_server.MAX_REQUEST_BUDGET_SECONDS == original
    assert "MAX_REQUEST_BUDGET_SECONDS" not in proxy.__dict__
