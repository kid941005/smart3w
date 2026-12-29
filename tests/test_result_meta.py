"""统一结果元数据纯函数模块测试（离线，无网络副作用）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_result_meta as meta  # noqa: E402


def test_single_source_success_meta():
    result = {
        "success": True,
        "provider": "tavily",
        "engine": "tavily",
        "results": [{"title": "a", "url": "https://a.example"}, {"title": "b", "url": "https://b.example"}],
        "result_count": 2,
        "search_quality": {"low_quality": False, "low_confidence": False, "average_score": 0.9},
        "low_confidence": False,
        "fallback_used": False,
    }
    snapshot = dict(result)
    out = meta.build_result_meta(result, latency_ms=123.6, engine_used="tavily")
    assert set(out) == {
        "engineUsed",
        "latencyMs",
        "degraded",
        "fallbackChain",
        "failureReason",
        "resultCount",
        "quality",
        "uncertainty",
    }
    assert out["engineUsed"] == "tavily"
    assert out["latencyMs"] == 124
    assert out["degraded"] is False
    assert out["fallbackChain"] == []
    assert out["failureReason"] is None
    assert out["resultCount"] == 2
    assert out["quality"] == {"level": "high", "reasons": ["quality_ok"]}
    assert out["uncertainty"] == {"level": "low", "reasons": ["confidence_ok"]}
    # 不修改/删除现有字段
    assert result == snapshot


def test_no_results_is_low_quality_high_uncertainty():
    result = {
        "success": True,
        "provider": "searxng",
        "engine": "searxng",
        "results": [],
        "result_count": 0,
        "search_quality": {"low_quality": True, "low_confidence": True},
        "low_confidence": True,
        "fallback_used": False,
    }
    out = meta.build_result_meta(result)
    assert out["engineUsed"] == "searxng"
    assert out["resultCount"] == 0
    assert out["degraded"] is True
    assert out["failureReason"] is None
    assert out["quality"]["level"] == "low"
    assert out["uncertainty"]["level"] == "high"
    for code in ("no_results", "search_quality_low_quality", "search_quality_low_confidence", "low_confidence"):
        assert code in out["quality"]["reasons"]
        assert code in out["uncertainty"]["reasons"]


def test_failure_meta_uses_error_and_explicit_failure_reason():
    result = {
        "success": False,
        "error": "deepseek: HTTP_429",
        "results": [],
        "result_count": 0,
        "provider_failures": [{"provider": "deepseek", "error": "HTTP_429"}],
        "fallback_used": False,
    }
    out = meta.build_result_meta(result)
    assert out["degraded"] is True
    assert out["failureReason"] == "deepseek: HTTP_429"
    assert out["resultCount"] == 0
    assert out["quality"]["level"] == "low"
    assert out["uncertainty"]["level"] == "high"
    for code in ("search_failed", "no_results", "provider_failures"):
        assert code in out["uncertainty"]["reasons"]
    assert "failure_reason_arg" not in out["quality"]["reasons"]

    override = meta.build_result_meta(result, failure_reason="all providers failed")
    assert override["failureReason"] == "all providers failed"

    structured = meta.build_result_meta({"success": False, "failure": {"category": "rate_limit"}})
    assert structured["failureReason"] == "rate_limit"

    unknown = meta.build_result_meta({"success": False})
    assert unknown["failureReason"] == "unknown_failure"
    assert unknown["degraded"] is True


def test_fallback_chain_and_low_quality_final():
    result = {
        "success": True,
        "provider": "brave",
        "engine": "brave",
        "results": [{"title": "only one"}],
        "result_count": 1,
        "providers_tried": ["tavily", "brave"],
        "fallback_used": True,
        "search_quality": {"low_quality": True, "low_confidence": True, "average_score": 0.1},
        "low_confidence": True,
        "low_quality_final": True,
    }
    out = meta.build_result_meta(result)
    assert out["engineUsed"] == "brave"
    assert out["fallbackChain"] == ["tavily", "brave"]
    assert out["degraded"] is True
    assert out["resultCount"] == 1
    assert out["quality"]["level"] == "low"
    assert out["uncertainty"]["level"] == "high"
    for code in (
        "fallback_used",
        "search_quality_low_quality",
        "search_quality_low_confidence",
        "low_confidence",
        "low_quality_final",
    ):
        assert code in out["quality"]["reasons"]

    # 显式参数覆盖：engine_used / fallback_chain
    explicit = meta.build_result_meta(result, engine_used="custom", fallback_chain=["a", "b", "c"])
    assert explicit["engineUsed"] == "custom"
    assert explicit["fallbackChain"] == ["a", "b", "c"]


def test_fusion_low_confidence_and_top_up_reasons():
    result = {
        "success": True,
        "provider": "fusion",
        "engine": "fusion",
        "results": [{"title": "x"}, {"title": "y"}],
        "result_count": 2,
        "providers_tried": ["tavily", "brave", "exa"],
        "providers_succeeded": ["tavily"],
        "provider_failures": [{"provider": "exa", "error": "HTTP_429"}],
        "fusion": {
            "mode": "multi",
            "low_confidence": True,
            "succeeded": ["tavily"],
            "failed": ["exa"],
            "timed_out": False,
            "cooling_skipped": ["brave"],
            "top_up": {
                "attempted": ["brave"],
                "skipped_cooling": ["brave"],
                "stop_reason": "backups_exhausted",
            },
        },
    }
    out = meta.build_result_meta(result)
    assert out["engineUsed"] == "fusion"
    assert out["degraded"] is True
    assert out["fallbackChain"] == ["tavily", "brave", "exa"]
    assert out["failureReason"] == "exa: HTTP_429"
    assert out["quality"]["level"] == "low"
    assert out["uncertainty"]["level"] == "high"
    reasons = out["uncertainty"]["reasons"]
    for code in (
        "fusion_low_confidence",
        "fusion_top_up_attempted",
        "fusion_top_up_skipped_cooling",
        "fusion_top_up_backups_exhausted",
        "fusion_cooling_skipped",
        "provider_failures",
    ):
        assert code in reasons

    healthy = {
        "success": True,
        "provider": "fusion",
        "engine": "fusion",
        "results": [{"title": "x"}, {"title": "y"}],
        "result_count": 2,
        "providers_tried": ["tavily", "brave"],
        "providers_succeeded": ["tavily", "brave"],
        "fusion": {
            "mode": "multi",
            "low_confidence": False,
            "succeeded": ["tavily", "brave"],
            "failed": [],
            "timed_out": False,
            "cooling_skipped": [],
            "top_up": {"attempted": [], "skipped_cooling": [], "stop_reason": "not_needed"},
        },
    }
    ok = meta.build_result_meta(healthy)
    assert ok["degraded"] is False
    assert ok["quality"]["level"] == "high"
    assert ok["uncertainty"]["level"] == "low"
    assert not any(code.startswith("fusion_top_up_") for code in ok["quality"]["reasons"])
    assert "fusion_low_confidence" not in ok["quality"]["reasons"]

    # fusion.low_confidence 缺失时按 succeeded 数量保守派生（<2 视为低置信）
    derived = {
        "success": True,
        "provider": "fusion",
        "engine": "fusion",
        "results": [{"title": "x"}],
        "result_count": 1,
        "fusion": {"succeeded": ["tavily"], "failed": [], "timed_out": False, "top_up": {}},
    }
    derived_out = meta.build_result_meta(derived)
    assert "fusion_low_confidence" in derived_out["uncertainty"]["reasons"]
    assert derived_out["quality"]["level"] == "low"

    # fusion.low_confidence 缺失且 succeeded 不可用：保守标 unknown 降级
    unknown = meta.build_result_meta({"success": True, "results": [{"title": "x"}], "fusion": {"mode": "multi"}})
    assert unknown["degraded"] is True
    assert "fusion_confidence_unknown" in unknown["quality"]["reasons"]
    assert unknown["quality"]["level"] == "medium"
    assert unknown["uncertainty"]["level"] == "medium"


@pytest.mark.parametrize(
    ("time_filter", "expected_code", "expected_uncertainty"),
    [
        ({"mode": "exact", "degraded": False}, None, "low"),
        ({"mode": "exact", "degraded": True}, "time_filter_degraded", "medium"),
        ({"mode": "approximate", "degraded": False}, "time_filter_approximate", "medium"),
        ({"mode": "unsupported", "degraded": True}, "time_filter_unsupported", "high"),
        ({"mode": "weird"}, "time_filter_unknown", "medium"),
        ({}, "time_filter_unknown", "medium"),
    ],
)
def test_time_filter_degraded_reasons(time_filter, expected_code, expected_uncertainty):
    result = {
        "success": True,
        "provider": "searxng",
        "engine": "searxng",
        "results": [{"title": "x"}],
        "result_count": 1,
        "search_quality": {"low_quality": False, "low_confidence": False},
        "time_filter": time_filter,
    }
    out = meta.build_result_meta(result)
    if expected_code is None:
        assert out["degraded"] is False
        assert out["quality"]["level"] == "high"
        assert out["uncertainty"]["level"] == "low"
        assert not any(code.startswith("time_filter") for code in out["quality"]["reasons"])
    else:
        assert out["degraded"] is True
        assert expected_code in out["quality"]["reasons"]
        assert expected_code in out["uncertainty"]["reasons"]
        assert out["uncertainty"]["level"] == expected_uncertainty
        assert out["quality"]["level"] == "medium"

    # time_filter 缺失/None 时不产生时间过滤原因
    for missing in ({}, {"time_filter": None}):
        plain = dict(result)
        plain.pop("time_filter", None)
        plain.update(missing)
        plain_out = meta.build_result_meta(plain)
        assert not any(code.startswith("time_filter") for code in plain_out["quality"]["reasons"])


def test_missing_fields_and_idempotence():
    empty = meta.build_result_meta({})
    assert empty == meta.build_result_meta({})
    assert empty == meta.build_result_meta(None)
    assert empty["engineUsed"] == ""
    assert empty["latencyMs"] is None
    assert empty["degraded"] is True
    assert empty["fallbackChain"] == []
    assert empty["failureReason"] is None
    assert empty["resultCount"] == 0
    assert empty["quality"]["level"] == "low"
    assert empty["uncertainty"]["level"] == "high"
    assert "no_results" in empty["quality"]["reasons"]
    assert "success_missing" in empty["quality"]["reasons"]
    assert "quality_metadata_missing" in empty["quality"]["reasons"]

    # 有结果但完全缺少质量元数据：保守为 medium / medium
    bare = {"success": True, "provider": "brave", "results": [{"title": "a"}, {"title": "b"}]}
    bare_out = meta.build_result_meta(bare)
    assert bare_out["resultCount"] == 2
    assert bare_out["engineUsed"] == "brave"
    assert bare_out["degraded"] is False
    assert bare_out["quality"] == {"level": "medium", "reasons": ["quality_metadata_missing"]}
    assert bare_out["uncertainty"] == {"level": "medium", "reasons": ["quality_metadata_missing"]}
    assert bare_out == meta.build_result_meta(bare)

    # resultCount 以 results 实际条数为准；results 缺失时退回 result_count
    mismatched = meta.build_result_meta({"success": True, "results": [], "result_count": 5})
    assert mismatched["resultCount"] == 0
    fallback_count = meta.build_result_meta({"success": True, "result_count": 3})
    assert fallback_count["resultCount"] == 3

    # 缺失 quality 元数据但有结果：不误判为 low
    assert meta.build_result_meta({"results": [{"title": "a"}], "success": True})["quality"]["level"] == "medium"


@pytest.mark.parametrize("bad_latency", [-1, -0.1, float("nan"), float("inf"), True, "12", object()])
def test_invalid_latency_is_none(bad_latency):
    out = meta.build_result_meta({"success": True, "results": [{"title": "a"}]}, latency_ms=bad_latency)
    assert out["latencyMs"] is None


def test_latency_zero_and_int_accepted():
    assert meta.build_result_meta({}, latency_ms=0)["latencyMs"] == 0
    assert meta.build_result_meta({}, latency_ms=12)["latencyMs"] == 12
    assert meta.build_result_meta({}, latency_ms=12.4)["latencyMs"] == 12


def test_attach_result_meta_does_not_mutate_input():
    result = {"success": True, "provider": "tavily", "results": [{"title": "a"}], "result_count": 1}
    before = dict(result)
    attached = meta.attach_result_meta(result, latency_ms=5)
    assert result == before
    assert meta.RESULT_META_KEY not in result
    assert attached[meta.RESULT_META_KEY]["latencyMs"] == 5
    assert attached["results"] == result["results"]
    # 显式 meta 原样写入
    custom = meta.attach_result_meta(result, {"engineUsed": "x"})
    assert custom[meta.RESULT_META_KEY] == {"engineUsed": "x"}
    # 幂等：同一输入重复生成结果一致
    assert meta.build_result_meta(result) == meta.build_result_meta(result)


def test_engine_and_chain_fallbacks():
    # engine 缺失时退回 provider；fallback_chain 缺失时依次尝试 fallback_chain / tried 字段
    out = meta.build_result_meta(
        {
            "success": True,
            "provider": "exa",
            "results": [{"title": "a"}],
            "fallback_chain": ["tavily", "exa"],
            "search_quality": {"low_quality": False, "low_confidence": False},
        }
    )
    assert out["engineUsed"] == "exa"
    assert out["fallbackChain"] == ["tavily", "exa"]
    assert "fallback_used" in out["quality"]["reasons"]

    tried = meta.build_result_meta(
        {"success": True, "provider": "brave", "results": [{"title": "a"}], "tried": ["a", "b"]}
    )
    assert tried["fallbackChain"] == ["a", "b"]

    # 非字符串/空项被过滤
    cleaned = meta.build_result_meta({}, fallback_chain=["", "tavily", 3, "tavily"])  # type: ignore[list-item]
    assert cleaned["fallbackChain"] == ["tavily"]
    assert meta.build_result_meta({}, fallback_chain="not-a-list")["fallbackChain"] == []
