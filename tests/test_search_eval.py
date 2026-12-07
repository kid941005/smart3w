"""搜索评估集 schema、命中评分与运行器。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_eval import load_queries, run_evaluation, score_results, summarize  # noqa: E402


def test_eval_dataset_has_30_to_50_unique_queries():
    queries = load_queries()
    assert 30 <= len(queries) <= 50
    assert len({item["id"] for item in queries}) == len(queries)
    assert all(item["expect_domains"] or item["expect_terms"] for item in queries)


def test_score_results_domain_and_term_hit():
    spec = {
        "expect_domains": ["example.com"],
        "expect_terms": ["needle"],
    }
    results = [
        {"url": "https://other.com/a", "title": "other"},
        {"url": "https://docs.example.com/b", "title": "needle in title"},
    ]
    score = score_results(results, spec, k=10)
    assert score["hit_at_k"] is True
    assert score["domain_rank"] == 2
    assert score["term_rank"] == 2
    assert score["first_hit_rank"] == 2
    assert score["mrr"] == 0.5


def test_score_results_misses_and_metrics():
    spec = {"expect_domains": ["example.com"], "expect_terms": ["needle"]}
    score = score_results([{"url": "https://other.com/a", "title": "hay"}], spec, k=10)
    assert score["hit_at_k"] is False
    assert score["mrr"] == 0.0

    summary = summarize([score, {**score, "result_count": 3, "published_count": 1, "content_count": 2}])
    assert summary["queries"] == 2
    assert summary["hit_rate"] == 0.0
    assert summary["avg_result_count"] == 2.0


def test_run_evaluation_handles_errors_and_progress():
    specs = [
        {"id": "ok", "query": "q1", "expect_domains": ["example.com"], "expect_terms": [], "count": 10},
        {"id": "bad", "query": "q2", "expect_domains": ["example.com"], "expect_terms": [], "count": 10},
    ]

    def fake_search(spec):
        if spec["id"] == "bad":
            raise RuntimeError("boom")
        return {
            "success": True,
            "provider": "searxng",
            "results": [{"url": "https://example.com/a", "title": "ok"}],
        }

    seen = []
    report = run_evaluation(specs, fake_search, progress=lambda spec, row: seen.append(row["id"]))
    assert seen == ["ok", "bad"]
    assert report["summary"]["success_rate"] == 0.5
    assert report["summary"]["hit_rate"] == 0.5
    assert report["queries"][1]["error"] == "boom"
