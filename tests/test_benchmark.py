"""离线检索排序、正文抽取与页面质量门控基准测试（确定性、无网络）。"""

import copy
import json
import math
import sys
from pathlib import Path
from typing import Any, cast

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_benchmark as benchmark  # noqa: E402
from smart3w_eval import (  # noqa: E402
    evaluate_runs,
    load_runs_file,
    normalize_qrels,
    normalize_result_url,
    score_ranking,
)


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _tiny_search_payload() -> dict:
    """小型合成搜索夹具：q1 验证排除词与 qrels 等级，q2 验证跟踪参数归一化。"""
    return {
        "name": "tiny-search",
        "description": "synthetic tiny search fixture",
        "k": 2,
        "providers": ["p1", "p2"],
        "queries": [
            {
                "id": "q1",
                "query": "tokio runtime -招聘",
                "note": "",
                "qrels": {
                    "https://docs.rs/tokio/latest/tokio/runtime/index.html": 2,
                    "https://tokio.rs/": 3,
                },
                "provider_results": {
                    "p1": [
                        {
                            "url": "https://spam.example/jobs?utm_source=x",
                            "title": "tokio runtime 招聘",
                            "snippet": "高薪招聘 rust tokio runtime 工程师",
                        },
                        {
                            "url": "https://docs.rs/tokio/latest/tokio/runtime/index.html",
                            "title": "Tokio runtime module docs",
                            "snippet": "Tokio runtime documentation for async tasks.",
                        },
                    ],
                    "p2": [
                        {
                            "url": "https://tokio.rs/",
                            "title": "Tokio official runtime guide",
                            "snippet": "The Tokio runtime official guide.",
                        }
                    ],
                },
            },
            {
                "id": "q2",
                "query": "asyncio event loop docs",
                "qrels": {"https://docs.python.org/3/library/asyncio-eventloop.html": 1},
                "provider_results": {
                    "p1": [
                        {
                            "url": "https://irrelevant.example/blog",
                            "title": "Random blog",
                            "snippet": "nothing",
                        }
                    ],
                    "p2": [
                        {
                            "url": "https://docs.python.org/3/library/asyncio-eventloop.html?utm_source=test",
                            "title": "Event Loop docs",
                            "snippet": "Python asyncio event loop documentation",
                        }
                    ],
                },
            },
        ],
    }


@pytest.fixture(scope="module")
def full_report() -> dict:
    return benchmark.run_benchmark("all")


# ---------------------------------------------------------------------------
# smart3w_eval：URL/qrels 规范化与分级排序指标
# ---------------------------------------------------------------------------


def test_normalize_result_url_canonicalizes_tracking_defaults_and_invalid() -> None:
    assert (
        normalize_result_url(
            "HTTPS://WWW.Example.COM:443/api/docs/?b=2&utm_source=x&a=1&fbclid=z#frag"
        )
        == "https://example.com/api/docs?a=1&b=2"
    )
    assert normalize_result_url("http://example.com:80/a/") == "http://example.com/a"
    assert normalize_result_url("https://example.com:8443/a/") == "https://example.com:8443/a"
    assert normalize_result_url("https://example.com") == "https://example.com/"
    assert (
        normalize_result_url("https://example.com/a?z=1&ref=abc&x=2")
        == "https://example.com/a?x=2&z=1"
    )
    assert normalize_result_url("https://example.com/a?id=1") != normalize_result_url(
        "https://example.com/a?id=2"
    )
    assert normalize_result_url("https://example.com/A") != normalize_result_url(
        "https://example.com/a"
    )
    for bad in (
        "",
        "ftp://example.com/a",
        "not a url",
        "https://example.com:bad/a",
        "https://exa mple.com/a",
        None,
        123,
    ):
        assert normalize_result_url(bad) == ""


def test_normalize_qrels_canonicalizes_and_rejects_bad_input() -> None:
    assert normalize_qrels(None) == {}
    assert normalize_qrels(
        {
            "https://www.example.com/a/?utm_source=x#top": 2,
            "https://other.test/b": 0,
        }
    ) == {"https://example.com/a": 2, "https://other.test/b": 0}
    with pytest.raises(ValueError):
        normalize_qrels({})
    with pytest.raises(ValueError, match="0-3"):
        normalize_qrels({"https://example.com/a": 4})
    with pytest.raises(ValueError, match="0-3"):
        normalize_qrels({"https://example.com/a": True})
    with pytest.raises(ValueError, match="重复"):
        normalize_qrels(
            {"https://www.example.com/a": 1, "https://example.com/a/": 2}
        )
    with pytest.raises(ValueError, match="URL 非法"):
        normalize_qrels({"not-a-url": 1})


def test_score_ranking_graded_ndcg_mrr_hit_and_duplicate_urls() -> None:
    qrels = normalize_qrels(
        {
            "https://a.test/high": 3,
            "https://a.test/mid": 2,
            "https://a.test/low": 1,
            "https://a.test/zero": 0,
        }
    )
    results = [
        {"url": "https://irrelevant.test/", "title": "noise"},
        {"url": "https://a.test/high?utm_source=x", "title": "high"},
        {"url": "https://www.a.test/high#repeat", "title": "duplicate high"},
        {"url": "https://a.test/low", "title": "low"},
        {"url": "https://a.test/mid", "title": "mid outside k"},
    ]
    score = score_ranking(results, qrels, k=4)
    # 重复 high URL 占据第 3 名但不重复计 gain；mid 在第 5 名，超出 k=4。
    expected_dcg = 7 / math.log2(3) + 1 / math.log2(5)
    expected_idcg = 7 + 3 / math.log2(3) + 1 / math.log2(4)
    assert score["k"] == 4
    assert score["has_qrels"] is True
    assert score["result_count"] == 4
    assert score["first_relevant_rank"] == 2
    assert score["mrr"] == pytest.approx(0.5)
    assert score["hit_at_k"] is True
    assert score["ndcg_at_k"] == pytest.approx(expected_dcg / expected_idcg, abs=6e-5)

    capped = score_ranking(
        [{"url": "https://a.test/high"}, {"url": "https://a.test/mid"}],
        {"https://a.test/high": 1, "https://a.test/mid": 3},
        k=1,
    )
    assert capped["result_count"] == 1
    assert capped["ndcg_at_k"] == pytest.approx(1 / 7, abs=6e-5)
    assert capped["mrr"] == 1.0
    assert capped["hit_at_k"] is True


@pytest.mark.parametrize("k", [0, 101, True, 1.5, "5"])
def test_score_ranking_rejects_invalid_k(k: object) -> None:
    with pytest.raises(ValueError, match="k"):
        score_ranking([], {"https://a.test/": 1}, k=k)  # type: ignore[arg-type]


def test_score_ranking_empty_invalid_and_unjudged_results_are_division_safe() -> None:
    qrels = {"https://a.test/doc": 2}
    assert score_ranking([], qrels, k=5) == {
        "k": 5,
        "has_qrels": True,
        "result_count": 0,
        "ndcg_at_k": 0.0,
        "mrr": 0.0,
        "hit_at_k": False,
        "first_relevant_rank": 0,
    }
    noise = score_ranking(
        cast(
            Any,
            [
                {"url": "https://x.test/"},
                "not-a-mapping",
                {"title": "missing url"},
                {"url": "not-a-url"},
            ],
        ),
        qrels,
        k=3,
    )
    assert noise["result_count"] == 3
    assert noise["ndcg_at_k"] == 0.0
    assert noise["mrr"] == 0.0
    assert noise["hit_at_k"] is False
    assert noise["first_relevant_rank"] == 0
    for missing_qrels in (None, {}, {"https://a.test/doc": 0}):
        unjudged = score_ranking(
            [{"url": "https://a.test/doc"}], missing_qrels, k=5
        )
        assert unjudged["has_qrels"] is False
        assert unjudged["ndcg_at_k"] == 0.0
        assert unjudged["mrr"] == 0.0
        assert unjudged["hit_at_k"] is False


def test_evaluate_runs_missing_unknown_and_unjudged_queries() -> None:
    queries: list[dict[str, Any]] = [
        {"id": "q1", "query": "one", "qrels": {"https://a.test/": 1}},
        {"id": "q2", "query": "two", "qrels": {"https://b.test/": 2}},
        {"id": "q3", "query": "three"},
    ]
    runs: dict[str, Any] = {
        "alpha": {
            "q1": [{"url": "https://a.test"}],
            "q2": [
                {"url": "https://noise.test"},
                {"url": "https://www.b.test/?utm_source=x"},
            ],
            "ghost": [{"url": "https://b.test"}],
        },
        "beta": [{"id": "q1", "results": [{"url": "https://noise.test"}]}],
    }
    report = evaluate_runs(queries, runs, k=2)
    assert report["k"] == 2
    assert report["queries"] == ["q1", "q2", "q3"]
    assert report["qrels_queries"] == 2
    assert set(report["runs"]) == {"alpha", "beta"}

    alpha = report["runs"]["alpha"]
    rows = {row["id"]: row for row in alpha["queries"]}
    assert rows["q1"]["present"] is True
    assert rows["q1"]["has_qrels"] is True
    assert rows["q1"]["ndcg_at_k"] == 1.0
    assert rows["q1"]["mrr"] == 1.0
    assert rows["q1"]["hit_at_k"] is True
    assert rows["q2"]["present"] is True
    assert rows["q2"]["first_relevant_rank"] == 2
    assert rows["q2"]["mrr"] == 0.5
    assert rows["q2"]["ndcg_at_k"] == pytest.approx(1 / math.log2(3), abs=6e-5)
    assert rows["q3"]["present"] is False
    assert rows["q3"]["has_qrels"] is False
    assert rows["q3"]["result_count"] == 0
    assert rows["q3"]["ndcg_at_k"] == 0.0
    assert rows["q3"]["mrr"] == 0.0
    assert rows["q3"]["hit_at_k"] is False

    overall = alpha["overall"]
    assert overall["queries"] == 3
    assert overall["qrels_queries"] == 2
    assert overall["qrels_coverage"] == pytest.approx(2 / 3, abs=6e-5)
    assert overall["ndcg_at_k"] == pytest.approx((1 + 1 / math.log2(3)) / 2, abs=1e-4)
    assert overall["mrr"] == pytest.approx(0.75)
    assert overall["hit_at_k"] == 1.0
    assert overall["empty_result_queries"] == 1
    assert overall["missing_queries"] == 1
    assert overall["unknown_query_ids"] == ["ghost"]

    beta = report["runs"]["beta"]
    assert beta["overall"]["missing_queries"] == 2
    assert beta["overall"]["empty_result_queries"] == 2
    assert beta["overall"]["ndcg_at_k"] == 0.0
    assert beta["overall"]["mrr"] == 0.0
    assert beta["overall"]["hit_at_k"] == 0.0
    assert beta["overall"]["unknown_query_ids"] == []


def test_evaluate_runs_rejects_bad_run_shapes() -> None:
    queries = [{"id": "q1", "query": "one", "qrels": {"https://a.test/": 1}}]
    with pytest.raises(ValueError, match="runs"):
        evaluate_runs(queries, {})
    with pytest.raises(ValueError, match="重复"):
        evaluate_runs(queries, {"dup": {}, " dup ": {}})
    with pytest.raises(ValueError, match="重复"):
        evaluate_runs(
            [queries[0], {"id": " q1 ", "query": "two"}], {"r": {}}
        )
    with pytest.raises(ValueError, match="k"):
        evaluate_runs(queries, {"r": {}}, k=0)


def test_load_runs_file_supported_shapes_and_errors(tmp_path: Path) -> None:
    list_file = _write_json(
        tmp_path / "list.json",
        {
            "runs": [
                {"name": "named", "results": {"q1": [{"url": "https://a.test"}]}},
                {"results": [{"id": "q1", "results": [{"url": "https://b.test"}]}]},
            ]
        },
    )
    loaded = load_runs_file(list_file)
    assert set(loaded) == {"named", "list-run-2"}
    assert loaded["named"]["q1"][0]["url"] == "https://a.test"
    assert loaded["list-run-2"]["q1"] == [{"url": "https://b.test"}]

    mapping_file = _write_json(
        tmp_path / "mapping.json",
        {"runs": {"alpha": {"q1": {"results": [{"url": "https://c.test"}]}}}},
    )
    assert load_runs_file(mapping_file) == {"alpha": {"q1": [{"url": "https://c.test"}]}}

    solo_file = _write_json(
        tmp_path / "solo.json",
        {"name": "manual", "results": {"q1": [{"url": "https://d.test"}]}},
    )
    assert load_runs_file(solo_file) == {"manual": {"q1": [{"url": "https://d.test"}]}}

    direct_file = _write_json(
        tmp_path / "direct.json", {"q1": [{"url": "https://e.test"}]}
    )
    assert load_runs_file(direct_file) == {"direct": {"q1": [{"url": "https://e.test"}]}}

    with pytest.raises(ValueError, match="没有可评估"):
        load_runs_file(_write_json(tmp_path / "empty.json", {"runs": []}))
    with pytest.raises(ValueError, match="缺少 results"):
        load_runs_file(_write_json(tmp_path / "broken.json", {"runs": [{"name": "x"}]}))
    with pytest.raises(ValueError, match="名称重复"):
        load_runs_file(
            _write_json(
                tmp_path / "dup.json",
                {"runs": [{"name": "x", "results": {}}, {"name": "x", "results": {}}]},
            )
        )


# ---------------------------------------------------------------------------
# 搜索排序基准：真实 smart3w_rank / smart3w_fusion、单 run/多 run/provider 对比
# ---------------------------------------------------------------------------


def test_load_search_dataset_validation_errors(tmp_path: Path) -> None:
    base = _tiny_search_payload()
    path = tmp_path / "bad.json"

    def check(mutate, match: str) -> None:
        payload = copy.deepcopy(base)
        mutate(payload)
        _write_json(path, payload)
        with pytest.raises(ValueError, match=match):
            benchmark.load_search_dataset(path)

    check(lambda p: p.update({"k": 0}), "k")
    check(lambda p: p.update({"providers": []}), "providers")
    check(lambda p: p["providers"].append("p1"), "providers 重复")
    check(lambda p: p["queries"][0].update({"qrels": {"https://tokio.rs/": 0}}), "正相关")
    check(lambda p: p["queries"][0]["qrels"].update({"https://tokio.rs/": 4}), "qrels")
    check(lambda p: p["queries"][0].update({"id": "q1"}) or p["queries"][1].update({"id": "q1"}), "重复")
    check(lambda p: p["queries"][1]["provider_results"].update({"nope": []}), "未知 provider")
    check(lambda p: p["queries"][0]["provider_results"]["p1"].append({"title": "no url"}), "url")
    check(lambda p: p["queries"][0]["provider_results"]["p1"].append("not-an-object"), "必须是对象")

    with pytest.raises(ValueError, match="无法读取"):
        benchmark.load_search_dataset(tmp_path / "missing.json")
    _write_json(path, [])
    with pytest.raises(ValueError, match="顶层必须是对象"):
        benchmark.load_search_dataset(path)


def test_search_benchmark_tiny_fixture_is_data_driven(tmp_path: Path) -> None:
    dataset = benchmark.load_search_dataset(
        _write_json(tmp_path / "search.json", _tiny_search_payload())
    )
    report = benchmark.run_search_benchmark(dataset)
    assert report["dataset"] == "tiny-search"
    assert report["k"] == 2
    assert report["queries"] == ["q1", "q2"]
    assert list(report["runs"]) == ["baseline", "optimized", "fusion"]
    assert list(report["provider_runs"]) == ["p1", "p2"]

    baseline = report["runs"]["baseline"]["overall"]
    assert baseline["queries"] == 2
    assert baseline["qrels_queries"] == 2
    assert baseline["qrels_coverage"] == 1.0
    q1_ndcg = (3 / math.log2(3)) / (7 + 3 / math.log2(3))
    q2_ndcg = 1 / math.log2(3)
    expected_baseline_ndcg = (round(q1_ndcg, 4) + round(q2_ndcg, 4)) / 2
    assert baseline["ndcg_at_k"] == pytest.approx(expected_baseline_ndcg, abs=1e-4)
    assert baseline["mrr"] == pytest.approx(0.5)
    assert baseline["hit_at_k"] == 1.0
    assert baseline["missing_queries"] == 0
    assert baseline["empty_result_queries"] == 0

    baseline_rows = {row["id"]: row for row in report["runs"]["baseline"]["queries"]}
    assert baseline_rows["q1"]["first_relevant_rank"] == 2
    assert baseline_rows["q2"]["first_relevant_rank"] == 2

    optimized = report["runs"]["optimized"]["overall"]
    fusion = report["runs"]["fusion"]["overall"]
    assert optimized["ndcg_at_k"] > baseline["ndcg_at_k"]
    assert optimized["mrr"] == 1.0
    assert fusion["ndcg_at_k"] >= baseline["ndcg_at_k"]
    assert fusion["mrr"] >= baseline["mrr"]
    for run in (report["runs"]["optimized"], report["runs"]["fusion"]):
        for row in run["queries"]:
            assert 0.0 <= row["ndcg_at_k"] <= 1.0
            assert 0.0 <= row["mrr"] <= 1.0
            assert row["result_count"] == report["k"]

    provider_p1 = report["provider_runs"]["p1"]["overall"]
    provider_p2 = report["provider_runs"]["p2"]["overall"]
    assert provider_p1["queries"] == 2
    assert provider_p2["queries"] == 2
    assert provider_p1["ndcg_at_k"] < provider_p2["ndcg_at_k"]
    assert provider_p1["hit_at_k"] == 0.5
    assert provider_p2["hit_at_k"] == 1.0
    assert provider_p1["mrr"] == pytest.approx(0.25)


def test_search_benchmark_k_override_and_empty_results(tmp_path: Path) -> None:
    dataset = benchmark.load_search_dataset(
        _write_json(tmp_path / "search.json", _tiny_search_payload())
    )
    capped = benchmark.run_search_benchmark(dataset, k=1)
    assert capped["k"] == 1
    base_one = capped["runs"]["baseline"]["overall"]
    assert base_one["ndcg_at_k"] == 0.0
    assert base_one["mrr"] == 0.0
    assert base_one["hit_at_k"] == 0.0
    for row in capped["runs"]["baseline"]["queries"]:
        assert row["result_count"] == 1
        assert row["hit_at_k"] is False
    assert capped["runs"]["optimized"]["overall"]["ndcg_at_k"] > 0.0

    empty_payload = _tiny_search_payload()
    for query in empty_payload["queries"]:
        query["provider_results"] = {"p1": [], "p2": []}
    empty_dataset = benchmark.load_search_dataset(
        _write_json(tmp_path / "empty.json", empty_payload)
    )
    empty = benchmark.run_search_benchmark(empty_dataset)
    for name in ("baseline", "optimized", "fusion"):
        overall = empty["runs"][name]["overall"]
        assert overall["queries"] == 2
        assert overall["qrels_queries"] == 2
        assert overall["empty_result_queries"] == 2
        assert overall["missing_queries"] == 0
        assert overall["ndcg_at_k"] == 0.0
        assert overall["mrr"] == 0.0
        assert overall["hit_at_k"] == 0.0
        assert all(row["result_count"] == 0 for row in empty["runs"][name]["queries"])


def test_search_benchmark_is_deterministic_and_ignores_query_level_k(tmp_path: Path) -> None:
    payload = _tiny_search_payload()
    payload["queries"][0]["k"] = 1
    path = _write_json(tmp_path / "search.json", payload)
    first = benchmark.run_search_benchmark(benchmark.load_search_dataset(path))
    second = benchmark.run_search_benchmark(benchmark.load_search_dataset(path))
    assert first == second
    assert first["k"] == 2
    assert all(
        row["result_count"] == 2 for row in first["runs"]["baseline"]["queries"]
    )


def test_search_benchmark_extra_runs_merge_and_conflicts(tmp_path: Path) -> None:
    dataset = benchmark.load_search_dataset(
        _write_json(tmp_path / "search.json", _tiny_search_payload())
    )
    extra_runs = {
        "manual": {
            "q1": [{"url": "https://docs.rs/tokio/latest/tokio/runtime/index.html"}],
            "q2": [],
        },
        "partial": {"q1": []},
    }
    report = benchmark.run_search_benchmark(dataset, extra_runs=extra_runs)
    assert list(report["runs"]) == ["baseline", "optimized", "fusion", "manual", "partial"]
    manual = report["runs"]["manual"]["overall"]
    assert manual["queries"] == 2
    assert manual["missing_queries"] == 0
    assert manual["empty_result_queries"] == 1
    assert manual["mrr"] == pytest.approx(0.5)
    manual_rows = {row["id"]: row for row in report["runs"]["manual"]["queries"]}
    assert manual_rows["q1"]["present"] is True
    assert manual_rows["q1"]["first_relevant_rank"] == 1
    assert manual_rows["q2"]["present"] is True
    assert manual_rows["q2"]["result_count"] == 0

    partial = report["runs"]["partial"]["overall"]
    assert partial["missing_queries"] == 1
    assert partial["empty_result_queries"] == 2
    assert partial["ndcg_at_k"] == 0.0
    assert partial["hit_at_k"] == 0.0

    conflict_cases: list[dict[str, Any]] = [
        {"baseline": {}},
        {" fusion ": {}},
        {"external": {}, " external ": {}},
    ]
    for conflicts in conflict_cases:
        with pytest.raises(ValueError, match="冲突|重复"):
            benchmark.run_search_benchmark(dataset, extra_runs=conflicts)


def test_run_benchmark_extra_run_files_and_conflicts(tmp_path: Path) -> None:
    shipped = benchmark.load_search_dataset()
    run_file = _write_json(
        tmp_path / "manual.json",
        {
            "runs": [
                {
                    "name": "manual",
                    "results": {
                        "asyncio-eventloop": [
                            {"url": "https://docs.python.org/3/library/asyncio-eventloop.html"}
                        ]
                    },
                }
            ]
        },
    )
    report = benchmark.run_benchmark("search", extra_runs=[run_file])
    assert "manual" in report["search"]["runs"]
    manual_overall = report["search"]["runs"]["manual"]["overall"]
    assert manual_overall["queries"] == len(shipped["queries"])
    assert manual_overall["missing_queries"] == len(shipped["queries"]) - 1
    assert manual_overall["mrr"] == pytest.approx(1 / len(shipped["queries"]))

    duplicate = _write_json(tmp_path / "duplicate.json", {"runs": {"manual": {}}})
    with pytest.raises(ValueError, match="重复"):
        benchmark.run_benchmark("search", extra_runs=[run_file, duplicate])
    conflict = _write_json(tmp_path / "conflict.json", {"runs": {"baseline": {}}})
    with pytest.raises(ValueError, match="冲突"):
        benchmark.run_benchmark("search", extra_runs=[conflict])
    with pytest.raises(ValueError, match="仅适用"):
        benchmark.run_benchmark("pages", extra_runs=[run_file])


def test_shipped_search_fixture_separates_runs_and_providers(full_report: dict) -> None:
    report = full_report["search"]
    assert report["dataset"] == "offline-websearch-ranking"
    assert report["k"] == 5
    assert len(report["queries"]) == 5
    assert report["qrels_queries"] == 5
    assert report["providers"] == ["deepseek", "tavily", "searxng"]
    assert set(report["runs"]) == {"baseline", "optimized", "fusion"}
    assert set(report["provider_runs"]) == set(report["providers"])

    baseline = report["runs"]["baseline"]["overall"]
    optimized = report["runs"]["optimized"]["overall"]
    fusion = report["runs"]["fusion"]["overall"]
    for overall in (baseline, optimized, fusion):
        assert overall["queries"] == 5
        assert overall["qrels_queries"] == 5
        assert overall["qrels_coverage"] == 1.0
        assert overall["missing_queries"] == 0
        assert overall["empty_result_queries"] == 0
        assert 0.0 <= overall["ndcg_at_k"] <= 1.0
        assert 0.0 <= overall["mrr"] <= 1.0
        assert 0.0 <= overall["hit_at_k"] <= 1.0
    # v2.23 质量校准后 optimized 与 fusion 在人工夹具上都排到最优次序，nDCG 同为 0.979；
    # 融合可以并列但不应低于优化后的单轮排序，MRR 仍严格高于 baseline。
    assert baseline["ndcg_at_k"] < optimized["ndcg_at_k"] <= fusion["ndcg_at_k"]
    assert optimized["ndcg_at_k"] >= 0.97
    assert baseline["mrr"] < optimized["mrr"] <= fusion["mrr"]
    assert optimized["mrr"] >= 0.99
    assert optimized["hit_at_k"] == 1.0
    assert fusion["hit_at_k"] == 1.0
    for provider in report["providers"]:
        overall = report["provider_runs"][provider]["overall"]
        assert overall["queries"] == 5
        assert overall["qrels_queries"] == 5
        assert 0.0 <= overall["ndcg_at_k"] <= 1.0
        assert 0.0 <= overall["mrr"] <= 1.0
    assert report["provider_runs"]["searxng"]["overall"]["empty_result_queries"] == 1


# ---------------------------------------------------------------------------
# 正文抽取基准：真实 smart3w_core.compress_html、事实召回/噪声/结构/压缩比
# ---------------------------------------------------------------------------


def test_naive_extract_text_strips_only_tags() -> None:
    text = benchmark.naive_extract_text(
        "<p>Hello &amp; 世界</p><script>console.log(1)</script><style>.ad{display:flex}</style>"
    )
    assert text == "Hello & 世界 console.log(1) .ad{display:flex}"


def test_structure_counts_tracks_fences_tables_links_and_headings() -> None:
    markdown = "\n".join(
        [
            "Title",
            "=====",
            "",
            "## Section",
            "",
            "```python",
            "# not a heading",
            "| not | table |",
            "```",
            "",
            "| h1 | h2 |",
            "| --- | --- |",
            "| a | b |",
            "| c | d |",
            "",
            "[one](https://one.test)",
            "<https://two.test>",
            "![img](https://img.test/x.png)",
        ]
    )
    assert benchmark.structure_counts(markdown) == {
        "code_fences": 1,
        "table_rows": 3,
        "links": 2,
        "headings": 2,
    }


def test_calculate_extraction_metrics_components_and_weight_renormalization() -> None:
    html = "<p>Fact loop.run_until_complete()</p><p>noise banner</p>"
    output = (
        "## Header\n\nFact loop.run\\_until\\_complete()\n\n"
        "noise banner\n\n[doc](https://x.test)"
    )
    sample = {
        "must_include": ["Fact loop.run_until_complete()", "missing fact"],
        "noise_terms": ["noise banner", "absent ad"],
        "structure": {"headings": 1, "links": 1, "code_fences": 1},
    }
    metrics = benchmark.calculate_extraction_metrics(
        html, output, sample, {"recall": 0.5, "cleanliness": 0.3, "structure": 0.2}
    )
    assert metrics["must_include_total"] == 2
    assert metrics["must_include_matched"] == 1
    assert metrics["missing_facts"] == ["missing fact"]
    assert metrics["recall"] == 0.5
    assert metrics["noise_terms_total"] == 2
    assert metrics["noise_hits"] == ["noise banner"]
    assert metrics["noise_occurrences"] == 1
    assert metrics["cleanliness"] == 0.5
    assert metrics["structure_required"] == {"code_fences": 1, "links": 1, "headings": 1}
    assert metrics["structure_actual"]["headings"] == 1
    assert metrics["structure_actual"]["links"] == 1
    assert metrics["structure_actual"]["code_fences"] == 0
    assert metrics["structure"] == pytest.approx(2 / 3, abs=6e-5)
    assert metrics["weights_used"] == {"recall": 0.5, "cleanliness": 0.3, "structure": 0.2}
    expected = 0.5 * 0.5 + 0.5 * 0.3 + (2 / 3) * 0.2
    assert metrics["overall_score"] == pytest.approx(expected, abs=6e-5)
    expected_ratio = len(output.encode("utf-8")) / len(html.encode("utf-8"))
    assert metrics["compression_ratio"] == pytest.approx(expected_ratio, abs=6e-5)

    no_structure = benchmark.calculate_extraction_metrics(
        html,
        output,
        {
            "must_include": ["Fact loop.run_until_complete()", "missing fact"],
            "noise_terms": ["absent ad"],
        },
    )
    assert no_structure["structure"] is None
    assert "structure" not in no_structure["weights_used"]
    assert no_structure["weights_used"]["recall"] == pytest.approx(2 / 3, abs=6e-5)
    assert no_structure["weights_used"]["cleanliness"] == pytest.approx(1 / 3, abs=6e-5)
    assert no_structure["overall_score"] == pytest.approx(2 / 3, abs=6e-5)

    empty = benchmark.calculate_extraction_metrics(
        html, "", sample, {"recall": 1, "cleanliness": 1, "structure": 1}
    )
    assert empty["recall"] == 0.0
    assert empty["cleanliness"] == 0.0
    assert empty["structure"] == 0.0
    assert empty["overall_score"] == 0.0
    assert empty["compression_ratio"] == 0.0
    assert empty["missing_facts"] == sample["must_include"]
    assert empty["noise_hits"] == []

    repeated = benchmark.calculate_extraction_metrics(
        "<p>ad ad ad Fact</p>",
        "ad ad ad Fact",
        {"must_include": ["Fact"], "noise_terms": ["ad"]},
    )
    assert repeated["noise_hits"] == ["ad"]
    assert repeated["noise_occurrences"] == 3
    assert repeated["cleanliness"] == 0.0
    assert repeated["recall"] == 1.0

    with pytest.raises(ValueError, match="至少需要"):
        benchmark.calculate_extraction_metrics(html, output, {})
    with pytest.raises(ValueError, match="html_source"):
        benchmark.calculate_extraction_metrics("", output, sample)
    with pytest.raises(ValueError, match="weights"):
        benchmark.calculate_extraction_metrics(html, output, sample, {"recall": 1})
    with pytest.raises(ValueError, match="有限正数"):
        benchmark.calculate_extraction_metrics(
            html, output, sample, {"recall": 0, "cleanliness": 1, "structure": 1}
        )


def test_calculate_extraction_metrics_does_not_reward_verbose_output() -> None:
    html = "<p>Fact</p>"
    sample = {"must_include": ["Fact"], "noise_terms": ["ad"], "structure": {"headings": 1}}
    concise = benchmark.calculate_extraction_metrics(html, "## Fact", sample)
    verbose = benchmark.calculate_extraction_metrics(
        html, "## Fact\n\n" + ("harmless filler " * 200), sample
    )
    assert concise["overall_score"] == 1.0
    assert verbose["overall_score"] == concise["overall_score"]
    assert verbose["recall"] == concise["recall"]
    assert verbose["cleanliness"] == concise["cleanliness"]
    assert verbose["structure"] == concise["structure"]
    assert verbose["output_bytes"] > concise["output_bytes"]
    assert verbose["compression_ratio"] > concise["compression_ratio"]
    assert concise["compression_ratio"] < 1.0 < verbose["compression_ratio"]


def test_extraction_dataset_validation_errors(tmp_path: Path) -> None:
    base = copy.deepcopy(benchmark.load_extraction_dataset())
    path = tmp_path / "bad-extraction.json"

    payload = copy.deepcopy(base)
    payload["weights"] = {"recall": 1, "cleanliness": 1}
    _write_json(path, payload)
    with pytest.raises(ValueError, match="weights"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"][0]["structure"] = {"code_fences": 0}
    _write_json(path, payload)
    with pytest.raises(ValueError, match="正整数"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"][0]["structure"] = {"bogus": 1}
    _write_json(path, payload)
    with pytest.raises(ValueError, match="不支持的键"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    first = payload["samples"][0]["must_include"][0]
    payload["samples"][0]["must_include"].append(first)
    _write_json(path, payload)
    with pytest.raises(ValueError, match="重复"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"].append(copy.deepcopy(payload["samples"][0]))
    _write_json(path, payload)
    with pytest.raises(ValueError, match="重复"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"] = []
    _write_json(path, payload)
    with pytest.raises(ValueError, match="samples"):
        benchmark.load_extraction_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"][0]["must_include"] = []
    payload["samples"][0]["noise_terms"] = []
    payload["samples"][0]["structure"] = {}
    _write_json(path, payload)
    with pytest.raises(ValueError, match="至少需要"):
        benchmark.load_extraction_dataset(path)


def test_shipped_extraction_fixture_uses_real_compressor(full_report: dict) -> None:
    report = full_report["extraction"]
    assert report["dataset"] == "offline-extraction-fidelity"
    assert report["weights"] == {"recall": 0.5, "cleanliness": 0.25, "structure": 0.25}
    baseline = report["baseline"]
    optimized = report["optimized"]
    assert baseline["overall"]["samples"] == 3
    assert optimized["overall"]["samples"] == 3
    assert [row["id"] for row in baseline["samples"]] == [
        "asyncio-zh-guide",
        "tokio-en-guide",
        "mcp-http-zh-note",
    ]
    assert [row["id"] for row in optimized["samples"]] == [
        "asyncio-zh-guide",
        "tokio-en-guide",
        "mcp-http-zh-note",
    ]
    # 朴素去标签保留了全部事实但携带全部噪声，且没有 Markdown 结构。
    assert baseline["overall"]["recall"] == 1.0
    assert baseline["overall"]["cleanliness"] == 0.0
    assert baseline["overall"]["structure"] < 0.2
    # 真实 compress_html 去噪、保事实并保留代码围栏/表格/链接/标题。
    assert optimized["overall"]["recall"] == 1.0
    assert optimized["overall"]["cleanliness"] == 1.0
    assert optimized["overall"]["structure"] == 1.0
    assert optimized["overall"]["overall_score"] > baseline["overall"]["overall_score"] + 0.4
    assert baseline["overall"]["overall_score"] < 0.6
    assert optimized["overall"]["overall_score"] >= 0.99
    for row in optimized["samples"]:
        assert row["missing_facts"] == []
        assert row["noise_hits"] == []
        assert row["noise_occurrences"] == 0
        assert row["recall"] == 1.0
        assert row["cleanliness"] == 1.0
        assert row["structure"] == 1.0
        assert row["overall_score"] == 1.0
    for row in baseline["samples"]:
        assert row["missing_facts"] == []
        assert len(row["noise_hits"]) == row["noise_terms_total"] == len(row["noise_hits"])
        assert row["cleanliness"] == 0.0
        assert row["structure_actual"]["headings"] == 0
        assert row["structure_actual"]["links"] == 0
    by_id = {row["id"]: row for row in optimized["samples"]}
    assert by_id["asyncio-zh-guide"]["structure_actual"] == {
        "code_fences": 1,
        "table_rows": 4,
        "links": 2,
        "headings": 5,
    }
    assert by_id["tokio-en-guide"]["structure_actual"] == {
        "code_fences": 1,
        "table_rows": 3,
        "links": 2,
        "headings": 4,
    }
    for overall in (baseline["overall"], optimized["overall"]):
        assert overall["input_bytes"] > overall["output_bytes"] > 0
        assert 0.0 < overall["compression_ratio"] < 1.0
    assert baseline["overall"]["input_bytes"] == optimized["overall"]["input_bytes"]
    # 不对输出字节大小做跨后端相对断言：Rust 与纯 Python 回退的排版字节不同，
    # 压缩比仅作描述而不计分；保留结构/事实与质量分由上面的断言约束。


# ---------------------------------------------------------------------------
# JS 页面与质量门控：真实 smart3w_page_quality.assess_page_quality
# ---------------------------------------------------------------------------


def test_naive_page_gate_is_case_insensitive_script_heuristic() -> None:
    assert benchmark.naive_page_gate(
        "<div id='root'></div><SCRIPT src='app.js'></SCRIPT>"
    ) == {"suspect": True, "verdict": "suspect", "reasons": ["script_tag_present"]}
    assert benchmark.naive_page_gate("plain text", "text/plain") == {
        "suspect": False,
        "verdict": "ok",
        "reasons": [],
    }
    assert benchmark.naive_page_gate("plain <script> quote", "text/plain")["suspect"] is True


def test_assess_page_quality_wrapper_uses_real_gate() -> None:
    shell = benchmark.assess_page_quality(
        "<!doctype html><html><body><div id='root'></div>"
        "<script src='/bundle.js'></script></body></html>",
        "text/html",
    )
    assert shell["suspect"] is True
    assert shell["verdict"] == "suspect"
    assert shell["content_kind"] == "html"
    assert shell["visible_chars"] == 0
    assert "empty_or_loading_app_shell" in shell["reasons"]

    article = benchmark.assess_page_quality(
        "<html><body><main><h1>Guide</h1><p>"
        + ("Useful documentation sentence with real content. " * 20)
        + "</p></main><script>console.log('metrics')</script></body></html>",
        "text/html",
    )
    assert article["suspect"] is False
    assert article["verdict"] == "ok"
    assert article["content_kind"] == "html"
    assert article["visible_chars"] > 80
    assert article["reasons"] == []

    challenge = benchmark.assess_page_quality(
        "<html><body><h1>请稍候</h1><p>正在进行安全验证，请完成滑块验证后继续访问。</p></body></html>",
        "text/html",
    )
    assert challenge["suspect"] is True
    assert challenge["verdict"] == "suspect"
    assert any(reason.startswith("challenge_text:") for reason in challenge["reasons"])

    text_payload = benchmark.assess_page_quality(
        "Just a moment... <script>alert(1)</script>", "text/plain"
    )
    assert text_payload["suspect"] is False
    assert text_payload["content_kind"] == "non_html"
    assert text_payload["visible_chars"] == 0
    assert text_payload["reasons"] == ["non_html_content"]


def test_summarize_page_predictions_zero_denominators_and_categories() -> None:
    empty = benchmark.summarize_page_predictions([])
    assert empty["samples"] == 0
    assert empty["tp"] == empty["fp"] == empty["tn"] == empty["fn"] == 0
    assert empty["detection_rate"] is None
    assert empty["false_positive_rate"] is None
    assert empty["precision"] is None
    assert empty["accuracy"] is None
    assert empty["by_category"] == {}

    missed = benchmark.summarize_page_predictions(
        [{"category": "c", "expected": "suspect", "predicted_suspect": False}]
    )
    assert missed["fn"] == 1
    assert missed["detection_rate"] == 0.0
    assert missed["false_positive_rate"] is None
    assert missed["precision"] is None
    assert missed["accuracy"] == 0.0
    assert missed["by_category"]["c"]["detection_rate"] == 0.0

    false_positive = benchmark.summarize_page_predictions(
        [{"category": "c", "expected": "ok", "predicted_suspect": True}]
    )
    assert false_positive["fp"] == 1
    assert false_positive["detection_rate"] is None
    assert false_positive["false_positive_rate"] == 1.0
    assert false_positive["precision"] == 0.0
    assert false_positive["accuracy"] == 0.0

    mixed = benchmark.summarize_page_predictions(
        [
            {"category": "x", "expected": "suspect", "predicted_suspect": True},
            {"category": "y", "expected": "ok", "predicted_suspect": False},
            {"category": "y", "expected": "ok", "predicted_suspect": True},
        ]
    )
    assert (mixed["tp"], mixed["fp"], mixed["tn"], mixed["fn"]) == (1, 1, 1, 0)
    assert mixed["positives"] == 1 and mixed["negatives"] == 2
    assert mixed["detection_rate"] == 1.0
    assert mixed["false_positive_rate"] == pytest.approx(0.5)
    assert mixed["precision"] == pytest.approx(0.5)
    assert mixed["accuracy"] == pytest.approx(2 / 3, abs=6e-5)
    assert set(mixed["by_category"]) == {"x", "y"}
    assert mixed["by_category"]["y"]["samples"] == 2
    assert mixed["by_category"]["y"]["false_positive_rate"] == pytest.approx(0.5)


def test_page_dataset_validation_errors(tmp_path: Path) -> None:
    base = copy.deepcopy(benchmark.load_page_dataset())
    path = tmp_path / "bad-pages.json"

    payload = copy.deepcopy(base)
    payload["samples"][0]["expected"] = "maybe"
    _write_json(path, payload)
    with pytest.raises(ValueError, match="expected"):
        benchmark.load_page_dataset(path)

    payload = copy.deepcopy(base)
    del payload["samples"][0]["content"]
    _write_json(path, payload)
    with pytest.raises(ValueError, match="content"):
        benchmark.load_page_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"].append(copy.deepcopy(payload["samples"][0]))
    _write_json(path, payload)
    with pytest.raises(ValueError, match="重复"):
        benchmark.load_page_dataset(path)

    payload = copy.deepcopy(base)
    payload["samples"] = []
    _write_json(path, payload)
    with pytest.raises(ValueError, match="samples"):
        benchmark.load_page_dataset(path)


def test_shipped_page_fixture_confusion_metrics_and_decisions(full_report: dict) -> None:
    report = full_report["pages"]
    assert report["dataset"] == "offline-page-quality-gate"
    baseline_rows = {row["id"]: row for row in report["baseline"]["samples"]}
    optimized_rows = {row["id"]: row for row in report["optimized"]["samples"]}
    assert len(baseline_rows) == len(optimized_rows) == 8
    assert set(baseline_rows) == set(optimized_rows)

    base = report["baseline"]["metrics"]
    assert (base["samples"], base["positives"], base["negatives"]) == (8, 3, 5)
    assert (base["tp"], base["fp"], base["tn"], base["fn"]) == (2, 4, 1, 1)
    assert base["detection_rate"] == pytest.approx(2 / 3, abs=6e-5)
    assert base["false_positive_rate"] == pytest.approx(4 / 5, abs=6e-5)
    assert base["precision"] == pytest.approx(1 / 3, abs=6e-5)
    assert base["accuracy"] == pytest.approx(3 / 8, abs=6e-5)
    assert base["by_category"]["spa_shell"]["detection_rate"] == 1.0
    assert base["by_category"]["challenge_page"]["detection_rate"] == 0.0
    assert base["by_category"]["normal_article"]["false_positive_rate"] == 1.0
    assert base["by_category"]["non_html_markdown"]["false_positive_rate"] == 1.0

    opt = report["optimized"]["metrics"]
    assert (opt["samples"], opt["positives"], opt["negatives"]) == (8, 3, 5)
    assert (opt["tp"], opt["fp"], opt["tn"], opt["fn"]) == (3, 0, 5, 0)
    assert opt["detection_rate"] == 1.0
    assert opt["false_positive_rate"] == 0.0
    assert opt["precision"] == 1.0
    assert opt["accuracy"] == 1.0
    assert opt["by_category"]["non_html_markdown"]["detection_rate"] is None
    assert opt["by_category"]["non_html_markdown"]["false_positive_rate"] == 0.0
    assert opt["by_category"]["non_html_markdown"]["precision"] is None

    # 朴素 script 启发式：漏掉无 script 的中文挑战页，并误报含脚本的正常长文/非 HTML 内容。
    assert baseline_rows["challenge-cn-no-script"]["predicted_suspect"] is False
    assert baseline_rows["challenge-cn-no-script"]["correct"] is False
    assert baseline_rows["docs-article-with-cf-script"]["predicted_suspect"] is True
    assert baseline_rows["docs-article-with-cf-script"]["correct"] is False
    for sample_id in ("markdown-script-example", "json-api-payload", "plain-text-challenge-quote"):
        assert baseline_rows[sample_id]["predicted_suspect"] is True
        assert baseline_rows[sample_id]["correct"] is False
    assert baseline_rows["react-mount-shell"]["correct"] is True
    assert baseline_rows["noscript-app-shell"]["correct"] is True
    assert baseline_rows["static-hello-page"]["correct"] is True

    challenge = optimized_rows["challenge-cn-no-script"]
    assert challenge["predicted_suspect"] is True
    assert challenge["verdict"] == "suspect"
    assert challenge["correct"] is True
    assert challenge["content_kind"] == "html"
    assert challenge["visible_chars"] > 0
    assert any(reason.startswith("challenge_text:") for reason in challenge["reasons"])
    for sample_id in ("react-mount-shell", "noscript-app-shell"):
        row = optimized_rows[sample_id]
        assert row["predicted_suspect"] is True
        assert row["correct"] is True
        assert row["content_kind"] == "html"
        assert row["visible_chars"] == 0
        assert "spa_mount_without_visible_content" in row["reasons"]
    article = optimized_rows["docs-article-with-cf-script"]
    assert article["predicted_suspect"] is False
    assert article["correct"] is True
    assert article["content_kind"] == "html"
    assert article["visible_chars"] > 80
    assert article["reasons"] == []
    for sample_id in (
        "markdown-script-example",
        "json-api-payload",
        "plain-text-challenge-quote",
    ):
        row = optimized_rows[sample_id]
        assert row["predicted_suspect"] is False
        assert row["correct"] is True
        assert row["content_kind"] == "non_html"
        assert row["reasons"] == ["non_html_content"]
    for row in optimized_rows.values():
        assert row["correct"] is True
    assert optimized_rows["static-hello-page"]["predicted_suspect"] is False
    assert optimized_rows["static-hello-page"]["content_kind"] == "html"


# ---------------------------------------------------------------------------
# 报告、套件选择、CLI 文件输出与错误路径
# ---------------------------------------------------------------------------


def test_full_report_metadata_and_markdown_summary(full_report: dict) -> None:
    assert full_report["benchmark"] == "smart3w-offline-quality-benchmark"
    assert full_report["schema_version"] == 1
    assert full_report["offline"] is True
    assert full_report["network_used"] is False
    assert full_report["suites_run"] == ["search", "extraction", "pages"]
    assert full_report["smart3w_version"]
    assert "不代表实时公网检索" in full_report["disclaimer"]
    assert set(full_report) >= {"search", "extraction", "pages"}

    markdown = benchmark.render_markdown(full_report)
    assert isinstance(markdown, str)
    assert len(markdown) > 800
    for heading in (
        "# Smart3W 离线质量基准报告",
        "## 搜索排序（离线夹具）",
        "## 抓取正文抽取保真（离线夹具）",
        "## JS 页面与质量门控（离线夹具）",
        "### 总体对比",
        "### 逐来源/provider 对比",
        "### 逐样本对比",
        "### 逐样本判定",
    ):
        assert heading in markdown
    for token in (
        "baseline",
        "optimized",
        "fusion",
        "deepseek",
        "tavily",
        "searxng",
        "nDCG@5",
        "MRR@5",
        "Hit@5",
        "Recall",
        "清洁度",
        "结构保持",
        "压缩比",
        "检出率",
        "误报率",
        "精确率",
        "准确率",
    ):
        assert token in markdown
    assert "network_used=False" in markdown
    assert "不代表实时公网检索" in markdown
    assert "仅描述" in markdown and "不参与综合分" in markdown
    for name in ("baseline", "optimized", "fusion"):
        value = full_report["search"]["runs"][name]["overall"]["ndcg_at_k"]
        assert f"{value:.4f}" in markdown
    for label in ("baseline", "optimized"):
        value = full_report["pages"][label]["metrics"]["accuracy"]
        assert f"{value:.4f}" in markdown
    # 整数计数不再渲染成 5.0000
    assert "5.0000" not in markdown
    with pytest.raises(ValueError, match="report"):
        benchmark.render_markdown([])  # type: ignore[arg-type]


def test_run_benchmark_suite_selection_and_argument_validation(tmp_path: Path) -> None:
    pages_only = benchmark.run_benchmark("pages")
    assert pages_only["suites_run"] == ["pages"]
    assert set(pages_only) >= {"pages", "offline", "network_used", "disclaimer"}
    assert "search" not in pages_only and "extraction" not in pages_only
    assert pages_only["offline"] is True and pages_only["network_used"] is False
    assert benchmark.run_benchmark("pages") == pages_only

    with pytest.raises(ValueError, match="未知套件"):
        benchmark.run_benchmark("bogus")
    with pytest.raises(ValueError, match="k"):
        benchmark.run_benchmark("search", k=0)
    with pytest.raises(ValueError, match="仅适用"):
        benchmark.run_benchmark("extraction", extra_runs=[tmp_path / "unused.json"])


def test_cli_default_all_prints_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    assert benchmark.main([]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("# Smart3W 离线质量基准报告")
    for token in (
        "## 搜索排序",
        "## 抓取正文抽取保真",
        "## JS 页面与质量门控",
        "nDCG@5",
        "baseline",
        "optimized",
        "fusion",
        "network_used=False",
        "不代表实时公网检索",
    ):
        assert token in captured.out


def test_cli_json_markdown_stdout_and_file_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert benchmark.main(["--suite", "search", "--k", "2", "--json", "-"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["offline"] is True and payload["network_used"] is False
    assert payload["suites_run"] == ["search"]
    assert payload["search"]["k"] == 2
    assert set(payload["search"]["runs"]) == {"baseline", "optimized", "fusion"}
    assert "extraction" not in payload and "pages" not in payload

    assert benchmark.main(["--suite", "search", "--markdown", "-"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("# Smart3W 离线质量基准报告")
    assert "nDCG@5" in captured.out
    assert "## 抓取正文抽取保真" not in captured.out

    json_path = tmp_path / "report.json"
    md_path = tmp_path / "report.md"
    assert (
        benchmark.main(
            ["--suite", "search", "--json", str(json_path), "--markdown", str(md_path)]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    file_payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert file_payload["search"]["k"] == 5
    assert set(file_payload["search"]["runs"]) == {"baseline", "optimized", "fusion"}
    file_markdown = md_path.read_text(encoding="utf-8")
    assert "# Smart3W 离线质量基准报告" in file_markdown
    assert "nDCG@5" in file_markdown
    assert "## 抓取正文抽取保真" not in file_markdown
    assert "不代表实时公网检索" in file_markdown


def test_cli_accepts_multiple_run_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = _write_json(
        tmp_path / "first.json",
        {"name": "manual-a", "results": {"asyncio-eventloop": []}},
    )
    second = _write_json(
        tmp_path / "second.json",
        {"runs": {"manual-b": {"asyncio-eventloop": [{"url": "https://docs.python.org/3/library/asyncio-eventloop.html"}]}}},
    )
    rc = benchmark.main(
        ["--suite", "search", "--runs", str(first), "--runs", str(second), "--json", "-"]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    runs = payload["search"]["runs"]
    assert {"baseline", "optimized", "fusion", "manual-a", "manual-b"} <= set(runs)
    assert runs["manual-a"]["overall"]["mrr"] == 0.0
    # 显式空结果与缺失查询都计入空结果；missing_queries 单独给出缺失数。
    assert runs["manual-a"]["overall"]["empty_result_queries"] == 5
    assert runs["manual-a"]["overall"]["missing_queries"] == 4
    assert runs["manual-b"]["overall"]["mrr"] == pytest.approx(0.2)
    assert runs["manual-b"]["overall"]["missing_queries"] == 4


def test_cli_errors_return_code_two_and_write_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        (["--suite", "pages", "--json", "-", "--markdown", "-"], "不能同时"),
        (["--suite", "pages", "--pages-data", str(tmp_path / "missing.json")], "无法读取"),
        (["--suite", "pages", "--runs", str(tmp_path / "unused.json")], "仅适用"),
        (["--suite", "search", "--k", "0"], "k 必须是"),
    ]
    for argv, expected in cases:
        rc = benchmark.main(argv)
        captured = capsys.readouterr()
        assert rc == 2
        assert captured.out == ""
        assert captured.err.startswith("错误: ")
        assert expected in captured.err

    rc = benchmark.main(
        ["--suite", "pages", "--json", str(tmp_path / "missing-dir" / "out.json")]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert captured.err.startswith("错误: ")


def test_cli_help_lists_suites_and_paths(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        benchmark.main(["--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    for token in (
        "--suite",
        "--k",
        "--search-data",
        "--extraction-data",
        "--pages-data",
        "--runs",
        "--json",
        "--markdown",
    ):
        assert token in captured.out
    assert not hasattr(benchmark, "run_live_benchmark")

