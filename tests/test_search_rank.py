"""统一结果契约、重排与多样性选择。"""

from datetime import datetime, timezone

import smart3w_rank as rank_mod
from smart3w_query import parse_query
from smart3w_rank import (
    authority_score,
    dedupe_results,
    finalize_results,
    freshness_score,
    rank_result,
    relevance_score,
    select_diverse,
)


def test_authority_score_tiers():
    assert authority_score("https://www.nasa.gov/mission") == 4
    assert authority_score("https://developer.mozilla.org/en-US/") == 4
    assert authority_score("https://en.wikipedia.org/wiki/Python") == 3
    assert authority_score("https://medium.com/@x/post") == 2
    assert authority_score("https://random.example/post") == 1


def test_freshness_halves_every_180_days():
    now = datetime(2025, 1, 1, tzinfo=timezone.utc)
    assert freshness_score("2025-01-01T00:00:00Z", now) == 1.0
    half = freshness_score("2024-07-05T00:00:00Z", now)
    assert 0.49 <= half <= 0.51
    assert freshness_score(None, now) == 0.5
    old = freshness_score("2023-01-01T00:00:00Z", now)
    assert 0.0 <= old < 0.1


def test_relevance_uses_query_and_intent():
    result = {"title": "Rust async runtime", "snippet": "tokio and async-std"}
    score = relevance_score("rust async runtime", "", result)
    assert score == 1.0
    mixed = relevance_score("rust async runtime", "tokio", result)
    assert mixed >= score


def test_rank_result_fills_contract_and_score():
    result = {
        "title": "Rust async runtime",
        "url": "https://docs.rs/tokio",
        "snippet": "tokio runtime",
    }
    ranked = rank_result(result, "rust async runtime", "tokio")
    assert ranked is result
    assert ranked["authority"] == 1
    assert 0.0 <= ranked["relevance"] <= 1.0
    assert 0.0 <= ranked["rerank_score"] <= 3.0
    assert ranked["summary"] == "tokio runtime"
    assert ranked["site_name"] == "docs.rs"


def test_rank_result_treats_invalid_authority_as_unknown():
    result = {
        "title": "Example",
        "url": "https://example.com/post",
        "snippet": "example",
        "authority": -1,
    }
    rank_result(result, "example")
    assert result["authority"] == 1
    assert 0.0 <= result["rerank_score"] <= 3.0


def test_rank_result_keeps_zero_authority():
    result = {
        "title": "Example",
        "url": "https://example.com/post",
        "snippet": "example",
        "authority": 0,
    }
    rank_result(result, "example")
    assert result["authority"] == 0


def test_rank_result_preserves_provider_rerank_and_quality():
    result = {
        "title": "Tokio",
        "url": "https://tokio.rs",
        "snippet": "async runtime",
        "provider": "deepseek",
        "score": 2.6,
    }
    rank_result(result, "async runtime")
    assert result["provider_score"] == 2.6
    assert result["provider_signal"] == 0.8667
    assert result["quality"] == "high"


def test_finalize_uses_provider_signal_as_tiebreaker():
    parsed = parse_query("q")
    low = {
        "title": "low",
        "url": "https://same.example/1",
        "snippet": "q",
        "provider": "deepseek",
        "provider_rank": 0,
        "score": 0.2,
    }
    high = {
        "title": "high",
        "url": "https://same.example/2",
        "snippet": "q",
        "provider": "deepseek",
        "provider_rank": 0,
        "score": 2.8,
    }
    final = finalize_results([low, high], parsed, 10)
    assert final[0]["url"] == "https://same.example/2"


def test_dedupe_merges_near_duplicates_and_providers():
    first = {
        "title": "Same result title here",
        "url": "https://a.example/post",
        "snippet": "same snippet text for duplicate detection",
        "provider": "deepseek",
        "providers": ["deepseek"],
        "engines": ["deepseek"],
    }
    second = {
        "title": "Same result title here",
        "url": "https://b.example/post",
        "snippet": "same snippet text for duplicate detection",
        "provider": "tavily",
        "providers": ["tavily"],
        "engines": ["tavily"],
    }
    merged = dedupe_results([first, second], "same result")
    assert len(merged) == 1
    assert merged[0]["providers"] == ["deepseek", "tavily"]


def test_dedupe_ranks_event_cluster_then_reranks_selected_representative(monkeypatch):
    original_rank_result = rank_mod.rank_result
    calls = []

    def counting_rank_result(result, query, intent="", now=None):
        calls.append(result.get("url"))
        return original_rank_result(result, query, intent, now=now)

    monkeypatch.setattr(rank_mod, "rank_result", counting_rank_result)
    first = {
        "title": "Same result title for ranking cache",
        "url": "https://a.example/post",
        "snippet": "same snippet text repeated enough for duplicate detection",
        "providers": ["deepseek"],
    }
    unchanged = {
        "title": "Completely distinct database indexing guide",
        "url": "https://c.example/database",
        "snippet": "unrelated content about B-tree storage and query planning",
    }
    second = {
        "title": "Same result title for ranking cache",
        "url": "https://b.example/post",
        "snippet": "same snippet text repeated enough for duplicate detection",
        "providers": ["tavily"],
    }
    merged = dedupe_results([first, unchanged, second], "same result database indexing")
    assert len(merged) == 2
    assert calls == [
        "https://a.example/post",
        "https://b.example/post",
        "https://a.example/post",
        "https://c.example/database",
    ]


def test_select_diverse_caps_same_domain_and_backfills():
    results = [{"url": f"https://same.example/{i}", "title": f"t{i}"} for i in range(5)] + [
        {"url": "https://other.example/x", "title": "other"}
    ]
    picked = select_diverse(results, 3, max_per_domain=2)
    assert len(picked) == 3
    assert sum(1 for item in picked if "same.example" in item["url"]) == 2
    backfilled = select_diverse(results, 4, max_per_domain=2)
    assert len(backfilled) == 4


def test_finalize_filters_and_sorts():
    parsed = parse_query("site:example.com python")
    results = [
        {"title": "python", "url": "https://example.com/a", "snippet": "python"},
        {"title": "python", "url": "https://other.com/b", "snippet": "python"},
    ]
    final = finalize_results(results, parsed, 10, "")
    assert [item["url"] for item in final] == ["https://example.com/a"]
    assert final[0]["rerank_score"] >= 0
