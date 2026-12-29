"""WebUI 运行时路由对搜索缓存、配置摘要与 priority fallback 标记的回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402
import smart3w_core as core  # noqa: E402
import smart3w_provider_config as cfg  # noqa: E402
from smart3w_search_providers import ProviderError  # noqa: E402


def _isolate_routing(monkeypatch, tmp_path):
    path = tmp_path / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FREE_PROVIDERS", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)
    return path


def test_priority_first_available_is_not_reported_as_fallback(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["exa", "searxng"], []))
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: [
            {
                "title": "T",
                "url": "https://example.com/a",
                "snippet": "S",
                "provider": name,
                "provider_rank": 0,
                "engines": [name],
            }
        ],
    )
    out = core.search_web("q", provider="priority")
    assert out["success"] is True
    assert out["provider"] == "exa"
    assert out["providers_tried"] == ["exa"]
    assert out["fallback_used"] is False


def test_priority_marks_fallback_after_first_available_fails(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["exa", "searxng"], []))

    def fake_external(name, *args, **kwargs):
        raise ProviderError("rate limited", code="HTTP_429", retryable=True, status=429)

    def fake_searxng(*args, **kwargs):
        return {
            "success": True,
            "instance": "https://searx.example",
            "results": [{"title": "a", "url": "https://example.com/a", "snippet": "a"}],
            "result_count": 1,
        }

    monkeypatch.setattr(core, "search_external", fake_external)
    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    out = core.search_web("q", provider="priority")
    assert out["success"] is True
    assert out["provider"] == "searxng"
    assert out["providers_tried"] == ["exa", "searxng"]
    assert out["fallback_used"] is True


def test_routing_signature_tracks_every_runtime_knob_without_exposing_keys(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    base = cfg.search_routing_signature("")
    assert len(base) == 64
    assert set(base) <= set("0123456789abcdef")

    cfg.set_default_provider("free")
    with_default = cfg.search_routing_signature("")
    assert with_default != base

    cfg.set_provider_order(
        ["brave", "searxng", "exa", "deepseek", "tavily", "firecrawl", "yuanbao", "doubao", "anysearch"]
    )
    with_order = cfg.search_routing_signature("")
    assert with_order != with_default

    cfg.set_free_providers(["brave"])
    with_free = cfg.search_routing_signature("")
    assert with_free != with_order

    cfg.set_provider_enabled("tavily", False)
    with_disabled = cfg.search_routing_signature("")
    assert with_disabled != with_free

    stored_key = "fake-routing-signature-key-123456"
    cfg.add_provider_key("exa", stored_key)
    with_key = cfg.search_routing_signature("")
    assert with_key != with_disabled
    assert stored_key not in with_key

    monkeypatch.setenv("SMART3W_SEARCH_FALLBACKS", "tavily,searxng")
    assert cfg.search_routing_signature("") != with_key


def test_mcp_search_cache_separates_results_before_and_after_default_strategy_change(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    calls = []

    def fake_search(*args, **kwargs):
        calls.append(kwargs.get("provider"))
        return {
            "success": True,
            "provider": f"route-{len(calls)}",
            "results": [{"title": "Route result", "url": "https://example.com/route", "snippet": "route"}],
            "result_count": 1,
        }

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    query = "routing-cache-regression-config-change-v1"
    first = mcp_server.smart3w_search(query, 3, provider="")
    second = mcp_server.smart3w_search(query, 3, provider="")
    assert calls == [""]
    assert first.get("cached") is not True
    assert second.get("cached") is True

    cfg.set_default_provider("free")
    third = mcp_server.smart3w_search(query, 3, provider="")
    fourth = mcp_server.smart3w_search(query, 3, provider="")
    assert calls == ["", ""]
    assert third.get("cached") is not True
    assert third["provider"] == "route-2"
    assert fourth.get("cached") is True
    assert fourth["provider"] == "route-2"


def test_webui_default_multi_and_deep_use_fusion_while_single_mode_and_explicit_override_do_not(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    chain = ["searxng", "tavily", "brave", "exa", "firecrawl"]
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))
    calls = []

    def row(name):
        return {
            "title": f"{name} result",
            "url": f"https://{name}.example/article",
            "snippet": "routing probe",
            "provider": name,
            "provider_rank": 0,
            "engines": [name],
        }

    def fake_external(name, *args, **kwargs):
        calls.append(name)
        return [row(name)]

    def fake_searxng(*args, **kwargs):
        calls.append("searxng")
        return {
            "success": True,
            "instance": "https://searx.example",
            "results": [row("searxng")],
            "result_count": 1,
        }

    monkeypatch.setattr(core, "search_external", fake_external)
    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    cfg.set_default_provider("multi")
    balanced = core.search_web("webui mode probe", provider="")
    assert balanced["success"] is True and balanced["provider"] == "fusion"
    assert balanced["fusion"]["mode"] == "balanced"
    # 三个来源各返回独立 URL、没有交叉印证：低置信时在预算内补跑剩余来源。
    assert balanced["providers_tried"] == chain
    assert balanced["fusion"]["top_up"]["attempted"] == chain[3:]
    assert sorted(calls) == sorted(chain)
    assert balanced["result_count"] == 5

    calls.clear()
    cfg.set_default_provider("deep")
    deep = core.search_web("webui mode probe", provider="")
    assert deep["success"] is True and deep["provider"] == "fusion"
    assert deep["fusion"]["mode"] == "deep"
    assert deep["providers_tried"] == chain
    assert sorted(calls) == sorted(chain)
    assert deep["result_count"] == 5
    assert cfg.search_routing_signature("") != cfg.search_routing_signature("searxng")

    # 切回单源策略后不再并发融合，只采用首个可用来源。
    calls.clear()
    cfg.set_default_provider("priority")
    single = core.search_web("webui mode probe", provider="")
    assert single["success"] is True and single["provider"] == "searxng"
    assert "fusion" not in single
    assert calls == ["searxng"]

    # WebUI 默认设为多源时，调用方显式指定单源仍然优先。
    calls.clear()
    cfg.set_default_provider("deep")
    explicit = core.search_web("webui mode probe", provider="searxng")
    assert explicit["success"] is True and explicit["provider"] == "searxng"
    assert "fusion" not in explicit
    assert calls == ["searxng"]
