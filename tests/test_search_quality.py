"""搜索质量模块：多语言相关性、质量识别、来源共识与默认策略建议的回归测试。"""

from __future__ import annotations

import copy

from smart3w_query import parse_query
from smart3w_rank import (
    dedupe_results,
    finalize_results,
    rank_result,
    select_diverse,
)
from smart3w_search_quality import (
    analyze_consensus,
    analyze_query,
    analyze_relevance,
    assess_content_quality,
    char_ngram_similarity,
    recommend_search_strategy,
    tokenize_latin,
)


def test_tokenize_latin_handles_identifiers_and_full_width():
    assert tokenize_latin("Search_API settings.yml / run_until_complete") == [
        "search",
        "api",
        "settings",
        "yml",
        "run",
        "until",
        "complete",
    ]
    assert tokenize_latin("Ｄｏｃｋｅｒ ＡＰＩ") == ["docker", "api"]
    assert tokenize_latin("") == []


def test_query_analysis_filters_english_and_chinese_stopwords_but_keeps_content():
    en = analyze_query("how to configure the Rust async runtime")
    en_keys = [term.key for term in en.terms]
    assert "configure" in en_keys and "rust" in en_keys and "runtime" in en_keys
    assert "how" not in en_keys and "the" not in en_keys
    cjk = analyze_query("如何配置 searxng 的 json 格式")
    cjk_keys = [term.key for term in cjk.terms]
    assert "searxng" in cjk_keys and "json" in cjk_keys
    assert "配置" in cjk_keys and "格式" in cjk_keys
    assert "如何" not in cjk_keys and "的" not in cjk_keys


def test_quoted_phrase_and_operators_are_parsed_explicitly():
    quoted = analyze_query('"multi stage" build site:docs.docker.com -jobs')
    assert "multi stage" in quoted.phrases
    keys = [term.key for term in quoted.terms]
    assert "jobs" not in keys and "docs" not in keys
    plain = analyze_query("docker build multi stage")
    assert "stage" in [term.key for term in plain.terms]


def test_relevance_prefers_title_then_summary_then_snippet_then_content():
    query = "kubernetes deployment"
    title_only = {"title": "Kubernetes deployment guide"}
    summary_only = {"summary": "Kubernetes deployment guide"}
    snippet_only = {"snippet": "Kubernetes deployment guide"}
    content_only = {"content": "Kubernetes deployment guide"}
    scores = [
        analyze_relevance(query, item)["score"] for item in (title_only, summary_only, snippet_only, content_only)
    ]
    assert scores[0] > scores[1] > scores[2] > scores[3] > 0.0


def test_relevance_proximity_rewards_terms_close_together():
    query = "rust async runtime"
    near = analyze_relevance(query, {"title": "Rust async runtime"})
    far = analyze_relevance(
        query,
        {
            "title": "Rust programming notes",
            "snippet": (
                "Rust programming notes cover async patterns and many other "
                "engineering topics, while the runtime section explains scheduling "
                "and other odds and ends."
            ),
        },
    )
    assert near["score"] > far["score"]
    assert near["proximity"] == 1.0
    assert far["proximity"] is not None and far["proximity"] < near["proximity"]
    unrelated = analyze_relevance("rust async runtime", {"title": "Cooking recipes", "snippet": "bake bread"})
    assert unrelated["score"] == 0.0


def test_relevance_handles_chinese_queries_and_excludes_single_char_noise():
    result = {"title": "SearXNG 配置指南", "snippet": "在 settings.yml 中开启 json 格式。"}
    info = analyze_relevance("如何配置 searxng 的 json 格式", result)
    assert info["score"] > 0.9
    assert set(info["matched_terms"]) == {"searxng", "json", "配置", "格式"}
    assert "的" not in info["matched_terms"] and "如何" not in info["matched_terms"]
    chinese = analyze_relevance(
        "python 异步",
        {"title": "Python 异步编程指南", "snippet": "使用 asyncio 编写异步程序。"},
    )
    assert chinese["score"] > 0.9
    assert chinese["title_coverage"] == 1.0
    unrelated = analyze_relevance("python 异步", {"title": "Python 烹饪指南", "snippet": "平底锅美食"})
    assert unrelated["score"] < chinese["score"]


def test_relevance_identifier_splitting_and_curated_synonyms():
    identifier = analyze_relevance(
        "search_api settings.yml",
        {"title": "How to configure search API", "snippet": "Enable the JSON format in settings.yml."},
    )
    assert identifier["score"] > 0.9
    assert {"search", "api", "settings", "yml"} <= set(identifier["matched_terms"])
    synonym = analyze_relevance(
        "docker multistage",
        {"title": "Docker 多阶段构建", "snippet": "多阶段镜像", "content": "multi-stage build"},
    )
    assert synonym["score"] > 0.85
    assert "multistage" in synonym["synonym_terms"]
    cross_lingual = analyze_relevance(
        "async runtime",
        {"title": "异步运行时", "snippet": "Async Rust runtime"},
    )
    assert cross_lingual["score"] > 0.85
    assert "runtime" in cross_lingual["synonym_terms"]  # 策划同义词表，非神经 embedding


def test_relevance_tolerates_small_typos_with_char_ngrams():
    assert char_ngram_similarity("kubenetes", "kubernetes") > 0.8
    assert char_ngram_similarity("kubernetes", "cooking") == 0.0
    typo = analyze_relevance("kubernets", {"title": "Kubernetes 部署", "snippet": "容器编排"})
    assert typo["score"] > 0.4
    assert typo["fuzzy_terms"] == ["kubernets"]
    unrelated = analyze_relevance("kubernets", {"title": "Cooking recipes", "snippet": "bake bread"})
    assert unrelated["score"] == 0.0


def test_intent_only_adds_positive_boost_when_matched():
    query = "rust async runtime"
    tutorial_like = {
        "title": "Rust tutorial for beginners",
        "snippet": "Step by step tutorial with examples.",
    }
    plain = analyze_relevance(query, tutorial_like)
    boosted = analyze_relevance(query, tutorial_like, intent="tutorial")
    assert plain["intent_applied"] is False and plain["intent_score"] == 0.0
    assert boosted["intent_applied"] is True and boosted["intent_score"] > 0.0
    assert boosted["score"] > plain["score"]
    unmatched_intent = analyze_relevance(query, tutorial_like, intent="kubernetes helm chart")
    assert unmatched_intent["intent_score"] == 0.0
    assert unmatched_intent["score"] == plain["score"]


def test_quality_keeps_official_docs_and_legit_tutorials_clean():
    official = assess_content_quality(
        {
            "title": "Event Loop — Python documentation",
            "snippet": (
                "The event loop is the core of every asyncio application. "
                "The event loop runs asynchronous tasks and callbacks, performs "
                "network IO operations, and runs subprocesses."
            ),
        },
        "python asyncio event loop run_until_complete",
    )
    assert official["score"] == 1.0
    assert official["flags"] == []
    assert official["template"] is False and official["empty"] is False
    chinese_tutorial = assess_content_quality(
        {
            "title": "Docker 部署 Python 应用：单阶段构建教程",
            "snippet": "docker python image 入门：直接把代码 COPY 进基础镜像并运行 pip install。",
        },
        "docker multi-stage build python slim image",
    )
    assert chinese_tutorial["score"] == 1.0
    assert chinese_tutorial["flags"] == []
    # 弱推广词“教程”保留在命中明细中但不单独扣分/打标
    assert chinese_tutorial["promo_hits"]
    assert chinese_tutorial["promo_score"] < 0.2


def test_quality_detects_empty_and_template_pages():
    empty = assess_content_quality({}, "python asyncio")
    assert empty["empty"] is True
    assert empty["template"] is False
    assert "empty" in empty["flags"]
    assert empty["score"] <= 0.1
    blank = assess_content_quality({"title": "   ", "snippet": "", "content": ""}, "query")
    assert blank["empty"] is True
    template = assess_content_quality(
        {"title": "Just a moment...", "snippet": "Enable JavaScript and cookies to continue"},
        "python asyncio",
    )
    assert template["template"] is True
    assert "template" in template["flags"]
    assert template["score"] < 0.6


def test_quality_flags_promotional_and_full_query_stuffing_spam():
    spam = assess_content_quality(
        {
            "title": "Python Asyncio Event Loop 完整教程",
            "snippet": "python asyncio event loop 一键复制代码，零基础入门。",
        },
        "python asyncio event loop",
    )
    assert spam["score"] < 0.5
    assert "promotional" in spam["flags"]
    assert "keyword_stuffing" in spam["flags"]
    assert spam["promo_score"] >= 0.8
    assert spam["stuffing_score"] > 0.0
    cn_spam = assess_content_quality(
        {
            "title": "Python 异步编程 一键复制代码 零基础入门",
            "snippet": "python 异步 编程 完整教程 限时免费领取 加微信 收藏即用",
        },
        "python 异步 编程",
    )
    assert cn_spam["score"] < 0.5
    assert "promotional" in cn_spam["flags"]


def test_quality_flags_cjk_repetition_stuffing_but_not_normal_docs():
    stuffed = assess_content_quality(
        {"title": "异步编程", "snippet": "异步异步异步 Python Python Python Python Python"},
        "python 异步 编程",
    )
    assert stuffed["score"] < 0.85
    assert "keyword_stuffing" in stuffed["flags"]
    assert stuffed["stuffing_score"] > 0.5
    normal = assess_content_quality(
        {
            "title": "Python 异步编程：asyncio 事件循环详解",
            "snippet": "使用 async/await 编写异步程序，理解事件循环如何调度协程。",
        },
        "python 异步 编程",
    )
    assert normal["score"] >= 0.99
    assert normal["flags"] == []


def test_consensus_values_distinct_providers_over_duplicate_engines():
    single = analyze_consensus({"provider": "deepseek"})
    assert single["provider_count"] == 1 and single["score"] == 0.3333
    distinct = analyze_consensus(
        {"provider": "deepseek", "providers": ["deepseek", "tavily"], "engines": ["deepseek", "tavily"]}
    )
    duplicate_engines = analyze_consensus({"provider": "deepseek", "engines": ["a", "b", "c"]})
    assert distinct["provider_count"] == 2 and distinct["engine_count"] == 2
    assert duplicate_engines["provider_count"] == 1 and duplicate_engines["engine_count"] == 3
    assert distinct["score"] > duplicate_engines["score"]
    assert distinct["score"] == 0.6667
    assert duplicate_engines["score"] == 0.6
    three = analyze_consensus({"providers": ["deepseek", "tavily", "searxng"], "engines": ["a", "b", "c"]})
    assert three["score"] == 1.0


def test_consensus_integrates_authority_relevance_and_quality_with_neutral_missing():
    base = {"providers": ["deepseek", "tavily"], "engines": ["deepseek", "tavily"]}
    neutral = analyze_consensus(base)
    assert neutral["authority_factor"] == 1.0
    assert neutral["evidence_factor"] == 1.0
    assert neutral["quality_factor"] == 1.0
    strong = analyze_consensus(base, relevance=1.0, authority=3, content_quality=1.0)
    assert strong["score"] == 0.62
    assert 0.9 < strong["authority_factor"] < 1.0
    weak = analyze_consensus(base, relevance=0.0, authority=1, content_quality=0.0)
    assert weak["score"] < strong["score"] < neutral["score"]
    assert weak["evidence_factor"] < strong["evidence_factor"]
    assert weak["quality_factor"] < strong["quality_factor"]
    assert strong["provider_count"] == weak["provider_count"] == 2


def test_consensus_reads_metadata_and_ignores_fusion_pseudo_source():
    info = analyze_consensus(
        {
            "provider": "fusion",
            "providers": ["deepseek", "tavily", "fusion"],
            "seenIn": ["searxng"],
            "engines": ["google", "bing", "fusion"],
        }
    )
    assert "fusion" not in info["providers"]
    assert set(info["providers"]) == {"deepseek", "tavily", "searxng"}
    assert info["provider_count"] == 3
    assert info["engine_count"] == 2


def test_rank_result_emits_quality_factor_breakdown_and_reason_without_losing_provider_meta():
    docs = {
        "title": "Event Loop — Python documentation",
        "url": "https://docs.python.org/3/library/asyncio-eventloop.html",
        "snippet": "The event loop is the core of every asyncio application. The event loop runs tasks.",
    }
    spam = {
        "title": "Python Asyncio Event Loop 完整教程",
        "url": "https://spam.example/x",
        "snippet": "python asyncio event loop 一键复制代码，零基础入门。",
        "provider": "deepseek",
        "score": 2.6,
    }
    ranked_docs = rank_result(docs, "python asyncio event loop")
    ranked_spam = rank_result(spam, "python asyncio event loop")
    assert ranked_docs["authority"] == 4
    assert 0.0 <= ranked_docs["search_quality"]["score"] <= 1.0
    assert 0.55 <= ranked_docs["quality_factor"] <= 1.0
    assert ranked_docs["quality_factor"] > ranked_spam["quality_factor"]
    assert ranked_docs["rerank_score"] > ranked_spam["rerank_score"]
    breakdown = ranked_docs["rank_breakdown"]
    assert set(breakdown) >= {
        "weights",
        "components",
        "weighted_base",
        "rerank_score",
        "relevance",
        "consensus",
        "content_quality",
    }
    assert set(breakdown["components"]) >= {
        "relevance",
        "authority",
        "freshness",
        "consensus",
        "content_quality",
        "quality_factor",
    }
    assert "质量系数" in ranked_docs["rank_reason"] and "相关性" in ranked_docs["rank_reason"]
    assert "权威 4/4" in ranked_docs["rank_reason"]
    assert ranked_spam["provider_score"] == 2.6
    assert ranked_spam["provider_signal"] == 0.8667
    assert ranked_spam["quality"] == "high"
    assert ranked_spam["search_quality"]["flags"]


def test_rank_result_is_idempotent_when_called_twice():
    result = {
        "title": "Rust async runtime",
        "url": "https://docs.rs/tokio/latest/tokio/runtime/struct.Runtime.html",
        "snippet": "Rust async runtime backed by Tokio.",
        "providers": ["deepseek", "tavily", "searxng"],
        "engines": ["deepseek", "tavily"],
    }
    first = rank_result(result, "rust async runtime")
    snapshot = copy.deepcopy(first)
    second = rank_result(first, "rust async runtime")
    assert second is first
    assert second["rerank_score"] == snapshot["rerank_score"]
    assert second["relevance"] == snapshot["relevance"]
    assert second["consensus"] == snapshot["consensus"]
    assert second["quality_factor"] == snapshot["quality_factor"]
    assert second["summary"] == snapshot["summary"]
    assert second["rank_reason"] == snapshot["rank_reason"]
    assert second["rank_breakdown"] == snapshot["rank_breakdown"]
    assert second["authority"] == 3


def test_finalize_results_dedupes_provider_union_and_orders_quality_correctly():
    parsed = parse_query("python asyncio event loop")
    official = {
        "title": "Event Loop — Python documentation",
        "url": "https://docs.python.org/3/library/asyncio-eventloop.html",
        "snippet": "The event loop is the core of every asyncio application. The event loop runs tasks.",
        "provider": "deepseek",
        "providers": [],
        "engines": ["google"],
    }
    duplicate_official = {
        "title": "Event Loop — Python documentation",
        "url": "https://docs.python.org/3/library/asyncio-eventloop.html",
        "snippet": "The event loop is the core of every asyncio application.",
        "provider": "tavily",
        "providers": ["tavily"],
        "engines": ["bing"],
    }
    spam = {
        "title": "Python Asyncio Event Loop 完整教程",
        "url": "https://spam.example/x",
        "snippet": "python asyncio event loop 一键复制代码，零基础入门。",
        "provider": "deepseek",
    }
    final = finalize_results([spam, duplicate_official, official], parsed, 10, "tutorial")
    assert len(final) == 2
    assert final[0]["url"].startswith("https://docs.python.org/")
    assert final[0]["rerank_score"] > final[1]["rerank_score"]
    assert set(final[0]["providers"]) == {"deepseek", "tavily"}
    assert set(final[0]["engines"]) == {"google", "bing"}
    again = finalize_results(list(final), parsed, 10, "tutorial")
    assert [item["url"] for item in again] == [item["url"] for item in final]
    assert [item["rerank_score"] for item in again] == [item["rerank_score"] for item in final]


def test_dedupe_keeps_target_provider_even_when_providers_metadata_missing():
    first = {
        "title": "Python asyncio event loop guide",
        "url": "https://a.example/post",
        "snippet": "same snippet text for duplicate detection",
        "provider": "deepseek",
    }
    second = {
        "title": "Same result title here",
        "url": "https://a.example/post",
        "snippet": "same snippet text for duplicate detection",
        "provider": "tavily",
        "providers": ["tavily"],
    }
    merged = dedupe_results([first, second], "python asyncio event loop")
    assert len(merged) == 1
    assert set(merged[0]["providers"]) == {"deepseek", "tavily"}


def test_select_diverse_keeps_signature_and_quality_ordering():
    results = [
        {"title": "A", "url": "https://same.example/a", "snippet": "one", "rerank_score": 2.5},
        {"title": "B", "url": "https://same.example/b", "snippet": "two", "rerank_score": 2.4},
        {"title": "C", "url": "https://same.example/c", "snippet": "three", "rerank_score": 2.3},
        {"title": "D", "url": "https://other.example/d", "snippet": "four", "rerank_score": 2.2},
    ]
    picked = select_diverse(results, 3, max_per_domain=2)
    assert len(picked) == 3
    assert sum("same.example" in item["url"] for item in picked) == 2
    assert [item["rerank_score"] for item in picked] == [2.5, 2.4, 2.2]


def _healthy_metrics(**overrides):
    metrics = {
        "free_available": True,
        "free_success_rate": 0.98,
        "free_p95_ms": 1200,
        "paid_available": True,
        "paid_provider": "deepseek",
        "paid_success_rate": 0.99,
        "paid_p95_ms": 1800,
        "paid_quota_remaining": 500,
        "fusion_ndcg": 0.92,
        "single_ndcg": 0.86,
        "latency_budget_ms": 5000,
        "fusion_overhead_ms": 800,
    }
    metrics.update(overrides)
    return metrics


def test_recommend_multi_only_when_quality_gain_cost_and_health_all_pass():
    metrics = _healthy_metrics()
    original = copy.deepcopy(metrics)
    rec = recommend_search_strategy(metrics)
    assert rec["strategy"] == "multi" and rec["fusion"] is True
    assert rec["fusion_mode"] == "balanced"
    assert rec["inputs_used"]["quality_gain"] == 0.92 - 0.86
    assert rec["thresholds"]["latency_budget_ms"] == 5000
    assert rec["thresholds"]["fusion_overhead_ms"] == 800
    assert len(rec["reasons"]) >= 4
    assert metrics == original
    assert any("2600ms≤5000ms" in reason for reason in rec["reasons"])


def test_recommend_free_when_gain_too_small_or_latency_over_budget():
    low_gain = _healthy_metrics(fusion_ndcg=0.90, single_ndcg=0.895)
    rec = recommend_search_strategy(low_gain)
    assert rec["strategy"] == "free" and rec["fusion"] is False and rec["fusion_mode"] is None
    assert any("低于阈值" in reason for reason in rec["reasons"])
    too_slow = _healthy_metrics(free_p95_ms=5000, paid_p95_ms=3000, fusion_overhead_ms=1500, latency_budget_ms=6000)
    rec_slow = recommend_search_strategy(too_slow)
    assert rec_slow["strategy"] == "free" and rec_slow["fusion"] is False
    assert any("超过预算" in reason for reason in rec_slow["reasons"])
    explicit_gain = recommend_search_strategy(_healthy_metrics(quality_gain=0.05))
    assert explicit_gain["strategy"] == "multi"
    no_gain = _healthy_metrics()
    no_gain.pop("fusion_ndcg")
    no_gain.pop("single_ndcg")
    assert recommend_search_strategy(no_gain)["strategy"] == "free"


def test_recommend_paid_provider_when_free_unhealthy_and_paid_healthy():
    rec = recommend_search_strategy(_healthy_metrics(free_available=False))
    assert rec["strategy"] == "deepseek"
    assert rec["fusion"] is False and rec["fusion_mode"] is None
    assert any("付费源 deepseek" in reason for reason in rec["reasons"])
    timeout_free = recommend_search_strategy(_healthy_metrics(free_success_rate=0.80))
    assert timeout_free["strategy"] == "deepseek"
    alt = _healthy_metrics(paid_provider="tavily")
    alt["free_available"] = False
    alt["best_paid_provider"] = "ignored"
    assert recommend_search_strategy(alt)["strategy"] == "tavily"


def test_recommend_keeps_default_when_missing_or_unhealthy_or_no_valid_provider():
    empty = recommend_search_strategy({})
    assert empty["strategy"] == "keep_default" and empty["fusion"] is False
    assert empty["fusion_mode"] is None
    assert empty["thresholds"] == {
        "min_free_success_rate": 0.95,
        "min_paid_success_rate": 0.95,
        "min_paid_quota_remaining": 50.0,
        "min_quality_gain": 0.01,
        "latency_budget_ms": 6000.0,
        "fusion_overhead_ms": 1500.0,
    }
    assert empty["inputs_used"]["free_available"] is None
    exhausted = recommend_search_strategy(_healthy_metrics(free_available=False, paid_quota_remaining=10))
    assert exhausted["strategy"] == "keep_default" and exhausted["fusion"] is False
    assert any("剩余额度" in reason for reason in exhausted["reasons"])
    for reserved in ("auto", "fusion", "free", "default", "multi"):
        rec = recommend_search_strategy(_healthy_metrics(paid_provider=reserved, free_available=False))
        assert rec["strategy"] == "keep_default"
    custom = recommend_search_strategy(_healthy_metrics(min_quality_gain=0.10, fusion_ndcg=0.95, single_ndcg=0.90))
    assert custom["strategy"] == "free"
    assert custom["thresholds"]["min_quality_gain"] == 0.10
    no_paid = recommend_search_strategy(_healthy_metrics(paid_available=False))
    assert no_paid["strategy"] == "free"
    assert no_paid["fusion"] is False
