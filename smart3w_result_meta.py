"""统一搜索结果附加元数据契约（纯函数，不修改现有结果字段）。

主代理在搜索出口调用 ``build_result_meta`` 派生附加元数据；本模块不读写文件、
不访问网络，输出只取决于入参与 result 中已有字段（failureReason 会经
``smart3w_redact.redact_secrets`` 脱敏，其中环境凭据精确替换会读取当前环境）。

公开 API:
- ``build_result_meta(result, *, latency_ms=None, engine_used="", fallback_chain=None,
  failure_reason=None) -> dict``
- ``attach_result_meta(result, meta=None, **kwargs) -> dict``：返回浅拷贝，并在
  ``RESULT_META_KEY``（默认 ``"resultMeta"``）写入元数据，不修改入参。
- ``RESULT_META_KEY = "resultMeta"``

输出契约（8 个键）:
  engineUsed: str                 实际引擎/来源（入参 > result.engine > result.provider > ""）
  latencyMs: int | None           调用方传入的耗时（毫秒，四舍五入取整）；缺失/非法为 None
  degraded: bool                  是否处于失败、降级、回退、低置信或未知状态
  fallbackChain: list[str]        尝试过的来源链（入参 > providers_tried > fallback_chain > tried）
  failureReason: str | None       失败/错误原因摘要；成功且无失败信号时为 None
  resultCount: int                以 result["results"] 实际条数为准；results 缺失时退回 result_count
  quality: {level, reasons}       结果质量等级 low/medium/high
  uncertainty: {level, reasons}   不确定性等级 low/medium/high

等级定义（保守、可解释、确定性）:
- quality:
  * low: 搜索失败、0 结果，或显式低质/低置信标记（search_quality.low_quality、
    search_quality.low_confidence、顶层 low_confidence、low_quality_final）。
  * high: 非 low、有结果、未降级，且有明确正向质量证据（search_quality.low_quality 为 False
    或 fusion.low_confidence 为 False）。
  * medium: 其余情况（有结果但存在回退/部分失败/补跑/时间过滤降级等降级信号，
    或缺少质量元数据无法确认）。
- uncertainty:
  * high: 失败、0 结果、显式低置信（search_quality.low_confidence / 顶层 low_confidence /
    search_quality.low_quality / low_quality_final / fusion.low_confidence）或时间过滤 unsupported。
  * medium: 非 high 且存在降级信号（degraded=True）或缺少质量/置信元数据。
  * low: 成功、有结果、无降级且存在明确正向置信证据。

reasons 为稳定的 snake_case 代码，去重后按字母序排序；不使用“同 hostname”“仅 2 条结果”
等结果内容启发式，也不使用任何聚合站域名降级黑名单。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from smart3w_redact import redact_secrets

RESULT_META_KEY = "resultMeta"

_MAX_FAILURE_REASON_CHARS = 500

# 显式低质/低置信标记：使 quality=low、uncertainty=high。
_LOW_QUALITY_REASONS = frozenset(
    {
        "search_quality_low_quality",
        "search_quality_low_confidence",
        "low_confidence",
        "low_quality_final",
        "fusion_low_confidence",
    }
)
# 额外使 uncertainty=high 的信号。
_UNCERTAINTY_HIGH_REASONS = _LOW_QUALITY_REASONS | frozenset(
    {
        "fusion_low_confidence",
        "time_filter_unsupported",
    }
)
# 触发 degraded=True 的信号。
_DEGRADED_REASONS = _LOW_QUALITY_REASONS | frozenset(
    {
        "fallback_used",
        "provider_failures",
        "unresponsive_engines",
        "error_present",
        "fusion_low_confidence",
        "fusion_confidence_unknown",
        "fusion_timed_out",
        "fusion_cooling_skipped",
        "time_filter_degraded",
        "provider_config_degraded",
        "time_filter_approximate",
        "time_filter_unsupported",
        "time_filter_unknown",
    }
)


def _as_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_str_list(value: object) -> list[str]:
    """把列表/元组里的非空字符串去重后按原顺序返回。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = _as_str(item)
        if text and text not in out:
            out.append(text)
    return out


def _has_items(value: object) -> bool:
    return isinstance(value, (list, tuple)) and len(value) > 0


def _extract_failure_text(raw: object) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, Mapping):
        for key in ("reason", "message", "error", "category", "error_code", "code"):
            text = _as_str(raw.get(key))
            if text:
                return text
    return ""


def _normalize_latency(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        return None
    return int(round(numeric))


def _derive_failure_reason(
    *,
    arg_reason: str,
    result: Mapping[str, Any],
    error_text: str,
    failed: bool,
    provider_failures: object,
) -> str | None:
    # 所有失败原因片段在拼接/截断前统一脱敏，避免上游异常携带 token、URL userinfo
    # 或 Authorization 头进入 resultMeta.failureReason。
    candidate = (
        (redact_secrets(arg_reason) if arg_reason else "")
        or redact_secrets(_as_str(result.get("failure_reason")))
        or redact_secrets(_extract_failure_text(result.get("failure")))
    )
    if not candidate:
        candidate = redact_secrets(error_text) if error_text else ""
    if not candidate and _has_items(provider_failures):
        parts: list[str] = []
        assert isinstance(provider_failures, (list, tuple))
        for item in provider_failures:
            if isinstance(item, Mapping):
                provider = redact_secrets(_as_str(item.get("provider")) or "unknown")
                detail = redact_secrets(
                    _as_str(item.get("category"))
                    or _as_str(item.get("error_code"))
                    or _as_str(item.get("code"))
                    or _as_str(item.get("error"))
                    or "failed"
                )
                parts.append(f"{provider}: {detail}")
            else:
                text = redact_secrets(_as_str(item))
                if text:
                    parts.append(text)
        candidate = redact_secrets("; ".join(parts)) if parts else ""
    if not candidate and failed:
        candidate = "unknown_failure"
    if not candidate:
        return None
    candidate = redact_secrets(candidate)
    if len(candidate) > _MAX_FAILURE_REASON_CHARS:
        return candidate[: _MAX_FAILURE_REASON_CHARS - 1].rstrip() + "…"
    return candidate


def build_result_meta(
    result: Mapping[str, Any] | None,
    *,
    latency_ms: float | int | None = None,
    engine_used: str = "",
    fallback_chain: Sequence[str] | None = None,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    """从现有搜索结果字段确定性派生统一附加元数据（不修改 result）。

    result 可以是任意 Mapping 或 None；缺失/类型不符的字段按保守语义处理。
    """
    source: Mapping[str, Any] = result if isinstance(result, Mapping) else {}
    reasons: list[str] = []

    def add(code: str) -> None:
        if code not in reasons:
            reasons.append(code)

    # --- 结果数：以实际 results 条数为准 ---
    raw_results = source.get("results")
    if isinstance(raw_results, (list, tuple)):
        result_count = len(raw_results)
    else:
        raw_count = source.get("result_count")
        if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0:
            result_count = raw_count
        else:
            result_count = 0

    # --- 引擎 ---
    arg_engine = _as_str(engine_used)
    engine = arg_engine or _as_str(source.get("engine")) or _as_str(source.get("provider"))

    # --- 回退链 ---
    if fallback_chain is not None:
        chain = _as_str_list(fallback_chain)
    else:
        chain = (
            _as_str_list(source.get("providers_tried"))
            or _as_str_list(source.get("fallback_chain"))
            or _as_str_list(source.get("tried"))
        )

    # --- 失败判定 ---
    success_raw = source.get("success")
    success_flag: bool | None = success_raw if isinstance(success_raw, bool) else None
    error_text = _as_str(source.get("error"))
    arg_failure = _as_str(failure_reason)
    failure_text = _extract_failure_text(source.get("failure"))
    provider_failures = source.get("provider_failures")
    if success_flag is False:
        failed = True
    elif arg_failure or failure_text:
        failed = True
    elif success_flag is None and (error_text or _has_items(provider_failures)):
        failed = True
    else:
        failed = False
    status_unknown = success_flag is None and not failed

    if failed:
        add("search_failed")
    if result_count == 0:
        add("no_results")
    if status_unknown:
        add("success_missing")
    if success_flag is True and error_text:
        add("error_present")

    # --- 回退 / 部分失败信号 ---
    if source.get("fallback_used") is True:
        add("fallback_used")
    if source.get("config_degraded") is True:
        add("provider_config_degraded")
    if engine and engine in chain and chain.index(engine) > 0:
        add("fallback_used")
    if _has_items(provider_failures):
        add("provider_failures")
    if _has_items(source.get("unresponsive_engines")):
        add("unresponsive_engines")

    # --- search_quality / 顶层置信标记 ---
    search_quality = source.get("search_quality")
    sq: Mapping[str, Any] = search_quality if isinstance(search_quality, Mapping) else {}
    if sq.get("low_quality") is True:
        add("search_quality_low_quality")
    if sq.get("low_confidence") is True:
        add("search_quality_low_confidence")
    if source.get("low_confidence") is True:
        add("low_confidence")
    if source.get("low_quality_final") is True:
        add("low_quality_final")

    # --- 融合元数据 ---
    fusion = source.get("fusion")
    fm: Mapping[str, Any] = fusion if isinstance(fusion, Mapping) else {}
    if fm:
        fusion_low = fm.get("low_confidence")
        if fusion_low is True:
            add("fusion_low_confidence")
        elif not isinstance(fusion_low, bool):
            succeeded = fm.get("succeeded")
            if isinstance(succeeded, (list, tuple)):
                if len(succeeded) < 2:
                    add("fusion_low_confidence")
            else:
                add("fusion_confidence_unknown")
        top_up = fm.get("top_up")
        if isinstance(top_up, Mapping):
            if _has_items(top_up.get("attempted")):
                add("fusion_top_up_attempted")
            if _has_items(top_up.get("skipped_cooling")):
                add("fusion_top_up_skipped_cooling")
            stop_reason = _as_str(top_up.get("stop_reason")).lower()
            if stop_reason and stop_reason != "not_needed":
                add(f"fusion_top_up_{stop_reason}")
        if fm.get("timed_out"):
            add("fusion_timed_out")
        if _has_items(fm.get("cooling_skipped")):
            add("fusion_cooling_skipped")
        if _has_items(fm.get("failed")):
            add("provider_failures")

    # --- 时间过滤 ---
    if "time_filter" in source and source.get("time_filter") is not None:
        tf_raw = source.get("time_filter")
        if isinstance(tf_raw, Mapping) and tf_raw:
            mode = (_as_str(tf_raw.get("mode")) or _as_str(tf_raw.get("level"))).lower()
            tf_degraded = bool(tf_raw.get("degraded"))
            if mode == "exact":
                if tf_degraded:
                    add("time_filter_degraded")
            elif mode == "approximate":
                add("time_filter_approximate")
            elif mode == "unsupported":
                add("time_filter_unsupported")
            elif mode:
                add("time_filter_unknown")
            elif tf_degraded:
                add("time_filter_degraded")
            else:
                add("time_filter_unknown")
        else:
            add("time_filter_unknown")

    # --- degraded 汇总 ---
    degraded = bool(failed or status_unknown or result_count == 0) or any(
        code in _DEGRADED_REASONS or code.startswith("fusion_top_up_") for code in reasons
    )

    # --- quality ---
    has_quality_evidence = (
        isinstance(sq.get("low_quality"), bool)
        or isinstance(sq.get("low_confidence"), bool)
        or isinstance(fm.get("low_confidence"), bool)
    )
    positive_quality = sq.get("low_quality") is False or fm.get("low_confidence") is False
    low_quality_flag = failed or result_count == 0 or any(code in _LOW_QUALITY_REASONS for code in reasons)
    if not has_quality_evidence:
        add("quality_metadata_missing")
    if low_quality_flag:
        quality_level = "low"
    elif degraded:
        quality_level = "medium"
    elif positive_quality:
        quality_level = "high"
    else:
        quality_level = "medium"

    # --- uncertainty ---
    high_uncertainty = failed or result_count == 0 or any(code in _UNCERTAINTY_HIGH_REASONS for code in reasons)
    if high_uncertainty:
        uncertainty_level = "high"
    elif degraded or "quality_metadata_missing" in reasons:
        uncertainty_level = "medium"
    else:
        uncertainty_level = "low"

    quality_reasons = sorted(set(reasons) | ({"quality_ok"} if quality_level == "high" else set()))
    uncertainty_reasons = sorted(set(reasons) | ({"confidence_ok"} if uncertainty_level == "low" else set()))

    derived_failure = _derive_failure_reason(
        arg_reason=arg_failure,
        result=source,
        error_text=error_text,
        failed=failed,
        provider_failures=provider_failures,
    )

    return {
        "engineUsed": engine,
        "latencyMs": _normalize_latency(latency_ms),
        "degraded": degraded,
        "fallbackChain": chain,
        "failureReason": derived_failure,
        "resultCount": result_count,
        "quality": {"level": quality_level, "reasons": quality_reasons},
        "uncertainty": {"level": uncertainty_level, "reasons": uncertainty_reasons},
    }


def attach_result_meta(
    result: Mapping[str, Any],
    meta: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """返回 result 的浅拷贝，并在 ``RESULT_META_KEY`` 写入元数据（不修改入参）。"""
    attached: dict[str, Any] = dict(result)
    attached[RESULT_META_KEY] = dict(meta) if meta is not None else build_result_meta(result, **kwargs)
    return attached


__all__ = ["RESULT_META_KEY", "attach_result_meta", "build_result_meta"]
