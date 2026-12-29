# 由 mcp_server.py 拆分出的 MCP 工具实现；通过 srv 动态访问 mcp_server 的全局对象，保持可测性。
from collections.abc import Mapping
from typing import Any

from smart3w_mcp_tools._server import srv
from smart3w_provider_config import effective_searxng_instance
from smart3w_redact import redact_secrets, sanitize_error


def _redact_value(value: object) -> Any:
    """递归脱敏字符串，保留原有字段结构与非字符串值（脱敏错误/诊断输出）。"""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, Mapping):
        return {key: _redact_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    return value


def _check_search_health() -> dict[str, object]:
    """真实搜索一次，汇总实例可用性与引擎降级原因（不因引擎 CAPTCHA 让 doctor 失败）。"""
    instance = effective_searxng_instance()
    try:
        data = srv.search_web("smart3w", count=3, instance=instance)
    except Exception as exc:  # pragma: no cover - 诊断信息不应导致工具失败
        return {"status": "error", "success": False, "error": sanitize_error(exc)}
    summary: dict[str, object] = {
        "status": "ok" if data.get("success") else "error",
        "success": bool(data.get("success")),
        "instance": data.get("instance") or instance,
        "result_count": data.get("result_count", 0),
    }
    unresponsive = data.get("unresponsive_engines")
    if isinstance(unresponsive, list) and unresponsive:
        summary["unresponsive_engines"] = unresponsive
        summary["status"] = "degraded"
    if not data.get("success"):
        raw_error = data.get("error")
        summary["error"] = sanitize_error(raw_error) if raw_error is not None else None
    return summary


_DOCTOR_FORMATS = ("json", "text")


def smart3w_doctor(check_search: bool = False, format: str = "json") -> dict[str, object]:
    """Check if smart3w dependencies are installed and functional.

    Args:
        check_search: 是否顺带执行一次真实搜索健康检查（默认 False）。
        format: "json"（默认，保持原有结构）或 "text"（返回脱敏纯文本诊断）。

    Returns:
        dict: {success, output, providers, cache, rust?, search?}；format="text" 时为
        {success: True, format: "text", diagnostics: 文本}；参数非法或本地依赖检查失败时为
        {success: False, error, error_code}。
    """
    if not isinstance(check_search, bool):
        return {"success": False, "error": "check_search 必须是布尔值", "error_code": "INVALID_ARGUMENT"}
    if not isinstance(format, str) or format not in _DOCTOR_FORMATS:
        return {"success": False, "error": 'format 必须是 "json" 或 "text"', "error_code": "INVALID_ARGUMENT"}
    args = ["doctor"]
    if check_search:
        args.append("--check-search")
    try:
        output = srv._run_fetch(args)
    except srv.FetchError as exc:
        return {
            "success": False,
            "error": sanitize_error(exc),
            "error_code": exc.error_code,
        }
    # doctor 子进程 stdout 可能带出环境/代理/URL/userinfo 等敏感信息；
    # 成功字段保留原格式，只对字符串做脱敏替换。
    result: dict[str, object] = {"success": True, "output": redact_secrets(output.strip())}
    # 只读健康快照：API key 数量、按 key 的冷却分类与剩余时间；不发起额外请求。
    try:
        result["providers"] = srv.provider_health_status()
    except Exception as exc:  # pragma: no cover - 观测诊断不能拖垮 doctor
        result["providers"] = {"error": type(exc).__name__}
    try:
        from smart3w_cache_metrics import snapshot as cache_metrics_snapshot

        store = srv.PersistentFetchCache.from_env(
            max_entries=int(srv.get_runtime_setting("cache_max_entries", srv.DEFAULT_CACHE_SIZE))
        )
        result["cache"] = cache_metrics_snapshot(store)
    except Exception as exc:  # pragma: no cover - 观测诊断不能拖垮 doctor
        result["cache"] = {"error": type(exc).__name__}
    if check_search:
        result["search"] = _check_search_health()
    try:
        import smart3w_rust

        result["rust"] = smart3w_rust.doctor()
    except Exception as exc:  # pragma: no cover - 诊断信息不应导致工具失败
        result["rust"] = {"available": False, "error": sanitize_error(exc)}
    try:
        from smart3w_activity import activity_snapshot
        from smart3w_auth import current_owner

        result["activity"] = activity_snapshot(limit=5, owner=current_owner())
    except Exception as exc:  # pragma: no cover - 观测诊断不能拖垮 doctor
        result["activity"] = {"error": type(exc).__name__}
    if format == "text":
        try:
            from smart3w_diagnostics import build_diagnostics_text

            diagnostics = build_diagnostics_text(result, check_search=check_search)
        except Exception as exc:  # pragma: no cover - 诊断文本生成不应导致工具失败
            return {
                "success": True,
                "format": "text",
                "diagnostics": f"Smart3W diagnostics unavailable (errorType: {type(exc).__name__})\n",
            }
        return {"success": True, "format": "text", "diagnostics": diagnostics}
    # 防御性兜底：providers/cache/activity/search/rust 中的任意错误或字段
    # 都不得把凭据原样带到 JSON 输出；不删除字段、不改变非敏感值。
    return _redact_value(result)
