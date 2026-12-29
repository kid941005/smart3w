"""显式多来源并发融合（smart3w_fusion）的离线行为测试。"""

from __future__ import annotations

import threading
import time

import pytest

import smart3w_runtime_settings as runtime_settings
from smart3w_fusion import (
    DEFAULT_FUSION_BUDGET_SECONDS,
    FUSION_PROVIDER_LIMITS,
    canonicalize_url,
    get_fusion_budget_seconds,
    run_fusion,
    select_fusion_providers,
)


def _fusion_row(name: str, url: str, **extra: object) -> dict[str, object]:
    row: dict[str, object] = {"title": name, "url": url, "provider": name}
    row.update(extra)
    return row


# ---------------------------------------------------------------------------
# 模式与来源选择
# ---------------------------------------------------------------------------


def test_fusion_provider_limits_contract():
    assert FUSION_PROVIDER_LIMITS == {"balanced": 3, "deep": 6}
    assert DEFAULT_FUSION_BUDGET_SECONDS == 30


def test_select_fusion_providers_preserves_order_and_applies_mode_limit():
    chain = [
        "deepseek",
        "searxng",
        "tavily",
        "deepseek",
        "brave",
        "unknown-provider",
        "multi",
        "exa",
        "doubao",
        "anysearch",
        "yuanbao",
        "firecrawl",
    ]
    assert select_fusion_providers(chain, "balanced") == ["deepseek", "searxng", "tavily"]
    assert select_fusion_providers(chain, "deep") == [
        "deepseek",
        "searxng",
        "tavily",
        "brave",
        "exa",
        "doubao",
    ]
    assert chain[:4] == ["deepseek", "searxng", "tavily", "deepseek"]


def test_select_fusion_providers_normalizes_and_ignores_unusable_entries():
    chain = ["Brave", "  tavily ", "brave", "", "multi", "auto", "free", "priority", "not-a-provider", None, 7, "exa"]
    assert select_fusion_providers(chain, "  BALANCED ") == ["brave", "tavily", "exa"]
    assert select_fusion_providers("exa", "deep") == ["exa"]
    assert select_fusion_providers([], "balanced") == []
    assert select_fusion_providers(None, "deep") == []


@pytest.mark.parametrize("mode", ["", "fast", "balanced2", None, 3])
def test_select_fusion_providers_rejects_invalid_mode(mode):
    with pytest.raises(ValueError):
        select_fusion_providers(["exa"], mode)


def test_select_fusion_providers_rejects_non_iterable_chain():
    with pytest.raises(TypeError):
        select_fusion_providers(123, "balanced")


# ---------------------------------------------------------------------------
# URL 规范化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "HTTPS://Example.COM:443/path/?b=2&utm_source=x&a=1&fbclid=z#frag",
            "https://example.com/path?a=1&b=2",
        ),
        ("http://Example.com:80/Path/", "http://example.com/Path"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com/", "https://example.com/"),
        ("https://example.com/a///", "https://example.com/a"),
        ("https://example.com:8443/a/", "https://example.com:8443/a"),
        ("http://example.com:443/path", "http://example.com:443/path"),
        ("https://example.com:80/path", "https://example.com:80/path"),
        (
            "https://example.com/path/?"
            "b=2&UTM_Medium=Email&a=1&ref=home&gclid=g&msclkid=m&mc_cid=c&mc_eid=e&"
            "utm_source=src&source=meaningful&empty=#frag",
            "https://example.com/path?a=1&b=2&empty=&source=meaningful",
        ),
        ("https://example.com/path?utm_source=x&utm_campaign=y", "https://example.com/path"),
        ("https://example.com/path?source=docs&ref=sidebar", "https://example.com/path?source=docs"),
        ("https://example.com/path?x=1&x=2&a=1", "https://example.com/path?a=1&x=1&x=2"),
        ("https://example.com/a%2Fb/?q=hello%20world", "https://example.com/a%2Fb?q=hello+world"),
        ("https://user:pass@Example.com/private/", "https://example.com/private"),
        ("https://[2001:DB8::1]:443/a/", "https://[2001:db8::1]/a"),
        ("  https://Example.com/x/?utm_medium=test  ", "https://example.com/x"),
    ],
)
def test_canonicalize_url_rules(raw, expected):
    assert canonicalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        None,
        7,
        "not a url",
        "//example.com/path",
        "ftp://example.com/file",
        "mailto:someone@example.com",
        "https://",
        "https://example.com:99999/x",
        "https://example.com:abc/x",
    ],
)
def test_canonicalize_url_rejects_unusable_urls(raw):
    assert canonicalize_url(raw) is None


# ---------------------------------------------------------------------------
# 并发与共享预算
# ---------------------------------------------------------------------------


def test_run_fusion_calls_providers_concurrently():
    names = ["alpha", "beta", "gamma"]
    lock = threading.Lock()
    active = 0
    peak = 0
    calls: list[str] = []
    release = threading.Event()

    def fake_call(name: str):
        nonlocal active, peak
        with lock:
            calls.append(name)
            active += 1
            peak = max(peak, active)
            if active == len(names):
                release.set()
        try:
            # 只有三个来源同时在跑时才会释放；串行实现会在此超时失败。
            assert release.wait(timeout=2.0)
            time.sleep(0.02)
        finally:
            with lock:
                active -= 1
        return [_fusion_row(name, f"https://example.com/{name}")]

    started = time.monotonic()
    out = run_fusion(names, fake_call, mode="balanced", budget_seconds=2.0, count=5)
    elapsed = time.monotonic() - started

    assert peak == 3
    assert elapsed < 1.0
    assert sorted(calls) == sorted(names)
    assert out["providers_tried"] == names
    assert out["providers_succeeded"] == names
    assert out["fusion"]["succeeded"] == names
    assert out["fusion"]["failed"] == []
    assert out["fusion"]["timed_out"] == []
    assert out["provider_failures"] == []
    assert out["result_count"] == 3
    assert {row["url"] for row in out["results"]} == {
        "https://example.com/alpha",
        "https://example.com/beta",
        "https://example.com/gamma",
    }


def test_run_fusion_shared_budget_times_out_without_joining_hung_provider():
    release = threading.Event()
    slow_started = threading.Event()
    slow_done = threading.Event()

    def fake_call(name: str):
        if name == "slow":
            slow_started.set()
            try:
                # 如果 run_fusion 错误地等待所有线程，本测试会在这里被拖住 3 秒。
                release.wait(timeout=3.0)
            finally:
                slow_done.set()
            return [_fusion_row("late", "https://example.com/late")]
        return [_fusion_row("fast", "https://example.com/fast")]

    started = time.monotonic()
    try:
        out = run_fusion(["slow", "fast"], fake_call, mode="balanced", budget_seconds=0.25, count=5)
        elapsed = time.monotonic() - started
    finally:
        release.set()

    # 释放后台线程后等它自行结束，避免测试遗留线程。
    assert slow_done.wait(timeout=1.0)
    assert slow_started.is_set()
    assert elapsed < 1.0
    assert out["success"] is True
    assert out["providers_tried"] == ["slow", "fast"]
    assert out["providers_succeeded"] == ["fast"]
    assert out["provider_failures"] == []
    assert out["results"] == [
        {
            "title": "fast",
            "url": "https://example.com/fast",
            "provider": "fast",
            "providers": ["fast"],
            "engine": "fast",
            "engines": ["fast"],
            "provider_rank": 0,
            "seenIn": ["fast"],
            "agreement_count": 1,
            "confidence": "low",
            "uncertain": True,
        }
    ]
    assert out["result_count"] == 1
    fusion = out["fusion"]
    assert fusion["mode"] == "balanced"
    assert fusion["provider_limit"] == 3
    assert fusion["budget_seconds"] == pytest.approx(0.25)
    assert 200 <= fusion["elapsed_ms"] < 1000
    assert fusion["succeeded"] == ["fast"]
    assert fusion["failed"] == []
    assert fusion["timed_out"] == ["slow"]
    assert fusion["low_confidence"] is True
    assert fusion["result_count"] == 1


# ---------------------------------------------------------------------------
# 规范化去重、字段保留与置信度
# ---------------------------------------------------------------------------


def test_run_fusion_merges_duplicate_urls_across_providers_and_marks_confidence():
    rows_by_provider = {
        "alpha": [
            {
                "title": "First title",
                "url": "HTTPS://Example.com:443/path/?b=2&utm_source=alpha&a=1#frag",
                "snippet": "",
                "summary": "",
                "content": "",
                "published_at": "",
                "provider": "alpha",
                "provider_rank": 3,
                "engines": ["alpha"],
                "providers": ["alpha", "origin"],
                "score": 0.5,
            },
            {
                "title": "Second",
                "url": "https://example.com/second",
                "snippet": "s2",
                "provider_rank": 1,
                "engines": ["alpha"],
            },
        ],
        "beta": [
            {
                "title": "Beta title",
                "url": "https://EXAMPLE.com/path?a=1&b=2&fbclid=track#other",
                "snippet": "beta snippet",
                "summary": "beta summary",
                "content": "beta content",
                "published_at": "2026-01-01T00:00:00Z",
                "published_at_source": "meta",
                "provider": "beta",
                "provider_rank": 1,
                "engines": ["beta"],
                "providers": ["beta"],
                "score": 0.9,
            },
            {
                "title": "Third",
                "url": "https://example.com/third",
                "snippet": "s3",
            },
        ],
        "gamma": [
            {
                "title": "",
                "url": "https://example.com/path?b=2&a=1&gclid=abc&ref=home",
                "snippet": "gamma snippet",
                "provider_rank": 2,
                "engines": ["gamma"],
            }
        ],
    }

    def fake_call(name: str):
        return rows_by_provider[name]

    out = run_fusion(["alpha", "beta", "gamma"], fake_call, mode="balanced", budget_seconds=2.0, count=10)

    assert out["success"] is True
    assert out["provider"] == "fusion"
    assert out["engine"] == "fusion"
    assert out["result_count"] == 3
    assert out["providers_tried"] == ["alpha", "beta", "gamma"]
    assert out["providers_succeeded"] == ["alpha", "beta", "gamma"]
    assert out["provider_failures"] == []

    merged, second, third = out["results"]
    assert merged["url"] == "https://example.com/path?a=1&b=2"
    assert merged["title"] == "First title"
    assert merged["snippet"] == "beta snippet"
    assert merged["summary"] == "beta summary"
    assert merged["content"] == "beta content"
    assert merged["published_at"] == "2026-01-01T00:00:00Z"
    assert merged["published_at_source"] == "meta"
    assert merged["seenIn"] == ["alpha", "beta", "gamma"]
    assert merged["agreement_count"] == 3
    assert merged["confidence"] == "high"
    assert merged["uncertain"] is False
    assert merged["provider_rank"] == 1
    assert merged["provider"] == "alpha"
    assert merged["engine"] == "alpha"
    assert merged["engines"] == ["alpha", "beta", "gamma"]
    assert merged["providers"] == ["alpha", "beta", "gamma", "origin"]
    assert merged["score"] == 0.5

    assert second["url"] == "https://example.com/second"
    assert second["seenIn"] == ["alpha"]
    assert second["provider_rank"] == 1
    assert second["agreement_count"] == 1
    assert second["confidence"] == "low"
    assert second["uncertain"] is True
    assert second["engines"] == ["alpha"]
    assert second["providers"] == ["alpha"]

    assert third["url"] == "https://example.com/third"
    assert third["seenIn"] == ["beta"]
    assert third["provider_rank"] == 1  # 缺失 provider_rank 时用该来源行枚举下标
    assert third["agreement_count"] == 1
    assert third["confidence"] == "low"
    assert third["uncertain"] is True

    # 不修改调用方传入的行。
    assert rows_by_provider["alpha"][0]["url"].startswith("HTTPS://")
    assert rows_by_provider["alpha"][0]["engines"] == ["alpha"]
    assert rows_by_provider["alpha"][0]["providers"] == ["alpha", "origin"]

    fusion = out["fusion"]
    assert fusion["mode"] == "balanced"
    assert fusion["provider_limit"] == 3
    assert fusion["budget_seconds"] == pytest.approx(2.0)
    assert fusion["elapsed_ms"] >= 0
    assert fusion["succeeded"] == ["alpha", "beta", "gamma"]
    assert fusion["failed"] == []
    assert fusion["timed_out"] == []
    assert fusion["low_confidence"] is False
    assert fusion["result_count"] == 3


def test_run_fusion_medium_confidence_when_two_sources_agree():
    def fake_call(name: str):
        if name == "alpha":
            return [
                {"title": "A", "url": "https://example.com/same", "provider_rank": 2},
                {"title": "Solo", "url": "https://example.com/solo"},
            ]
        return [{"title": "B", "url": "https://example.com/same/?utm_source=beta", "provider_rank": 0}]

    out = run_fusion(["alpha", "beta"], fake_call, mode="balanced", budget_seconds=1.0, count=5)

    assert out["providers_succeeded"] == ["alpha", "beta"]
    merged, solo = out["results"]
    assert merged["url"] == "https://example.com/same"
    assert merged["seenIn"] == ["alpha", "beta"]
    assert merged["agreement_count"] == 2
    assert merged["confidence"] == "medium"
    assert merged["uncertain"] is False
    assert merged["engines"] == ["alpha", "beta"]
    assert merged["providers"] == ["alpha", "beta"]
    assert merged["provider_rank"] == 0
    assert merged["engine"] == "alpha"
    assert solo["url"] == "https://example.com/solo"
    assert solo["confidence"] == "low"
    assert solo["uncertain"] is True
    assert out["fusion"]["low_confidence"] is False


def test_run_fusion_marks_low_confidence_when_sources_disagree_or_single_source():
    def disjoint(name: str):
        return [_fusion_row(name, f"https://example.com/{name}")]

    out = run_fusion(["alpha", "beta"], disjoint, mode="balanced", budget_seconds=1.0, count=5)
    assert out["fusion"]["succeeded"] == ["alpha", "beta"]
    assert out["fusion"]["low_confidence"] is True
    assert all(row["agreement_count"] == 1 for row in out["results"])
    assert all(row["confidence"] == "low" and row["uncertain"] is True for row in out["results"])

    single = run_fusion(["alpha"], disjoint, mode="balanced", budget_seconds=1.0, count=5)
    assert single["success"] is True
    assert single["fusion"]["succeeded"] == ["alpha"]
    assert single["fusion"]["low_confidence"] is True


def test_run_fusion_does_not_double_count_duplicate_rows_from_same_provider():
    rows = [
        {"title": "One", "url": "https://example.com/x?utm_source=1", "provider_rank": 4},
        {"title": "Two", "url": "https://example.com/x/?utm_campaign=2", "provider_rank": 1},
    ]

    out = run_fusion(["alpha"], lambda name: rows, mode="balanced", budget_seconds=1.0, count=5)

    assert out["result_count"] == 1
    row = out["results"][0]
    assert row["title"] == "One"
    assert row["url"] == "https://example.com/x"
    assert row["seenIn"] == ["alpha"]
    assert row["agreement_count"] == 1
    assert row["confidence"] == "low"
    assert row["provider_rank"] == 1
    assert row["provider"] == "alpha"
    assert row["providers"] == ["alpha"]
    assert row["engines"] == ["alpha"]


def test_run_fusion_sorts_consensus_first_and_caps_at_twice_count():
    def fake_call(name: str):
        rows = [{"title": f"{name}-{index}", "url": f"https://example.com/a{index}"} for index in range(6)]
        if name == "beta":
            rows.append({"title": "beta-only", "url": "https://example.com/b-only"})
        return rows

    out = run_fusion(["alpha", "beta"], fake_call, mode="balanced", budget_seconds=1.0, count=3)

    # count=3 -> max(count*2, count)=6；7 个唯一 URL 中只保留 6 个高共识结果。
    assert out["result_count"] == 6
    assert out["fusion"]["result_count"] == 6
    assert [row["url"] for row in out["results"]] == [f"https://example.com/a{index}" for index in range(6)]
    assert all(row["agreement_count"] == 2 for row in out["results"])
    assert all(row["confidence"] == "medium" for row in out["results"])
    assert all(row["engine"] == "alpha" and row["provider"] == "alpha" for row in out["results"])
    assert [row["provider_rank"] for row in out["results"]] == [0, 1, 2, 3, 4, 5]


# ---------------------------------------------------------------------------
# 错误、空结果与参数防御
# ---------------------------------------------------------------------------


def test_run_fusion_collects_provider_failures_and_ignores_invalid_rows():
    def fake_call(name: str):
        if name == "boom":
            raise RuntimeError("provider exploded")
        if name == "none":
            return None
        if name == "invalid":
            return {"title": "not a list", "url": "https://example.com/invalid-container"}
        if name == "tuple":
            return ({"title": "Tuple", "url": "https://example.com/tuple"},)
        if name == "mixed":
            return [
                "junk",
                None,
                42,
                {"title": "No URL"},
                {"title": "Bad URL", "url": "ftp://example.com/file"},
                {"title": "Bad port", "url": "https://example.com:99999/x"},
                {"title": "Good", "url": "https://Example.com/good/?utm_source=x", "provider_rank": None},
            ]
        if name == "empty":
            return []
        raise AssertionError(f"unexpected provider: {name}")

    names = ["boom", "none", "invalid", "tuple", "mixed", "empty"]
    out = run_fusion(names, fake_call, mode="deep", budget_seconds=2.0, count=10)

    assert out["success"] is True
    assert out["providers_tried"] == names
    assert out["providers_succeeded"] == ["none", "tuple", "mixed", "empty"]
    assert out["provider_failures"] == [
        {"provider": "boom", "error": "provider exploded"},
        {"provider": "invalid", "error": "provider returned invalid result type: dict"},
    ]
    assert [row["url"] for row in out["results"]] == [
        "https://example.com/tuple",
        "https://example.com/good",
    ]
    tuple_row, good_row = out["results"]
    assert tuple_row["title"] == "Tuple"
    assert tuple_row["seenIn"] == ["tuple"]
    assert tuple_row["confidence"] == "low"
    assert good_row["title"] == "Good"
    assert good_row["seenIn"] == ["mixed"]
    assert good_row["provider_rank"] == 6  # mixed 列表中的枚举下标
    assert good_row["agreement_count"] == 1
    assert good_row["confidence"] == "low"
    assert good_row["uncertain"] is True

    fusion = out["fusion"]
    assert fusion["mode"] == "deep"
    assert fusion["provider_limit"] == 6
    assert fusion["succeeded"] == ["none", "tuple", "mixed", "empty"]
    assert fusion["failed"] == ["boom", "invalid"]
    assert fusion["timed_out"] == []
    assert fusion["low_confidence"] is True
    assert fusion["result_count"] == 2


def test_run_fusion_all_providers_fail_returns_structured_empty_result():
    def fake_call(name: str):
        if name == "alpha":
            raise ValueError("down")
        raise RuntimeError()

    out = run_fusion(["alpha", "beta"], fake_call, mode="balanced", budget_seconds=1.0, count=5)

    assert out["success"] is False
    assert out["provider"] == "fusion"
    assert out["engine"] == "fusion"
    assert out["results"] == []
    assert out["result_count"] == 0
    assert out["providers_tried"] == ["alpha", "beta"]
    assert out["providers_succeeded"] == []
    assert out["provider_failures"] == [
        {"provider": "alpha", "error": "down"},
        {"provider": "beta", "error": "RuntimeError"},
    ]
    fusion = out["fusion"]
    assert fusion["mode"] == "balanced"
    assert fusion["provider_limit"] == 3
    assert fusion["budget_seconds"] == pytest.approx(1.0)
    assert fusion["elapsed_ms"] >= 0
    assert fusion["succeeded"] == []
    assert fusion["failed"] == ["alpha", "beta"]
    assert fusion["timed_out"] == []
    assert fusion["low_confidence"] is True
    assert fusion["result_count"] == 0


def test_run_fusion_provider_returning_empty_list_is_success_not_failure():
    out = run_fusion(
        ["alpha", "beta"],
        lambda name: [],
        mode="balanced",
        budget_seconds=1.0,
        count=5,
    )
    assert out["success"] is False
    assert out["results"] == []
    assert out["result_count"] == 0
    assert out["providers_succeeded"] == ["alpha", "beta"]
    assert out["provider_failures"] == []
    assert out["fusion"]["succeeded"] == ["alpha", "beta"]
    assert out["fusion"]["failed"] == []
    assert out["fusion"]["timed_out"] == []
    assert out["fusion"]["low_confidence"] is True


def test_run_fusion_without_providers_returns_empty_without_calling_provider():
    called: list[str] = []
    out = run_fusion([], lambda name: called.append(name) or [], mode="deep", budget_seconds=1.0, count=10)
    assert called == []
    assert out["success"] is False
    assert out["results"] == []
    assert out["result_count"] == 0
    assert out["providers_tried"] == []
    assert out["providers_succeeded"] == []
    assert out["provider_failures"] == []
    fusion = out["fusion"]
    assert fusion["mode"] == "deep"
    assert fusion["provider_limit"] == 6
    assert fusion["budget_seconds"] == pytest.approx(1.0)
    assert fusion["elapsed_ms"] >= 0
    assert fusion["succeeded"] == []
    assert fusion["failed"] == []
    assert fusion["timed_out"] == []
    assert fusion["low_confidence"] is True
    assert fusion["result_count"] == 0


def test_run_fusion_deduplicates_and_caps_providers_to_mode_limit():
    called: list[str] = []

    def fake_call(name: str):
        called.append(name)
        return [_fusion_row(name, f"https://example.com/{name}")]

    out = run_fusion(
        ["Alpha", "beta", "alpha", "gamma", "delta"],
        fake_call,
        mode="balanced",
        budget_seconds=1.0,
        count=5,
    )
    assert out["providers_tried"] == ["alpha", "beta", "gamma"]
    assert sorted(called) == ["alpha", "beta", "gamma"]
    assert out["fusion"]["provider_limit"] == 3
    assert "delta" not in called


@pytest.mark.parametrize("mode", ["", "fast", None])
def test_run_fusion_rejects_invalid_mode(mode):
    with pytest.raises(ValueError):
        run_fusion(["alpha"], lambda name: [], mode=mode, budget_seconds=1.0)


def test_run_fusion_validates_callable_count_and_budget():
    def fake_call(name: str):
        return []

    with pytest.raises(TypeError):
        run_fusion(["alpha"], None, mode="balanced", budget_seconds=1.0)
    for bad_count in (0, -1, True, 1.5, "10"):
        with pytest.raises(ValueError):
            run_fusion(["alpha"], fake_call, mode="balanced", budget_seconds=1.0, count=bad_count)
    for bad_budget in (0, -0.1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            run_fusion(["alpha"], fake_call, mode="balanced", budget_seconds=bad_budget)
    for bad_budget_type in (True, "1"):
        with pytest.raises(TypeError):
            run_fusion(["alpha"], fake_call, mode="balanced", budget_seconds=bad_budget_type)
    with pytest.raises(TypeError):
        run_fusion(None, fake_call, mode="balanced", budget_seconds=1.0)
    with pytest.raises(TypeError):
        run_fusion(["alpha", 7], fake_call, mode="balanced", budget_seconds=1.0)


# ---------------------------------------------------------------------------
# 运行期共享预算接入
# ---------------------------------------------------------------------------


def test_budget_reads_runtime_setting_live_with_default_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))

    def fake_call(name: str):
        return [_fusion_row(name, f"https://example.com/{name}")]

    assert get_fusion_budget_seconds() == float(DEFAULT_FUSION_BUDGET_SECONDS)
    try:
        runtime_settings.set_runtime_settings({"fusion_search_budget_seconds": 7})
        assert get_fusion_budget_seconds() == 7.0
        first = run_fusion(["alpha"], fake_call, mode="balanced", count=5)
        assert first["fusion"]["budget_seconds"] == 7.0

        # 不需要重新导入或重启：下一次调用实时读到新覆盖值。
        runtime_settings.set_runtime_settings({"fusion_search_budget_seconds": 9})
        assert get_fusion_budget_seconds() == 9.0
        second = run_fusion(["alpha"], fake_call, mode="balanced", count=5)
        assert second["fusion"]["budget_seconds"] == 9.0

        # 显式传入预算仍优先于运行期覆盖。
        explicit = run_fusion(["alpha"], fake_call, mode="balanced", budget_seconds=0.5, count=5)
        assert explicit["fusion"]["budget_seconds"] == pytest.approx(0.5)

        runtime_settings.set_runtime_settings({"fusion_search_budget_seconds": None})
        assert get_fusion_budget_seconds() == float(DEFAULT_FUSION_BUDGET_SECONDS)
        third = run_fusion(["alpha"], fake_call, mode="balanced", count=5)
        assert third["fusion"]["budget_seconds"] == float(DEFAULT_FUSION_BUDGET_SECONDS)
    finally:
        runtime_settings.set_runtime_settings({"fusion_search_budget_seconds": None})


def test_budget_falls_back_when_runtime_read_fails(monkeypatch):
    import smart3w_runtime_settings as runtime_module

    def broken_get(key: str, fallback: int):
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(runtime_module, "get_runtime_setting", broken_get)
    assert get_fusion_budget_seconds() == float(DEFAULT_FUSION_BUDGET_SECONDS)


def test_run_fusion_prefers_materially_richer_text_fields_but_keeps_similar_primary():
    def fake_call(name: str):
        if name == "alpha":
            return [
                {
                    "title": "Home",
                    "url": "https://example.com/article",
                    "snippet": "Short summary without details.",
                    "content": "tiny",
                    "published_at": "2026-01-01T00:00:00Z",
                    "provider": "alpha",
                }
            ]
        if name == "beta":
            return [
                {
                    "title": "A much richer guide to reliable web search systems",
                    "url": "https://example.com/article?utm_source=beta",
                    "snippet": "Short summary without details. Added context about architecture, budgets and retries.",
                    "content": "A long and complete article body covering search orchestration and providers.",
                    "published_at": "2026-02-01T00:00:00Z",
                    "provider": "beta",
                }
            ]
        return [
            {
                "title": "Gamma heading",
                "url": "https://example.com/article?utm_source=gamma",
                "snippet": "Short summary without details, beta plus gamma.",
            }
        ]

    out = run_fusion(["alpha", "beta", "gamma"], fake_call, mode="balanced", budget_seconds=1.0, count=5)
    merged = out["results"][0]
    # 显著更丰富的标题/正文/摘要替换主来源的弱文本；published_at 仍保留首个有效值。
    assert merged["title"] == "A much richer guide to reliable web search systems"
    assert merged["content"] == "A long and complete article body covering search orchestration and providers."
    assert merged["snippet"].endswith("Added context about architecture, budgets and retries.")
    assert merged["published_at"] == "2026-01-01T00:00:00Z"
    assert merged["provider"] == "alpha"
    assert merged["agreement_count"] == 3


def test_run_fusion_max_results_overrides_default_prefilter_cap():
    def fake_call(name: str):
        return [
            {"title": f"{name}-{index}", "url": f"https://example.com/{name}/{index}", "provider_rank": index}
            for index in range(5)
        ]

    default = run_fusion(["alpha", "beta"], fake_call, mode="balanced", budget_seconds=1.0, count=1)
    assert default["result_count"] == 2
    expanded = run_fusion(
        ["alpha", "beta"],
        fake_call,
        mode="balanced",
        budget_seconds=1.0,
        count=1,
        max_results=10,
    )
    assert expanded["result_count"] == 10
    assert len({row["url"] for row in expanded["results"]}) == 10
    for bad in (0, -1, True, 1.5, "10"):
        with pytest.raises(ValueError):
            run_fusion(["alpha"], fake_call, mode="balanced", budget_seconds=1.0, max_results=bad)
