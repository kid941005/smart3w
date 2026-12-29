"""HTTP 请求、官方响应解析、聚合与安全行为（全部 MockTransport，不发起真实网络请求）。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import smart3w_provider_health as health
import smart3w_provider_usage as usage
import smart3w_search_providers as sp

Handler = Callable[[httpx.Request], httpx.Response]

TAVILY_KEY = "tvly-usage-test-key-0001-aaaa"
TAVILY_KEY_2 = "tvly-usage-test-key-0002-bbbb"
TAVILY_KEY_3 = "tvly-usage-test-key-0003-cccc"
FIRECRAWL_KEY = "fc-usage-test-key-0001-aaaa"
DEEPSEEK_KEY = "sk-deepseek-usage-test-key-0001-aaaa"
DEEPSEEK_KEY_2 = "sk-deepseek-usage-test-key-0002-bbbb"


def _known_key_envs() -> set[str]:
    names = {name for group in usage._KEY_ENV_CANDIDATES.values() for name in group}
    for provider in sp.PROVIDERS.values():
        names.update(getattr(provider, "key_envs", ()))
        names.update(getattr(provider, "multi_key_envs", ()))
    return names


@pytest.fixture(autouse=True)
def _isolated_provider_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in sorted(_known_key_envs()):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("SMART3W_HOME", raising=False)
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))


def _write_config(keys: dict[str, list[str]]) -> None:
    path = Path(os.environ["SMART3W_PROVIDER_CONFIG_FILE"])
    path.write_text(json.dumps({"version": 1, "keys": keys}, ensure_ascii=False), encoding="utf-8")


def _recording_transport(handler: Handler) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped), requests


def _json(payload: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


def _tavily_success(used: int, limit: int) -> dict[str, Any]:
    return {
        "key": {"usage": used, "limit": limit, "search_usage": used},
        "account": {
            "current_plan": "Researcher",
            "plan_usage": used,
            "plan_limit": limit,
            "paygo_usage": 0,
            "paygo_limit": 0,
            "search_usage": used,
        },
    }


def _dumped(result: dict[str, Any], *secrets: str) -> str:
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for secret in secrets:
        assert secret not in text
    return text


def _assert_identity(entry: dict[str, Any], provider: str, key: str, source: str) -> None:
    assert entry["masked"] == sp.mask_api_key(key)
    assert key not in entry["masked"]
    assert entry["fingerprint"] == health.key_fingerprint(provider, key)
    assert entry["source"] == source
    assert entry["removable"] is (source == "webui")
    if source == "webui":
        assert entry["source_label"] == "WebUI 配置"
    else:
        assert entry["source_label"].startswith("环境变量")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            {
                "key": {"usage": 2, "limit": 1000, "search_usage": 2},
                "account": {
                    "current_plan": "Researcher",
                    "plan_usage": 2,
                    "plan_limit": 1000,
                    "paygo_usage": 0,
                    "paygo_limit": 0,
                    "search_usage": 2,
                },
            },
            (998, 1000, 2, 0.2, "key.limit", "key.usage"),
            id="key-limit-and-usage",
        ),
        pytest.param(
            {
                "key": {"usage": None, "limit": None, "search_usage": None},
                "account": {
                    "current_plan": "Researcher",
                    "plan_usage": 2,
                    "plan_limit": 1000,
                    "paygo_usage": 0,
                    "paygo_limit": 0,
                    "search_usage": 2,
                },
            },
            (998, 1000, 2, 0.2, "account.plan_limit", "account.plan_usage"),
            id="null-key-limit-falls-back-to-plan",
        ),
        pytest.param(
            {
                "key": {"usage": None, "limit": None},
                "account": {"plan_usage": None, "plan_limit": 1000, "search_usage": 7},
            },
            (993, 1000, 7, 0.7, "account.plan_limit", "account.search_usage"),
            id="account-search-usage-fallback",
        ),
        pytest.param(
            {"key": {"usage": "4", "limit": "20"}, "account": {}},
            (16, 20, 4, 20.0, "key.limit", "key.usage"),
            id="numeric-strings",
        ),
        pytest.param(
            {"key": {"usage": 4, "limit": None, "search_usage": 6}, "account": {}},
            (None, None, 4, None, "", "key.usage"),
            id="usage-without-limit-stays-incomplete",
        ),
        pytest.param(
            {"key": {"limit": 50}, "account": {}},
            (None, 50, None, None, "key.limit", ""),
            id="limit-without-usage-stays-incomplete",
        ),
        pytest.param(
            {"key": {}, "account": {"plan_usage": 3}},
            (None, None, 3, None, "", "account.plan_usage"),
            id="account-usage-only",
        ),
    ],
)
def test_tavily_usage_parsing_and_official_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    expected: tuple[Any, Any, Any, Any, str, str],
) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    noisy_payload = {**payload, "echo": key}
    transport, requests = _recording_transport(lambda request: _json(noisy_payload))

    result = usage.query_provider_usage("tavily", timeout=3.25, transport=transport)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.tavily.com/usage"
    assert request.headers["authorization"] == f"Bearer {key}"
    assert request.headers["accept"] == "application/json"

    remaining, limit, used, percent_used, limit_source, usage_source = expected
    assert result["provider"] == "tavily"
    assert result["label"] == "Tavily"
    assert result["status"] == "ok"
    assert result["supported"] is True
    assert result["kind"] == "free_quota"
    assert result["unit"] == "次"
    assert result["remaining"] == remaining
    assert result["limit"] == limit
    assert result["used"] == used
    assert result["percent_used"] == percent_used
    assert result["reason_code"] == ""
    assert result["key_count"] == 1
    assert result["ok_count"] == 1
    assert result["error_count"] == 0
    assert result["docs_url"] == usage.PROVIDER_USAGE_META["tavily"]["docs_url"]
    assert isinstance(result["checked_at"], str) and result["checked_at"].endswith("Z")

    entry = result["keys"][0]
    _assert_identity(entry, "tavily", key, "env")
    assert entry["status"] == "ok"
    assert entry["kind"] == "free_quota"
    assert entry["summary"] == result["summary"]
    assert entry["details"]["limit_source"] == limit_source
    assert entry["details"]["usage_source"] == usage_source
    assert entry["details"]["current_plan"] == ("Researcher" if "current_plan" in payload.get("account", {}) else None)
    assert entry["category"] == ""
    assert entry["error_code"] == ""
    assert entry["http_status"] is None
    if remaining is not None:
        assert "官方" in result["summary"] and "剩余" in result["summary"]
        assert str(remaining) in result["summary"]
    elif limit is None and used is not None:
        assert "上限未在响应中提供" in result["summary"]
    elif used is None and limit is not None:
        assert "已用未在响应中提供" in result["summary"]
    _dumped(result, key)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="empty-object"),
        pytest.param({"error": "no usage fields here"}, id="error-only"),
        pytest.param(
            {"key": {"usage": True, "limit": "abc"}, "account": {"current_plan": "Researcher", "plan_limit": None}},
            id="booleans-and-non-numeric-strings-ignored",
        ),
        pytest.param({"key": "not-an-object", "account": []}, id="wrong-field-types"),
    ],
)
def test_tavily_malformed_usage_payload_is_safe_invalid_response(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    marker = f"upstream-body-marker-{key}"
    noisy_payload = {**payload, "echo": marker}
    transport, requests = _recording_transport(lambda request: _json(noisy_payload))

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 1
    assert result["status"] == "error"
    assert result["supported"] is True
    assert result["unit"] is None
    assert result["ok_count"] == 0
    assert result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "invalid_response"
    assert entry["error_code"] == "INVALID_RESPONSE"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert entry["details"] == {}
    assert result["summary"] == entry["summary"]
    assert marker not in result["summary"]
    _dumped(result, key, marker)


def test_firecrawl_v2_usage_reports_team_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    payload = {
        "success": True,
        "data": {
            "remainingCredits": 2500,
            "planCredits": 3000,
            "billingPeriodStart": "2026-12-01T00:00:00Z",
            "billingPeriodEnd": "2027-01-01T00:00:00Z",
        },
        "echo": key,
    }
    transport, requests = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.firecrawl.dev/v2/team/credit-usage"
    assert request.headers["authorization"] == f"Bearer {key}"
    assert request.headers["accept"] == "application/json"
    assert result["provider"] == "firecrawl"
    assert result["label"] == "Firecrawl"
    assert result["status"] == "ok"
    assert result["supported"] is True
    assert result["kind"] == "credits"
    assert result["unit"] == "credits"
    assert result["remaining"] == 2500
    assert result["limit"] == 3000
    assert result["used"] == 500
    assert result["percent_used"] == 16.67
    assert result["key_count"] == 1 and result["ok_count"] == 1 and result["error_count"] == 0
    assert "官方 credits" in result["summary"] and "2500" in result["summary"] and "3000" in result["summary"]
    assert "不等同于纯免费搜索额度" in result["note"]
    entry = result["keys"][0]
    _assert_identity(entry, "firecrawl", key, "env")
    assert entry["status"] == "ok"
    assert entry["kind"] == "credits"
    assert entry["summary"] == result["summary"]
    assert entry["details"] == {
        "remaining_credits": 2500,
        "plan_credits": 3000,
        "billing_period_start": "2026-12-01T00:00:00Z",
        "billing_period_end": "2027-01-01T00:00:00Z",
    }
    _dumped(result, key)


def test_firecrawl_legacy_v1_top_level_fields_are_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    payload = {"remaining_credits": 125.5, "plan_credits": 500.0, "echo": key}
    transport, requests = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.firecrawl.dev/v2/team/credit-usage"
    assert result["status"] == "ok"
    assert result["kind"] == "credits"
    assert result["remaining"] == 125.5
    assert result["limit"] == 500
    assert result["used"] == 374.5
    assert result["percent_used"] == 74.9
    assert result["unit"] == "credits"
    assert result["keys"][0]["details"] == {
        "remaining_credits": 125.5,
        "plan_credits": 500,
        "billing_period_start": None,
        "billing_period_end": None,
    }
    _dumped(result, key)


def test_firecrawl_v2_data_takes_precedence_over_top_level(monkeypatch: pytest.MonkeyPatch) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    payload = {
        "success": True,
        "remaining_credits": 999,
        "plan_credits": 1000,
        "data": {"remainingCredits": 8, "planCredits": 10},
    }
    transport, _ = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert result["status"] == "ok"
    assert (result["remaining"], result["limit"], result["used"], result["percent_used"]) == (8, 10, 2, 20.0)
    _dumped(result, key)


@pytest.mark.parametrize(
    ("data", "remaining", "limit", "used", "fragment"),
    [
        pytest.param({"remainingCredits": 42}, 42, None, None, "上限未在响应中提供", id="remaining-only"),
        pytest.param({"planCredits": 100}, None, 100, None, "剩余未在响应中提供", id="limit-only"),
        pytest.param({"remainingCredits": 0, "planCredits": 0}, 0, 0, 0, "官方", id="zero-values-are-official"),
    ],
)
def test_firecrawl_missing_credit_fields_are_not_invented(
    monkeypatch: pytest.MonkeyPatch,
    data: dict[str, Any],
    remaining: Any,
    limit: Any,
    used: Any,
    fragment: str,
) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    transport, _ = _recording_transport(lambda request: _json({"success": True, "data": data}))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert result["status"] == "ok"
    assert result["kind"] == "credits"
    assert result["remaining"] == remaining
    assert result["limit"] == limit
    assert result["used"] == used
    assert result["percent_used"] is None
    assert fragment in result["summary"]
    _dumped(result, key)


def test_firecrawl_success_false_is_safe_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    marker = f"insufficient_quota: upstream failure for {key}"
    payload = {"success": False, "error": marker, "errorCode": "insufficient_quota", "message": marker}
    transport, requests = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert len(requests) == 1
    assert result["status"] == "error"
    assert result["kind"] == "credits"
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "quota"
    assert entry["error_code"] == "PROVIDER_ERROR"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert entry["details"] == {}
    assert "配额或套餐受限" in entry["summary"]
    assert marker not in entry["summary"]
    assert result["summary"] == entry["summary"]
    _dumped(result, key, marker)


def test_deepseek_single_currency_balance_and_grant_details(monkeypatch: pytest.MonkeyPatch) -> None:
    key = DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", key)
    payload = {
        "is_available": True,
        "balance_infos": [
            {"currency": "CNY", "total_balance": "110.50", "granted_balance": "10.00", "topped_up_balance": "100.50"},
            {"currency": "CNY", "total_balance": 4.5, "granted_balance": 0, "topped_up_balance": 4.5},
        ],
        "echo": key,
    }
    transport, requests = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.deepseek.com/user/balance"
    assert request.headers["authorization"] == f"Bearer {key}"
    assert request.headers["accept"] == "application/json"
    assert result["provider"] == "deepseek"
    assert result["status"] == "ok"
    assert result["kind"] == "account_balance"
    assert result["unit"] == "CNY"
    assert result["remaining"] == 115.0
    assert result["limit"] is None
    assert result["used"] is None
    assert result["percent_used"] is None
    assert "账户余额" in result["note"]
    assert "不是每月免费搜索次数" in result["note"]
    assert "总余额 110.5" in result["summary"] and "赠金 10" in result["summary"]
    assert "充值 100.5" in result["summary"] and "4.5" in result["summary"]
    entry = result["keys"][0]
    _assert_identity(entry, "deepseek", key, "env")
    assert entry["status"] == "ok"
    assert entry["kind"] == "account_balance"
    assert entry["remaining"] == 115.0
    assert entry["limit"] is None and entry["used"] is None and entry["percent_used"] is None
    assert entry["details"] == {
        "is_available": True,
        "balance_infos": [
            {"currency": "CNY", "total_balance": 110.5, "granted_balance": 10, "topped_up_balance": 100.5},
            {"currency": "CNY", "total_balance": 4.5, "granted_balance": 0, "topped_up_balance": 4.5},
        ],
    }
    _dumped(result, key)


def test_deepseek_multi_currency_keeps_currencies_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    key = DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", key)
    payload = {
        "is_available": True,
        "balance_infos": [
            {"currency": "CNY", "total_balance": 12, "granted_balance": 2, "topped_up_balance": 10},
            {"currency": "USD", "total_balance": "1.25", "granted_balance": 0.25, "topped_up_balance": 1},
        ],
    }
    transport, _ = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert result["status"] == "ok"
    assert result["kind"] == "account_balance"
    assert result["unit"] is None
    assert result["remaining"] is None
    assert result["limit"] is None and result["used"] is None and result["percent_used"] is None
    assert "CNY 总余额 12" in result["summary"]
    assert "USD 总余额 1.25" in result["summary"]
    assert len(result["keys"][0]["details"]["balance_infos"]) == 2
    _dumped(result, key)


def test_deepseek_unavailable_flag_is_preserved_without_inventing_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    key = DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", key)
    payload = {"is_available": False, "balance_infos": []}
    transport, _ = _recording_transport(lambda request: _json(payload))

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert result["status"] == "ok"
    assert result["kind"] == "account_balance"
    assert result["remaining"] is None and result["unit"] is None
    assert "is_available=false" in result["summary"]
    assert result["keys"][0]["details"] == {"is_available": False, "balance_infos": []}
    _dumped(result, key)


def test_deepseek_available_with_empty_balances_does_not_invent_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    key = DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", key)
    transport, _ = _recording_transport(lambda request: _json({"is_available": True, "balance_infos": []}))

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert result["status"] == "ok"
    assert result["kind"] == "account_balance"
    assert result["remaining"] is None and result["unit"] is None
    assert "未返回各币种余额明细" in result["summary"]
    assert result["keys"][0]["details"] == {"is_available": True, "balance_infos": []}
    _dumped(result, key)


@pytest.mark.parametrize(
    ("provider", "env_name", "payload"),
    [
        pytest.param(
            "deepseek",
            "SMART3W_DEEPSEEK_API_KEY",
            {"is_available": True, "balance_infos": "bad"},
            id="deepseek-wrong-balance-type",
        ),
        pytest.param(
            "deepseek", "SMART3W_DEEPSEEK_API_KEY", {"balance_infos": []}, id="deepseek-no-balances-and-no-availability"
        ),
        pytest.param(
            "firecrawl", "SMART3W_FIRECRAWL_API_KEY", {"success": True, "data": {}}, id="firecrawl-empty-data"
        ),
        pytest.param(
            "firecrawl", "SMART3W_FIRECRAWL_API_KEY", {"success": True, "data": "bad"}, id="firecrawl-wrong-data-type"
        ),
    ],
)
def test_supported_provider_malformed_payloads_are_safe_errors(
    monkeypatch: pytest.MonkeyPatch, provider: str, env_name: str, payload: dict[str, Any]
) -> None:
    key = {"deepseek": DEEPSEEK_KEY, "firecrawl": FIRECRAWL_KEY}[provider]
    monkeypatch.setenv(env_name, key)
    marker = f"raw-upstream-{key}"
    noisy_payload = {**payload, "echo": marker}
    transport, requests = _recording_transport(lambda request: _json(noisy_payload))

    result = usage.query_provider_usage(provider, transport=transport)

    assert len(requests) == 1
    assert result["status"] == "error"
    assert result["supported"] is True
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "invalid_response"
    assert entry["error_code"] == "INVALID_RESPONSE"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert entry["details"] == {}
    assert result["summary"] == entry["summary"]
    _dumped(result, key, marker)


@pytest.mark.parametrize(
    ("status", "category", "retryable", "fragment"),
    [
        pytest.param(401, "auth", False, "认证失败", id="401-auth"),
        pytest.param(403, "auth", False, "权限", id="403-auth"),
        pytest.param(402, "quota", False, "额度或套餐受限", id="402-quota"),
        pytest.param(429, "rate_limit", True, "限流", id="429-rate-limit"),
        pytest.param(408, "timeout", True, "超时", id="408-timeout"),
        pytest.param(504, "timeout", True, "超时", id="504-timeout"),
        pytest.param(500, "server_error", True, "暂时不可用", id="500-server-error"),
        pytest.param(503, "server_error", True, "暂时不可用", id="503-server-error"),
        pytest.param(302, "client_error", False, "重定向", id="302-redirect-not-followed"),
        pytest.param(404, "client_error", False, "不可用", id="404-not-found"),
        pytest.param(400, "client_error", False, "查询失败", id="400-client-error"),
    ],
)
def test_http_errors_are_classified_and_never_echo_upstream_body(
    monkeypatch: pytest.MonkeyPatch, status: int, category: str, retryable: bool, fragment: str
) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    marker = f"upstream-body-marker-{key}"
    headers = {"content-type": "text/plain; charset=utf-8"}
    if status == 302:
        headers["location"] = "https://redirect.invalid/must-not-follow"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, content=f"{marker} {request.url}".encode())

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.tavily.com/usage"
    assert result["status"] == "error"
    assert result["supported"] is True
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == category
    assert entry["error_code"] == f"HTTP_{status}"
    assert entry["http_status"] == status
    assert entry["retryable"] is retryable
    assert entry["summary"] == result["summary"]
    assert fragment in entry["summary"]
    assert marker not in entry["summary"]
    assert "redirect.invalid" not in result["summary"]
    _dumped(result, key, marker, "redirect.invalid")


@pytest.mark.parametrize("body_kind", ["empty", "whitespace", "html", "truncated"])
def test_invalid_json_bodies_return_safe_invalid_json_error(monkeypatch: pytest.MonkeyPatch, body_kind: str) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    marker = f"upstream-invalid-json-marker-{key}"
    bodies = {
        "empty": b"",
        "whitespace": b" \n\t ",
        "html": f"<html>{marker}</html>".encode(),
        "truncated": f'{{"echo": "{marker}", "key":'.encode(),
    }
    transport, requests = _recording_transport(lambda request: httpx.Response(200, content=bodies[body_kind]))

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 1
    assert result["status"] == "error"
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "invalid_response"
    assert entry["error_code"] == "INVALID_JSON"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert entry["summary"] == result["summary"]
    assert "JSON" in entry["summary"]
    _dumped(result, key, marker)


@pytest.mark.parametrize("body", [b'"text"', b"123", b"true", b"null", b"[]"])
def test_valid_json_non_object_payload_is_safe_invalid_response(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    key = FIRECRAWL_KEY
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", key)
    transport, _ = _recording_transport(lambda request: httpx.Response(200, content=body))

    result = usage.query_provider_usage("firecrawl", transport=transport)

    assert result["status"] == "error"
    assert result["unit"] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "invalid_response"
    assert entry["error_code"] == "INVALID_RESPONSE"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert entry["details"] == {}
    _dumped(result, key)


def test_oversized_response_is_rejected_before_json_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    oversized = b"x" * (1024 * 1024 + 1)
    transport, requests = _recording_transport(lambda request: httpx.Response(200, content=oversized))

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 1
    assert result["status"] == "error"
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == "invalid_response"
    assert entry["error_code"] == "RESPONSE_TOO_LARGE"
    assert entry["http_status"] == 200
    assert entry["retryable"] is False
    assert "上限" in entry["summary"] or "大小" in entry["summary"]
    assert result["summary"] == entry["summary"]
    _dumped(result, key)


@pytest.mark.parametrize(
    ("build_exception", "category", "error_code", "retryable", "expected_summary"),
    [
        pytest.param(
            lambda request, key: httpx.ReadTimeout(f"simulated timeout {key}", request=request),
            "timeout",
            "TIMEOUT",
            True,
            "官方用量查询超时，请稍后重试",
            id="read-timeout",
        ),
        pytest.param(
            lambda request, key: httpx.ConnectError(f"simulated connect failure {key}", request=request),
            "network",
            "NETWORK_ERROR",
            True,
            "网络错误，无法连接官方用量接口",
            id="connect-error",
        ),
        pytest.param(
            lambda request, key: RuntimeError(f"simulated internal failure {key}"),
            "unknown",
            "INTERNAL_ERROR",
            False,
            "用量查询内部错误",
            id="unexpected-exception",
        ),
    ],
)
def test_transport_exceptions_map_to_safe_errors_without_key_leak(
    monkeypatch: pytest.MonkeyPatch,
    build_exception: Callable[[httpx.Request, str], BaseException],
    category: str,
    error_code: str,
    retryable: bool,
    expected_summary: str,
) -> None:
    key = DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", key)

    def handler(request: httpx.Request) -> httpx.Response:
        raise build_exception(request, key)

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.deepseek.com/user/balance"
    assert result["status"] == "error"
    assert result["unit"] is None
    assert result["ok_count"] == 0 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used"):
        assert result[field] is None
    entry = result["keys"][0]
    assert entry["status"] == "error"
    assert entry["category"] == category
    assert entry["error_code"] == error_code
    assert entry["http_status"] is None
    assert entry["retryable"] is retryable
    assert entry["summary"] == expected_summary
    assert result["summary"] == expected_summary
    _dumped(result, key)


def test_multikey_same_unit_aggregates_and_dedupes_env_and_webui_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    k1, k2, k3 = TAVILY_KEY, TAVILY_KEY_2, TAVILY_KEY_3
    monkeypatch.setenv("SMART3W_TAVILY_API_KEYS", f"{k1}\n{k2}\n{k1}")
    _write_config({"tavily": [k2, k3, k3]})
    usage_by_key = {
        k1: _tavily_success(2, 1000),
        k2: _tavily_success(10, 2000),
        k3: _tavily_success(100, 5000),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].removeprefix("Bearer ")
        return _json({**usage_by_key[key], "echo": key})

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 3
    assert {request.headers["authorization"] for request in requests} == {
        f"Bearer {k1}",
        f"Bearer {k2}",
        f"Bearer {k3}",
    }
    assert all(str(request.url) == "https://api.tavily.com/usage" for request in requests)
    assert result["status"] == "ok"
    assert result["supported"] is True
    assert result["kind"] == "free_quota"
    assert result["key_count"] == 3 and result["ok_count"] == 3 and result["error_count"] == 0
    assert result["remaining"] == 998 + 1990 + 4900
    assert result["limit"] == 8000
    assert result["used"] == 112
    assert result["unit"] == "次"
    assert result["percent_used"] == 1.4
    assert result["summary"].startswith("3 个 Key 合计")
    assert "7888" in result["summary"] and "8000" in result["summary"] and "112" in result["summary"]
    by_fp = {entry["fingerprint"]: entry for entry in result["keys"]}
    assert set(by_fp) == {health.key_fingerprint("tavily", k) for k in (k1, k2, k3)}
    for key, expected_source, expected_remaining, expected_limit, expected_used in (
        (k1, "env", 998, 1000, 2),
        (k2, "env", 1990, 2000, 10),
        (k3, "webui", 4900, 5000, 100),
    ):
        entry = by_fp[health.key_fingerprint("tavily", key)]
        _assert_identity(entry, "tavily", key, expected_source)
        assert entry["status"] == "ok"
        assert entry["remaining"] == expected_remaining
        assert entry["limit"] == expected_limit
        assert entry["used"] == expected_used
        assert entry["unit"] == "次"
    _dumped(result, k1, k2, k3)


def test_multikey_partial_failure_isolated_and_not_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    k1, k2 = TAVILY_KEY, TAVILY_KEY_2
    monkeypatch.setenv("SMART3W_TAVILY_API_KEYS", f"{k1}\n{k2}")
    marker = f"limited-upstream-body-{k2}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"] == f"Bearer {k1}":
            return _json({**_tavily_success(2, 1000), "echo": k1})
        return httpx.Response(429, content=f"{marker} {k2}".encode())

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("tavily", transport=transport)

    assert len(requests) == 2
    assert result["status"] == "partial"
    assert result["supported"] is True
    assert result["key_count"] == 2 and result["ok_count"] == 1 and result["error_count"] == 1
    for field in ("remaining", "limit", "used", "percent_used", "unit"):
        assert result[field] is None
    assert "2 个 Key" in result["summary"]
    assert "1 个成功，1 个失败" in result["summary"] and "未合并数值" in result["summary"]
    by_fp = {entry["fingerprint"]: entry for entry in result["keys"]}
    ok_entry = by_fp[health.key_fingerprint("tavily", k1)]
    failed_entry = by_fp[health.key_fingerprint("tavily", k2)]
    assert ok_entry["status"] == "ok"
    assert (ok_entry["remaining"], ok_entry["limit"], ok_entry["used"], ok_entry["unit"]) == (998, 1000, 2, "次")
    assert failed_entry["status"] == "error"
    assert failed_entry["category"] == "rate_limit"
    assert failed_entry["error_code"] == "HTTP_429"
    assert failed_entry["http_status"] == 429
    assert failed_entry["retryable"] is True
    assert failed_entry["remaining"] is None and failed_entry["limit"] is None and failed_entry["used"] is None
    assert marker not in result["summary"]
    _dumped(result, k1, k2, marker)


def test_multikey_all_failed_is_error_not_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    k1, k2 = DEEPSEEK_KEY, DEEPSEEK_KEY_2
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", f"{k1}\n{k2}")
    transport, requests = _recording_transport(lambda request: httpx.Response(503, content=b"upstream unavailable"))

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert len(requests) == 2
    assert result["status"] == "error"
    assert result["key_count"] == 2 and result["ok_count"] == 0 and result["error_count"] == 2
    for field in ("remaining", "limit", "used", "percent_used", "unit"):
        assert result[field] is None
    assert result["summary"].startswith("2 个 Key 查询全部失败：")
    assert "HTTP 503" in result["summary"]
    assert all(entry["status"] == "error" for entry in result["keys"])
    assert {entry["category"] for entry in result["keys"]} == {"server_error"}
    assert {entry["error_code"] for entry in result["keys"]} == {"HTTP_503"}
    _dumped(result, k1, k2)


def test_deepseek_multikey_same_currency_sums_across_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    d1, d2 = DEEPSEEK_KEY, DEEPSEEK_KEY_2
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", f"{d1}\n{d2}")
    balances = {
        d1: {
            "is_available": True,
            "balance_infos": [
                {"currency": "CNY", "total_balance": 5.5, "granted_balance": 1, "topped_up_balance": 4.5}
            ],
        },
        d2: {
            "is_available": True,
            "balance_infos": [
                {"currency": "CNY", "total_balance": 4.25, "granted_balance": 0.25, "topped_up_balance": 4}
            ],
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].removeprefix("Bearer ")
        return _json(balances[key])

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert len(requests) == 2
    assert {str(request.url) for request in requests} == {"https://api.deepseek.com/user/balance"}
    assert result["status"] == "ok"
    assert result["kind"] == "account_balance"
    assert result["key_count"] == 2 and result["ok_count"] == 2 and result["error_count"] == 0
    assert result["unit"] == "CNY"
    assert result["remaining"] == 9.75
    assert result["limit"] is None and result["used"] is None and result["percent_used"] is None
    assert result["summary"] == "2 个 Key 合计：账户余额 9.75 CNY"
    assert [entry["remaining"] for entry in result["keys"]] == [5.5, 4.25]
    assert all(entry["unit"] == "CNY" for entry in result["keys"])
    _dumped(result, d1, d2)


def test_deepseek_multikey_different_currencies_are_not_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    d1, d2 = DEEPSEEK_KEY, DEEPSEEK_KEY_2
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEYS", f"{d1}\n{d2}")
    balances = {
        d1: {
            "is_available": True,
            "balance_infos": [{"currency": "CNY", "total_balance": 10, "granted_balance": 0, "topped_up_balance": 10}],
        },
        d2: {
            "is_available": True,
            "balance_infos": [{"currency": "USD", "total_balance": 5, "granted_balance": 0, "topped_up_balance": 5}],
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].removeprefix("Bearer ")
        return _json(balances[key])

    transport, requests = _recording_transport(handler)

    result = usage.query_provider_usage("deepseek", transport=transport)

    assert len(requests) == 2
    assert result["status"] == "ok"
    assert result["supported"] is True
    assert result["key_count"] == 2 and result["ok_count"] == 2 and result["error_count"] == 0
    for field in ("remaining", "limit", "used", "percent_used", "unit"):
        assert result[field] is None
    assert "币种/单位不一致或缺失" in result["summary"]
    assert "未合并数值" in result["summary"]
    by_fp = {entry["fingerprint"]: entry for entry in result["keys"]}
    cny_entry = by_fp[health.key_fingerprint("deepseek", d1)]
    usd_entry = by_fp[health.key_fingerprint("deepseek", d2)]
    assert (cny_entry["status"], cny_entry["unit"], cny_entry["remaining"]) == ("ok", "CNY", 10)
    assert (usd_entry["status"], usd_entry["unit"], usd_entry["remaining"]) == ("ok", "USD", 5)
    _dumped(result, d1, d2)


def test_query_all_reports_each_provider_outcome_without_masking_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    tkey, dkey = TAVILY_KEY, DEEPSEEK_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", tkey)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", dkey)
    marker = f"deepseek-upstream-failure-{dkey}"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://api.tavily.com/usage":
            return _json(_tavily_success(2, 1000))
        if url == "https://api.deepseek.com/user/balance":
            return httpx.Response(500, content=f"{marker} {dkey}".encode())
        return httpx.Response(599, content=f"unexpected request to {url}".encode())

    transport, requests = _recording_transport(handler)
    names = [
        "tavily",
        "deepseek",
        "firecrawl",
        "brave",
        "Tavily",
        "  deepseek  ",
        "searx",
        "unknown-provider",
    ]

    result = usage.query_all_usage(names=names, timeout=4.0, transport=transport)

    assert [str(request.url) for request in requests] == [
        "https://api.tavily.com/usage",
        "https://api.deepseek.com/user/balance",
    ]
    assert isinstance(result["checked_at"], str) and result["checked_at"].endswith("Z")
    assert [item["provider"] for item in result["providers"]] == [
        "tavily",
        "deepseek",
        "firecrawl",
        "brave",
        "searxng",
        "unknown-provider",
    ]
    assert [item["status"] for item in result["providers"]] == [
        "ok",
        "error",
        "missing_key",
        "unsupported",
        "unsupported",
        "unsupported",
    ]
    assert result["counts"] == {
        "total": 6,
        "ok": 1,
        "partial": 0,
        "error": 1,
        "missing_key": 1,
        "unsupported": 3,
    }
    by_provider = {item["provider"]: item for item in result["providers"]}
    assert (by_provider["tavily"]["remaining"], by_provider["tavily"]["limit"]) == (998, 1000)
    assert by_provider["deepseek"]["summary"] == by_provider["deepseek"]["keys"][0]["summary"]
    assert "HTTP 500" in by_provider["deepseek"]["summary"]
    assert marker not in by_provider["deepseek"]["summary"]
    assert by_provider["firecrawl"]["summary"].startswith("未配置 Firecrawl API Key")
    assert by_provider["brave"]["reason_code"] == "admin_key_required"
    assert by_provider["searxng"]["reason_code"] == "no_endpoint"
    assert by_provider["unknown-provider"]["reason_code"] == "unknown_provider"
    _dumped(result, tkey, dkey, marker)


def test_query_all_default_names_lists_every_provider_and_skips_network_when_keys_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no request expected without keys: {request.url}")

    transport, requests = _recording_transport(forbidden)

    result = usage.query_all_usage(transport=transport)

    assert requests == []
    assert len(result["providers"]) == len(usage.usage_providers())
    assert len(result["providers"]) >= 9
    assert [item["provider"] for item in result["providers"]] == usage.usage_providers()
    for item in result["providers"]:
        assert item["status"] == ("missing_key" if item["supported"] else "unsupported")
        assert item["keys"] == []
        for field in ("remaining", "limit", "used", "percent_used"):
            assert item[field] is None
    counts = result["counts"]
    assert counts["total"] == len(result["providers"])
    assert counts["ok"] == counts["partial"] == counts["error"] == 0
    assert counts["missing_key"] == sum(1 for item in result["providers"] if item["status"] == "missing_key")
    assert counts["unsupported"] == sum(1 for item in result["providers"] if item["status"] == "unsupported")
    assert counts["missing_key"] + counts["unsupported"] == counts["total"]
    _dumped(result)


def test_query_all_isolates_unexpected_internal_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    key = TAVILY_KEY

    def explode(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(f"unexpected failure with {key}")

    monkeypatch.setattr(usage, "query_provider_usage", explode)

    result = usage.query_all_usage(["tavily", "brave"], transport=None)

    assert [item["provider"] for item in result["providers"]] == ["tavily", "brave"]
    supported_result, unsupported_result = result["providers"]
    assert supported_result["status"] == "error"
    assert supported_result["supported"] is True
    assert supported_result["reason_code"] == "internal_error"
    assert supported_result["summary"] == "用量查询内部错误"
    assert supported_result["unit"] is None
    assert supported_result["keys"] == []
    assert unsupported_result["status"] == "unsupported"
    assert unsupported_result["summary"] == usage.PROVIDER_USAGE_META["brave"]["summary"]
    assert result["counts"] == {
        "total": 2,
        "ok": 0,
        "partial": 0,
        "error": 1,
        "missing_key": 0,
        "unsupported": 1,
    }
    _dumped(result, key)


def test_injected_transport_bypasses_proxy_and_sets_safe_client_options(monkeypatch: pytest.MonkeyPatch) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    payload = _tavily_success(2, 1000)
    mock_transport = httpx.MockTransport(lambda request: _json(payload))
    proxy_calls: list[str] = []

    def forbidden_proxy(url: str) -> str:
        proxy_calls.append(url)
        return "http://proxy.invalid:8080"

    monkeypatch.setattr(usage, "_proxy_for_url", forbidden_proxy)
    real_client = httpx.Client
    captured: dict[str, Any] = {}

    def spy_client(*args: Any, **kwargs: Any) -> httpx.Client:
        captured["args"] = args
        captured["kwargs"] = dict(kwargs)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(usage.httpx, "Client", spy_client)

    result = usage.query_provider_usage("tavily", timeout=2.5, transport=mock_transport)

    assert result["status"] == "ok"
    assert proxy_calls == []
    assert captured["args"] == ()
    kwargs = captured["kwargs"]
    assert kwargs["transport"] is mock_transport
    assert "proxy" not in kwargs
    assert kwargs["timeout"] == 2.5
    assert kwargs["follow_redirects"] is False
    assert kwargs["trust_env"] is False
    _dumped(result, key)


def test_default_client_resolves_proxy_only_for_fixed_official_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    key = TAVILY_KEY
    monkeypatch.setenv("SMART3W_TAVILY_API_KEY", key)
    payload = _tavily_success(2, 1000)
    mock_transport, requests = _recording_transport(lambda request: _json(payload))
    proxy_calls: list[str] = []

    def fake_proxy(url: str) -> str:
        proxy_calls.append(url)
        return "http://127.0.0.1:9"

    monkeypatch.setattr(usage, "_proxy_for_url", fake_proxy)
    real_client = httpx.Client
    captured: dict[str, Any] = {}

    def spy_client(*args: Any, **kwargs: Any) -> httpx.Client:
        captured["args"] = args
        captured["kwargs"] = dict(kwargs)
        forwarded = dict(kwargs)
        forwarded.pop("proxy", None)
        forwarded["transport"] = mock_transport
        return real_client(*args, **forwarded)

    monkeypatch.setattr(usage.httpx, "Client", spy_client)

    result = usage.query_provider_usage("tavily")

    assert result["status"] == "ok"
    assert proxy_calls == ["https://api.tavily.com/usage"]
    assert captured["args"] == ()
    kwargs = captured["kwargs"]
    assert kwargs["proxy"] == "http://127.0.0.1:9"
    assert "transport" not in kwargs
    assert kwargs["timeout"] == 10.0
    assert kwargs["follow_redirects"] is False
    assert kwargs["trust_env"] is False
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == "https://api.tavily.com/usage"
    assert requests[0].headers["authorization"] == f"Bearer {key}"
    _dumped(result, key)
