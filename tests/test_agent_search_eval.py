"""Agent fixed search-case evaluator: compact budget, event folding and provider coverage."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_eval import (  # noqa: E402
    evaluate_agent_outputs,
    evaluate_compact_output,
    evaluate_multi_gain,
    evaluate_provider_coverage,
    load_agent_cases,
)


def _case() -> dict:
    return load_agent_cases()[0]


def _rows(multi: bool = False) -> list[dict]:
    titles = [
        "瑞声科技2026-05-29发布一季度业绩",
        "锐盟半导体完成数千万元A轮融资_新浪财经",
        "xMEMS推出固态散热芯片",
        "压电风扇结构设计与参数影响研究",
        "压电散热国产化观察",
        "微型压电风扇散热模组",
        "消费电子主动散热趋势",
        "压电陶瓷材料进展",
        "电子设备散热方案盘点",
        "新型风扇专利解读",
    ]
    if multi:
        titles[8] = "汉得利压电风扇量产进展"
    rows = []
    for index, title in enumerate(titles):
        rows.append({
            "title": title, "url": f"https://example{index}.cn/article/{index}", "site_name": "行业媒体",
            "published_at": "2026-05-29" if index == 0 else "", "provider": "deepseek" if not multi else ("deepseek" if index < 3 else "yuanbao"),
            "snippet": "压电风扇散热与国内厂商进展", "rerank_score": round(3.0 - index / 10, 2), "trust": "untrusted",
        })
    rows[1]["duplicates"] = 2
    return rows


def _outputs() -> dict[str, dict]:
    single = {"success": True, "provider": "deepseek", "provider_requested": "deepseek", "providers_succeeded": ["deepseek"], "results": _rows(False), "result_count": 10}
    multi = {"success": True, "provider": "fusion", "provider_requested": "multi", "providers_succeeded": ["deepseek", "yuanbao"], "results": _rows(True), "result_count": 10}
    return {
        "deepseek_compact": copy.deepcopy(single), "deepseek_full": copy.deepcopy(single),
        "default_compact": copy.deepcopy(multi), "default_full": copy.deepcopy(multi),
    }


def test_fixed_dataset_uses_the_verified_baseline_query_and_threshold():
    case = _case()
    assert case["id"] == "piezo-fan-agent-search" and case["query"] == "压电风扇"
    assert case["compact_max_chars"] == 12000 and case["min_results"] == 10
    assert case["single_provider_expect"]["title_any"] == [["瑞声"], ["锐盟"], ["xMEMS", "XMEMs"]]
    assert case["multi_min_extra_domestic"] >= 1 and len(case["multi_extra_domestic_terms"]) >= 1
    assert case["same_event"]["folded_count"] == 2
    # 固定数据集自身仍满足旧评估集 schema 的 30–50 条限制；agent 用例独立存放。
    assert len(json.loads((Path(__file__).resolve().parents[1] / "eval" / "search_queries.json").read_text(encoding="utf-8"))["queries"]) == 40


def test_agent_acceptance_passes_complete_fixture():
    report = evaluate_agent_outputs(_outputs(), [_case()])
    assert report["passed"] is True
    row = report["cases"][0]
    assert all(row["checks"].values()), row["checks"]
    assert row["deepseek_coverage"]["company_groups_found"] == 3
    assert row["multi_extra_domestic"]["extras"] == ["汉得利"]
    assert row["deepseek_event_folding"]["folded"] == 2


def test_compact_budget_and_projection_mismatch_fail():
    outputs = _outputs()
    case = _case()
    assert evaluate_compact_output(outputs["deepseek_compact"], outputs["deepseek_full"], case)["passed"]
    outputs["deepseek_compact"]["results"][0]["snippet"] = "长" * 13000
    over = evaluate_agent_outputs(outputs, [case])
    assert over["passed"] is False
    assert over["cases"][0]["checks"]["compact_deepseek"] is False
    assert over["cases"][0]["compact_deepseek"]["checks"]["compact_within_budget"] is False
    dropped = _outputs()
    dropped["default_compact"]["results"].pop()
    assert evaluate_compact_output(dropped["default_compact"], dropped["default_full"], case)["checks"]["compact_result_count_matches"] is False
    assert evaluate_compact_output(dropped["default_compact"], dropped["default_full"], case)["checks"]["compact_same_urls_in_order"] is False


def test_missing_domestic_company_or_unfolded_event_fails():
    outputs = _outputs()
    case = _case()
    outputs["deepseek_compact"]["results"][2]["title"] = "某消费电子公司推出散热芯片"
    outputs["deepseek_full"]["results"][2]["title"] = outputs["deepseek_compact"]["results"][2]["title"]
    report = evaluate_provider_coverage(outputs["deepseek_compact"], case["single_provider_expect"], provider="deepseek")
    assert report["passed"] is False and report["company_groups_found"] == 2
    assert evaluate_agent_outputs(outputs, [case])["cases"][0]["checks"]["deepseek_coverage"] is False
    unfolded = _outputs()
    unfolded["deepseek_compact"]["results"][1]["duplicates"] = 0
    unfolded["deepseek_full"]["results"][1]["duplicates"] = 0
    assert evaluate_agent_outputs(unfolded, [case])["cases"][0]["checks"]["deepseek_event_folding"] is False
    duplicated = _outputs()
    extra = copy.deepcopy(duplicated["deepseek_compact"]["results"][1])
    extra["url"] = "https://other.example.net/rumeng"
    duplicated["deepseek_compact"]["results"].insert(2, extra)
    duplicated["deepseek_full"] = copy.deepcopy(duplicated["deepseek_compact"])
    assert evaluate_agent_outputs(duplicated, [case])["cases"][0]["checks"]["deepseek_event_folding"] is False


def test_multi_must_really_fuse_and_add_a_domestic_vendor():
    outputs = _outputs()
    case = _case()
    assert evaluate_multi_gain(outputs["default_compact"], outputs["deepseek_compact"], case)["passed"]
    fake = _outputs()
    fake["default_compact"]["provider"] = "deepseek"
    fake["default_compact"]["providers_succeeded"] = ["deepseek"]
    assert evaluate_multi_gain(fake["default_compact"], fake["deepseek_compact"], case)["checks"]["multi_actually_fused"] is False
    same = _outputs()
    same["default_compact"]["results"][8]["title"] = "电子设备散热方案盘点"
    gain = evaluate_multi_gain(same["default_compact"], same["deepseek_compact"], case)
    assert gain["passed"] is False and gain["extras"] == []
    missing_label = _outputs()
    missing_label["default_compact"]["provider_requested"] = "deepseek"
    report = evaluate_agent_outputs(missing_label, [case])
    assert report["cases"][0]["checks"]["default_multi_coverage"] is False
    assert report["passed"] is False


def test_provider_failure_and_missing_outputs_never_pass():
    outputs = _outputs()
    outputs["deepseek_compact"] = {"success": False, "error": "AUTH", "results": []}
    report = evaluate_agent_outputs(outputs, [_case()])
    assert report["passed"] is False
    assert report["cases"][0]["checks"]["deepseek_coverage"] is False
    assert report["cases"][0]["checks"]["multi_extra_domestic"] is False
    assert evaluate_agent_outputs({}, [_case()])["passed"] is False
