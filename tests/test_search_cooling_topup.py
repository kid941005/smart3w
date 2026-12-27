"""融合选源冷却、低置信补跑与单源低质回退的回归测试。"""

from __future__ import annotations

import threading
import time

import pytest

import smart3w_core as core
from smart3w_fusion import select_fusion_providers
from smart3w_provider_health import ProviderHealthStore
from smart3w_search_providers import (
    ProviderError,
    anonymous_fingerprint,
    provider_cooling_info,
)

_FUSION_ROWS = {
    "searxng": ("Rust async runtime overview", "Guide to concurrent tasks and futures in Rust"),
    "tavily": ("Asynchronous Rust runtime tutorial", "Explore concurrent tasks with practical code samples"),
    "brave": ("Understanding Rust async functions", "Detailed look at runtime scheduling for beginners"),
    "exa": ("Async runtime patterns in Rust", "Patterns for concurrent execution in Rust"),
    "firecrawl": ("Rust runtime internals explained", "Deep dive into asynchronous task polling"),
}


def _fusion_row(provider: str, slug: str, *, url: str | None = None) -> dict:
    title, snippet = _FUSION_ROWS[provider]
    return {
        "title": title,
        "url": url or f"https://{slug}.example/page",
        "snippet": snippet,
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


def _promo_row(provider: str) -> dict:
    return {
        "title": "rust async runtime Buy now limited time offer get rich quick act now 100% free",
        "url": "https://promo.example/b",
        "snippet": "Special offer flash sale sign up bonus rust async runtime",
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _good_row(provider: str) -> dict:
    title, snippet = _FUSION_ROWS["brave"]
    return {
        "title": title,
        "url": "https://good.example/c",
        "snippet": snippet,
        "provider": provider,
        "provider_rank": 0,
        "engines": [provider],
    }


def _clear_search_env(monkeypatch) -> None:
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def isolated_health(monkeypatch) -> ProviderHealthStore:
    store = ProviderHealthStore(path="")
    monkeypatch.setattr(core, "get_provider_health_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(
        core, "_intended_search_access_mode", lambda name, requested: "anonymous"
    )
    return store


def _cool(store: ProviderHealthStore, provider: str) -> None:
    store.record_failure(
        provider,
        anonymous_fingerprint(provider),
        ProviderError("rate limited", status=429, retry_after=60),
    )


# ---------------------------------------------------------------------------
# 冷却感知选源
# ---------------------------------------------------------------------------


def test_provider_cooling_info_checks_anonymous_and_searxng_entries():
    store = ProviderHealthStore(path="")
    assert provider_cooling_info("tavily", store, access_mode="anonymous") is None
    _cool(store, "tavily")
    info = provider_cooling_info("tavily", store, access_mode="anonymous")
    assert info is not None
    assert info["category"] == "rate_limit"
    assert 0 < info["retry_after_seconds"] <= 60
    # prefer_keyless 走匿名档，即使本机配置了密钥也检查匿名指纹。
    assert provider_cooling_info("tavily", store, prefer_keyless=True) is not None
    # 显式 authenticated 档在没有密钥时无法判定，不应误报冷却。
    assert provider_cooling_info("tavily", store, access_mode="authenticated") is None
    assert provider_cooling_info("searxng", store) is None
    _cool(store, "searxng")
    searx_info = provider_cooling_info("searxng", store)
    assert searx_info is not None and searx_info["category"] == "rate_limit"
    assert provider_cooling_info("unknown-provider", store) is None


def test_select_fusion_providers_skips_cooling_without_using_slot():
    store = ProviderHealthStore(path="")
    _cool(store, "tavily")
    chain = ["tavily", "brave", "exa", "firecrawl"]
    # 未传 health 时保持纯确定性选源，不读取健康状态。
    assert select_fusion_providers(chain, "balanced") == ["tavily", "brave", "exa"]
    assert select_fusion_providers(chain, "balanced", health=store) == [
        "brave", "exa", "firecrawl"
    ]
    assert select_fusion_providers(
        chain,
        "balanced",
        health=store,
        access_modes={"tavily": "anonymous"},
    ) == ["brave", "exa", "firecrawl"]
    # 显式 authenticated 档不受匿名档冷却影响。
    assert select_fusion_providers(
        chain,
        "balanced",
        health=store,
        access_modes={"tavily": "authenticated"},
    ) == ["tavily", "brave", "exa"]
    # 冷却来源不占 deep 的 6 个名额，仍可补齐后面的健康来源。
    deep_chain = ["tavily", "brave", "exa", "firecrawl", "searxng", "deepseek", "yuanbao"]
    assert select_fusion_providers(deep_chain, "deep", health=store) == [
        "brave", "exa", "firecrawl", "searxng", "deepseek", "yuanbao"
    ]


# ---------------------------------------------------------------------------
# 融合低置信预算内补跑
# ---------------------------------------------------------------------------


def _patch_fusion(monkeypatch, chain, provider_results, calls):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))

    def fake_searxng(*args, **kwargs):
        calls.append("searxng")
        return {"success": True, "engine": "searxng", "results": provider_results["searxng"]()}

    def fake_external(name, *args, **kwargs):
        calls.append(name)
        return provider_results[name]()

    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    monkeypatch.setattr(core, "search_external", fake_external)


def test_fusion_low_confidence_tops_up_until_agreement_restored(
    monkeypatch, isolated_health
):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    shared = "https://shared.example/page"
    results = {
        "searxng": lambda: [_fusion_row("searxng", "shared", url=shared)],
        "tavily": lambda: [_fusion_row("tavily", "tavily")],
        "brave": lambda: [_fusion_row("brave", "brave")],
        "exa": lambda: [_fusion_row("exa", "exa-dup", url=shared)],
        "firecrawl": lambda: [_fusion_row("firecrawl", "firecrawl")],
    }
    chain = ["searxng", "tavily", "brave", "exa", "firecrawl"]
    _patch_fusion(monkeypatch, chain, results, calls)

    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")

    assert out["success"] is True
    assert out["provider"] == "fusion"
    assert set(calls[:3]) == {"searxng", "tavily", "brave"}
    assert "exa" in calls and "firecrawl" not in calls
    fusion = out["fusion"]
    assert fusion["low_confidence"] is False
    assert fusion["top_up"]["attempted"] == ["exa"]
    assert fusion["top_up"]["stop_reason"] == "confidence_restored"
    assert out["providers_tried"] == ["searxng", "tavily", "brave", "exa"]
    assert "exa" in out["providers_succeeded"]
    urls = {item["url"] for item in out["results"]}
    assert shared in urls
    assert "https://tavily.example/page" in urls
    assert "https://brave.example/page" in urls
    agreed = next(item for item in out["results"] if item["url"] == shared)
    assert agreed["agreement_count"] == 2


def test_fusion_top_up_skips_cooling_backup_and_continues(monkeypatch, isolated_health):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    _cool(isolated_health, "exa")
    results = {
        "searxng": lambda: [_fusion_row("searxng", "searxng")],
        "tavily": lambda: [_fusion_row("tavily", "tavily")],
        "brave": lambda: [_fusion_row("brave", "brave")],
        "exa": lambda: [_fusion_row("exa", "exa")],
        "firecrawl": lambda: [_fusion_row("firecrawl", "firecrawl")],
    }
    chain = ["searxng", "tavily", "brave", "exa", "firecrawl"]
    _patch_fusion(monkeypatch, chain, results, calls)

    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")

    assert out["success"] is True
    assert "exa" not in calls
    assert "firecrawl" in calls
    assert out["providers_tried"] == ["searxng", "tavily", "brave", "firecrawl"]
    fusion = out["fusion"]
    assert fusion["top_up"]["attempted"] == ["firecrawl"]
    assert fusion["top_up"]["skipped_cooling"][0]["provider"] == "exa"
    assert fusion["top_up"]["stop_reason"] == "backups_exhausted"
    assert [item["provider"] for item in fusion["cooling_skipped"]] == ["exa"]
    assert fusion["low_confidence"] is True
    assert any(item["provider"] == "exa" for item in out["provider_skipped"])
    assert {item["url"] for item in out["results"]} == {
        "https://searxng.example/page",
        "https://tavily.example/page",
        "https://brave.example/page",
        "https://firecrawl.example/page",
    }


def test_fusion_top_up_retains_original_results_when_backups_fail(
    monkeypatch, isolated_health
):
    _clear_search_env(monkeypatch)
    calls: list[str] = []

    def fail(name):
        def _raise():
            raise ProviderError(f"{name} down", status=503)

        return _raise

    results = {
        "searxng": lambda: [_fusion_row("searxng", "searxng")],
        "tavily": lambda: [_fusion_row("tavily", "tavily")],
        "brave": lambda: [_fusion_row("brave", "brave")],
        "exa": fail("exa"),
        "firecrawl": fail("firecrawl"),
    }
    chain = ["searxng", "tavily", "brave", "exa", "firecrawl"]
    _patch_fusion(monkeypatch, chain, results, calls)

    out = core.search_web("rust async runtime", count=5, provider="multi", fusion_mode="balanced")

    assert out["success"] is True
    assert out["result_count"] == 3
    assert {item["url"] for item in out["results"]} == {
        "https://searxng.example/page",
        "https://tavily.example/page",
        "https://brave.example/page",
    }
    fusion = out["fusion"]
    assert fusion["top_up"]["attempted"] == ["exa", "firecrawl"]
    assert fusion["top_up"]["stop_reason"] == "backups_exhausted"
    assert fusion["low_confidence"] is True
    assert sorted(fusion["failed"]) == ["exa", "firecrawl"]
    assert {item["provider"] for item in out["provider_failures"]} == {"exa", "firecrawl"}


def test_fusion_top_up_stops_when_budget_is_exhausted(monkeypatch, isolated_health):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    release = threading.Event()
    started = threading.Event()
    started_count = 0
    lock = threading.Lock()

    def blocking_searxng(*args, **kwargs):
        nonlocal started_count
        calls.append("searxng")
        with lock:
            started_count += 1
            if started_count >= 3:
                started.set()
        release.wait(2.0)
        return {"success": True, "engine": "searxng", "results": [_fusion_row("searxng", "searxng")]}

    def blocking_external(name, *args, **kwargs):
        nonlocal started_count
        calls.append(name)
        with lock:
            started_count += 1
            if started_count >= 3:
                started.set()
        release.wait(2.0)
        return [_fusion_row(name, name)]

    chain = ["searxng", "tavily", "brave", "exa", "firecrawl"]
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))
    monkeypatch.setattr(core, "_search_searxng", blocking_searxng)
    monkeypatch.setattr(core, "search_external", blocking_external)
    monkeypatch.setattr(core, "get_fusion_budget_seconds", lambda: 0.05)
    try:
        out = core.search_web(
            "rust async runtime", count=5, provider="multi", fusion_mode="balanced"
        )
        assert started.wait(1.0)
        assert "exa" not in calls and "firecrawl" not in calls
        assert out["success"] is False
        fusion = out["fusion"]
        assert fusion["top_up"]["attempted"] == []
        assert fusion["top_up"]["stop_reason"] == "budget_exhausted"
        assert set(fusion["timed_out"]) == {"searxng", "tavily", "brave"}
    finally:
        release.set()
        time.sleep(0.05)


# ---------------------------------------------------------------------------
# 单源低质回退
# ---------------------------------------------------------------------------


def _patch_single(monkeypatch, chain, rows_by_provider, calls):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (list(chain), []))

    def fake_external(name, *args, **kwargs):
        calls.append(name)
        return rows_by_provider[name]()

    monkeypatch.setattr(core, "search_external", fake_external)


def test_single_source_low_quality_falls_back_to_healthy_provider(monkeypatch):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    _patch_single(
        monkeypatch,
        ["exa", "brave"],
        {
            "exa": lambda: [_template_row("exa")],
            "brave": lambda: [_good_row("brave")],
        },
        calls,
    )

    out = core.search_web("rust async runtime", count=5, provider="priority")

    assert out["success"] is True
    assert out["provider"] == "brave"
    assert calls == ["exa", "brave"]
    assert [item["url"] for item in out["results"]] == ["https://good.example/c"]
    assert out["low_confidence"] is False
    quality = out["search_quality"]
    assert quality["low_quality"] is False
    assert quality["low_confidence"] is False
    assert quality["threshold"] == 0.5
    attempts = quality["provider_attempts"]
    assert [item["provider"] for item in attempts] == ["exa", "brave"]
    assert attempts[0]["low_quality"] is True
    assert attempts[0]["accepted"] is False
    assert "template" in attempts[0]["flags"]
    assert attempts[0]["average_score"] == pytest.approx(0.45)
    assert attempts[1]["low_quality"] is False
    assert attempts[1]["accepted"] is True
    assert attempts[1]["average_score"] >= 0.5


def test_single_source_all_low_quality_keeps_best_candidate_and_marks_low_confidence(
    monkeypatch,
):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    _patch_single(
        monkeypatch,
        ["exa", "brave"],
        {
            "exa": lambda: [_template_row("exa")],
            "brave": lambda: [_promo_row("brave")],
        },
        calls,
    )

    out = core.search_web("rust async runtime", count=5, provider="priority")

    assert out["success"] is True
    assert calls == ["exa", "brave"]
    # 两个来源都低质时保留平均分最高的 exa（0.45），而不是最后尝试的 brave（0.2775）。
    assert out["provider"] == "exa"
    assert [item["url"] for item in out["results"]] == ["https://template.example/a"]
    assert out["low_confidence"] is True
    quality = out["search_quality"]
    assert quality["low_quality"] is True
    assert quality["low_confidence"] is True
    assert quality["average_score"] == pytest.approx(0.45)
    assert "template" in quality["flags"]
    attempts = quality["provider_attempts"]
    assert [item["provider"] for item in attempts] == ["exa", "brave"]
    assert attempts[0]["accepted"] is True
    assert attempts[0]["fallback_selected"] is True
    assert attempts[1]["accepted"] is False
    assert "promotional" in attempts[1]["flags"]
    assert attempts[1]["average_score"] == pytest.approx(0.2775)


def test_single_source_searxng_low_quality_also_falls_back(monkeypatch):
    _clear_search_env(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng", "brave"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {"success": True, "results": [_template_row("searxng")]},
    )
    monkeypatch.setattr(
        core,
        "search_external",
        lambda name, *args, **kwargs: calls.append(name) or [_good_row(name)],
    )

    out = core.search_web("rust async runtime", count=5, provider="priority")

    assert out["success"] is True
    assert out["provider"] == "brave"
    assert calls == ["brave"]
    attempts = out["search_quality"]["provider_attempts"]
    assert [item["provider"] for item in attempts] == ["searxng", "brave"]
    assert attempts[0]["accepted"] is False and "template" in attempts[0]["flags"]
    assert attempts[1]["accepted"] is True
    assert out["low_confidence"] is False


@pytest.mark.parametrize("raw", ["", "0", "-1", "nan", "inf", "abc", "1.5"])
def test_low_quality_threshold_rejects_invalid_values(monkeypatch, raw):
    monkeypatch.setenv("SMART3W_SEARCH_LOW_QUALITY_THRESHOLD", raw)
    assert core._low_quality_threshold() == 0.5


def test_low_quality_threshold_accepts_valid_override(monkeypatch):
    monkeypatch.setenv("SMART3W_SEARCH_LOW_QUALITY_THRESHOLD", "0.75")
    assert core._low_quality_threshold() == 0.75


def test_assess_search_quality_missing_scores_are_neutral():
    rows = [{"url": "https://a.example/"}, {"url": "https://b.example/"}]
    quality = core._assess_search_quality(rows, 0.5)
    assert quality["average_score"] == 0.5
    assert quality["low_quality"] is False
    empty = core._assess_search_quality([], 0.5)
    assert empty["low_quality"] is True and empty["low_confidence"] is True
