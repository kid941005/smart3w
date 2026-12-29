"""本地免费额度计量与真实 provider 调用路径的离线集成测试（不访问网络、不使用真实 key）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

import mcp_server
import smart3w_provider_health as ph
import smart3w_quota_ledger as ql
import smart3w_search_providers as sp
from smart3w_fetch_utils import TTLCache
from smart3w_provider_health import ProviderHealthStore
from smart3w_query import parse_query

FIXED_NOW = datetime(2026, 12, 22, 8, 0, 45, tzinfo=timezone.utc)
SECRET = "unit-quota-secret-never-echo-0123456789"


@pytest.fixture(autouse=True)
def _isolated_provider_env(tmp_path, monkeypatch):
    for provider in sp.PROVIDERS.values():
        for name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(name, raising=False)
    for name in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
        "SMART3W_PROXY_URL",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "state" / "provider_config.json"))
    real_as_utc = ql._as_utc
    monkeypatch.setattr(ql, "_as_utc", lambda now=None: FIXED_NOW if now is None else real_as_utc(now))


def _items():
    state = ql.local_quota_state()
    assert state["readable"] is True, state["error"]
    return {item["key"]: item for item in state["items"]}


def _capture(monkeypatch, payload, status=200):
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return status, payload

    monkeypatch.setattr(sp, "_request_json", fake_request)
    return calls


def _yuanbao_payload():
    return {
        "Response": {
            "RequestId": "req-yb",
            "Pages": [
                {"title": "Yuanbao", "url": "https://example.com/y", "passage": "passage"},
                {"title": "Second", "url": "https://example.com/y2", "passage": "second"},
            ],
        }
    }


def _doubao_payload():
    return {
        "ResponseMetadata": {"RequestId": "req-db"},
        "Result": {
            "WebResults": [
                {"Title": "Doubao", "Url": "https://example.com/d", "Summary": "summary"},
            ]
        },
    }


def _anysearch_payload():
    return {
        "code": 0,
        "message": "success",
        "request_id": "req-as",
        "data": {
            "results": [
                {"title": "AnySearch", "url": "https://example.com/a", "snippet": "snippet"},
            ]
        },
    }


PROVIDER_CASES = [
    ("yuanbao", "SMART3W_YUANBAO_API_KEY", _yuanbao_payload, _yuanbao_payload(), 2, 2000),
    ("doubao", "SMART3W_DOUBAO_API_KEY", _doubao_payload, _doubao_payload(), 1, 500),
    ("anysearch", "SMART3W_ANYSEARCH_API_KEY", _anysearch_payload, _anysearch_payload(), 1, 2000),
]


@pytest.mark.parametrize("name, env_name, payload_factory, populated, row_count, limit", PROVIDER_CASES)
def test_successful_upstream_calls_are_counted_even_when_results_are_empty(
    monkeypatch, name, env_name, payload_factory, populated, row_count, limit
):
    monkeypatch.setenv(env_name, SECRET)
    # 第一次：HTTP 与业务结构均成功，但上游没有返回结果，仍然消耗一次调用。
    empty = payload_factory()
    if name == "yuanbao":
        empty["Response"]["Pages"] = []
    elif name == "doubao":
        empty["Result"]["WebResults"] = []
    else:
        empty["data"]["results"] = []
    calls = _capture(monkeypatch, empty)
    provider = sp.PROVIDERS[name]
    assert provider.search("rust", parse_query("rust"), 5, "en", "week", False) == []
    assert len(calls) == 1 and calls[0]["headers"]["Authorization"] == f"Bearer {SECRET}"
    items = _items()
    assert (items[name]["used"], items[name]["remaining"]) == (1, limit - 1)
    assert items[name]["last_used_at"] == FIXED_NOW.isoformat()
    # 第二次：正常返回结果，同一账本累加；其他桶不受影响。
    calls = _capture(monkeypatch, populated)
    rows = provider.search("rust", parse_query("rust"), 5, "en", "week", False)
    assert len(rows) == row_count and all(row.provider == name for row in rows)
    items = _items()
    assert (items[name]["used"], items[name]["remaining"]) == (2, limit - 2)
    for other_name, item in items.items():
        if other_name != name:
            assert item["used"] == 0 and item["remaining"] == item["limit"]
    ledger_path = ql.quota_ledger_path()
    raw = ledger_path.read_text(encoding="utf-8")
    assert SECRET not in raw
    saved = json.loads(raw)
    assert set(saved["buckets"]) == {name}
    assert saved["buckets"][name]["used"] == 2
    assert list(ledger_path.parent.glob("*.tmp")) == []


@pytest.mark.parametrize(
    "name, env_name, payload_factory, bad_payloads",
    [
        (
            "yuanbao",
            "SMART3W_YUANBAO_API_KEY",
            _yuanbao_payload,
            [
                {},
                {"Response": {}},
                {"Response": {"Pages": "not-a-list"}},
                {"Response": {"Error": {"Code": "LimitExceeded", "Message": "quota exceeded"}}},
                {"Response": {"Error": {"Code": "RequestLimitExceeded", "Message": "too fast"}}},
            ],
        ),
        (
            "doubao",
            "SMART3W_DOUBAO_API_KEY",
            _doubao_payload,
            [
                {},
                {"Result": {"WebResults": "not-a-list"}},
                {"ResponseMetadata": {"Error": {"CodeN": 10406, "Message": "quota exceeded"}}},
                {"ResponseMetadata": {"Error": {"CodeN": 700429, "Message": "too fast"}}},
            ],
        ),
        (
            "anysearch",
            "SMART3W_ANYSEARCH_API_KEY",
            _anysearch_payload,
            [
                {"code": 402, "message": "quota exceeded"},
                {"code": "rate_limit_exceeded", "message": "too fast"},
                {"code": 0, "data": {"results": "not-a-list"}},
                {"message": "missing code"},
            ],
        ),
    ],
)
def test_failed_or_malformed_responses_never_consume_local_quota(
    monkeypatch, name, env_name, payload_factory, bad_payloads
):
    monkeypatch.setenv(env_name, SECRET)
    provider = sp.PROVIDERS[name]
    for payload in bad_payloads:
        _capture(monkeypatch, payload)
        with pytest.raises(sp.ProviderError):
            provider.search("rust", parse_query("rust"), 5, "en", "week", False)
        assert _items()[name]["used"] == 0
        assert not ql.quota_ledger_path().exists()

    def raise_http_error(*args, **kwargs):
        raise sp.ProviderError("upstream failure", code="HTTP_503", retryable=True, status=503)

    monkeypatch.setattr(sp, "_request_json", raise_http_error)
    with pytest.raises(sp.ProviderError):
        provider.search("rust", parse_query("rust"), 5, "en", "week", False)
    assert _items()[name]["used"] == 0
    assert not ql.quota_ledger_path().exists()
    # 失败之后恢复成功，计数从 1 开始而不是带入失败次数。
    _capture(monkeypatch, payload_factory())
    assert provider.search("rust", parse_query("rust"), 5, "en", "week", False)
    assert _items()[name]["used"] == 1


@pytest.mark.parametrize(
    "name, env_name", [("yuanbao", "SMART3W_YUANBAO_API_KEY"), ("doubao", "SMART3W_DOUBAO_API_KEY")]
)
def test_missing_key_and_empty_query_are_rejected_before_counting(monkeypatch, name, env_name):
    provider = sp.PROVIDERS[name]
    with pytest.raises(sp.ProviderError) as missing:
        provider.search("rust", parse_query("rust"), 5, "", "", False)
    assert missing.value.code == "MISSING_KEY"
    monkeypatch.setenv(env_name, SECRET)
    calls = _capture(monkeypatch, {})
    with pytest.raises(sp.ProviderError) as invalid:
        provider.search("   ", parse_query("   "), 5, "", "", False)
    assert invalid.value.code == "INVALID_QUERY"
    assert calls == [] and _items()[name]["used"] == 0
    assert not ql.quota_ledger_path().exists()


def test_anysearch_empty_query_does_not_count_even_anonymously(monkeypatch):
    calls = _capture(monkeypatch, _anysearch_payload())
    with pytest.raises(sp.ProviderError) as invalid:
        sp.PROVIDERS["anysearch"].search("   ", parse_query("   "), 5, "", "", False)
    assert invalid.value.code == "INVALID_QUERY"
    assert calls == [] and _items()["anysearch"]["used"] == 0


def test_anysearch_anonymous_and_authenticated_calls_share_one_daily_bucket(monkeypatch):
    calls = _capture(monkeypatch, _anysearch_payload())
    provider = sp.PROVIDERS["anysearch"]
    rows = provider.search("anonymous query", parse_query("anonymous query"), 5, "", "", False)
    assert len(rows) == 1 and rows[0].access_mode == "anonymous"
    assert "Authorization" not in calls[0]["headers"]
    assert _items()["anysearch"]["used"] == 1
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEY", SECRET)
    rows = provider.search("keyed query", parse_query("keyed query"), 5, "", "", False)
    assert len(rows) == 1 and rows[0].access_mode == "authenticated"
    assert calls[-1]["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert _items()["anysearch"]["used"] == 2
    # 显式匿名档即使已有 key 也共用同一配额桶，且不发送凭据。
    rows = provider.search("prefer keyless", parse_query("prefer keyless"), 5, "", "", False, prefer_keyless=True)
    assert len(rows) == 1 and rows[0].access_mode == "anonymous"
    assert "Authorization" not in calls[-1]["headers"]
    assert _items()["anysearch"]["used"] == 3
    raw = ql.quota_ledger_path().read_text(encoding="utf-8")
    assert SECRET not in raw and "anonymous" not in raw


def test_multi_key_retry_counts_only_the_successful_upstream_call(monkeypatch):
    monkeypatch.setenv("ANYSEARCH_API_KEYS", "bad-key-unit, good-key-unit")
    authorizations = []

    def fake_request(method, url, **kwargs):
        auth = kwargs["headers"].get("Authorization", "")
        authorizations.append(auth)
        if auth == "Bearer bad-key-unit":
            return 200, {"code": "invalid_api_key", "message": "bad key", "request_id": "req-1"}
        return 200, _anysearch_payload()

    monkeypatch.setattr(sp, "_request_json", fake_request)
    health = ProviderHealthStore()
    rows = sp.search_external("anysearch", "rust", parse_query("rust"), 5, "en", "", False, health=health)
    assert len(rows) == 1 and rows[0]["provider"] == "anysearch" and rows[0]["access_mode"] == "authenticated"
    assert authorizations == ["Bearer bad-key-unit", "Bearer good-key-unit"]
    assert _items()["anysearch"]["used"] == 1
    raw = ql.quota_ledger_path().read_text(encoding="utf-8")
    assert "bad-key-unit" not in raw and "good-key-unit" not in raw


def test_multi_key_total_failure_counts_nothing(monkeypatch):
    monkeypatch.setenv("ANYSEARCH_API_KEYS", "bad-key-one, bad-key-two")
    authorizations = []

    def fake_request(method, url, **kwargs):
        authorizations.append(kwargs["headers"].get("Authorization", ""))
        return 200, {"code": "invalid_api_key", "message": "bad key", "request_id": "req-1"}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    health = ProviderHealthStore()
    with pytest.raises(sp.ProviderError):
        sp.search_external("anysearch", "rust", parse_query("rust"), 5, "en", "", False, health=health)
    assert authorizations == ["Bearer bad-key-one", "Bearer bad-key-two"]
    assert _items()["anysearch"]["used"] == 0
    assert not ql.quota_ledger_path().exists()


def test_connection_probes_using_real_provider_search_are_counted_once_each(monkeypatch):
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEY", SECRET)
    calls = _capture(monkeypatch, _anysearch_payload())
    health = ProviderHealthStore()
    authenticated = sp.test_provider_connection("anysearch", health=health)
    assert authenticated["success"] is True and authenticated["access_mode"] == "authenticated"
    assert _items()["anysearch"]["used"] == 1
    anonymous = sp.test_provider_connection("anysearch", sp.anonymous_fingerprint("anysearch"), health=health)
    assert anonymous["success"] is True and anonymous["access_mode"] == "anonymous"
    assert "Authorization" not in calls[-1]["headers"]
    assert _items()["anysearch"]["used"] == 2
    # 失败的连通性测试不计入（真实成功的上游搜索才消耗额度）。
    monkeypatch.setattr(sp, "_request_json", lambda *a, **k: (200, {"code": 403, "message": "forbidden"}))
    failed = sp.test_provider_connection("anysearch", health=health)
    assert failed["success"] is False
    assert _items()["anysearch"]["used"] == 2


def test_connection_probes_for_yuanbao_and_doubao_count_when_successful(monkeypatch):
    health = ProviderHealthStore()
    for name, env_name, payload, bad_payload in (
        (
            "yuanbao",
            "SMART3W_YUANBAO_API_KEY",
            _yuanbao_payload(),
            {"Response": {"Error": {"Code": "LimitExceeded", "Message": "quota exceeded"}}},
        ),
        (
            "doubao",
            "SMART3W_DOUBAO_API_KEY",
            _doubao_payload(),
            {"ResponseMetadata": {"Error": {"CodeN": 10406, "Message": "quota exceeded"}}},
        ),
    ):
        monkeypatch.setenv(env_name, SECRET)
        _capture(monkeypatch, payload)
        result = sp.test_provider_connection(name, health=health)
        assert result["success"] is True, result
        assert _items()[name]["used"] == 1
        # 未知指纹直接拒绝（不消耗）；指定真实 key 的测试遇上游配额错误失败且不增加用量。
        with pytest.raises(sp.ProviderError) as not_found:
            sp.test_provider_connection(name, "0123456789abcdef", health=health)
        assert not_found.value.code == "KEY_NOT_FOUND"
        assert _items()[name]["used"] == 1
        _capture(monkeypatch, bad_payload)
        failed = sp.test_provider_connection(name, sp.key_fingerprint(name, SECRET), health=health)
        assert failed["success"] is False and failed["category"] == "quota"
        assert _items()[name]["used"] == 1


@pytest.mark.parametrize(
    "name, env_name, payload",
    [
        ("yuanbao", "SMART3W_YUANBAO_API_KEY", _yuanbao_payload()),
        ("doubao", "SMART3W_DOUBAO_API_KEY", _doubao_payload()),
        ("anysearch", "SMART3W_ANYSEARCH_API_KEY", _anysearch_payload()),
    ],
)
def test_ledger_write_failure_never_breaks_successful_search(monkeypatch, caplog, name, env_name, payload):
    monkeypatch.setenv(env_name, SECRET)
    _capture(monkeypatch, payload)

    def boom(_data):
        raise PermissionError("simulated read-only ledger mount")

    monkeypatch.setattr(ql, "_write_ledger", boom)
    with caplog.at_level("WARNING"):
        rows = sp.PROVIDERS[name].search("rust", parse_query("rust"), 5, "en", "", False)
    assert rows and rows[0].provider == name
    assert "不影响搜索" in caplog.text
    assert not ql.quota_ledger_path().exists()


def test_unexpected_ledger_exception_never_breaks_search(monkeypatch, caplog):
    monkeypatch.setenv("SMART3W_YUANBAO_API_KEY", SECRET)
    _capture(monkeypatch, _yuanbao_payload())

    def boom():
        raise RuntimeError("simulated bug")

    monkeypatch.setattr(ql, "_read_ledger", boom)
    with caplog.at_level("WARNING"):
        rows = sp.PROVIDERS["yuanbao"].search("rust", parse_query("rust"), 5, "en", "", False)
    assert len(rows) == 2
    assert "不影响搜索" in caplog.text and "RuntimeError" in caplog.text


def test_other_providers_are_not_in_local_free_buckets(monkeypatch):
    # 额度桶只覆盖用户指定有免费规则的三家；其他 provider 成功调用不会错误占用这些桶。
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    monkeypatch.setenv("TAVILY_API_KEY", SECRET)
    monkeypatch.setenv("EXA_API_KEY", SECRET)
    monkeypatch.setenv("FIRECRAWL_API_KEY", SECRET)
    monkeypatch.setenv("BRAVE_API_KEY", SECRET)
    payloads = {
        "deepseek": {"results": [{"title": "D", "url": "https://example.com/ds", "snippet": "s"}]},
        "tavily": {"results": [{"title": "T", "url": "https://example.com/tv", "content": "s"}]},
        "exa": {"results": [{"title": "E", "url": "https://example.com/ex", "text": "s"}]},
        "firecrawl": {
            "success": True,
            "data": {"web": [{"title": "F", "url": "https://example.com/fc", "description": "s"}]},
        },
        "brave": {"web": {"results": [{"title": "B", "url": "https://example.com/br", "description": "s"}]}},
    }
    for name, payload in payloads.items():
        _capture(monkeypatch, payload)
        rows = sp.PROVIDERS[name].search("rust", parse_query("rust"), 5, "", "", False)
        assert len(rows) == 1, name
    for name, item in _items().items():
        assert item["used"] == 0 and item["remaining"] == item["limit"], name
    assert not ql.quota_ledger_path().exists()


def test_mcp_search_cache_hits_do_not_double_count_quota(monkeypatch, tmp_path):
    monkeypatch.setenv("SMART3W_YUANBAO_API_KEY", SECRET)
    monkeypatch.setenv("SMART3W_PROVIDER_HEALTH_FILE", str(tmp_path / "health.json"))
    ph.reset_provider_health()
    calls = _capture(monkeypatch, _yuanbao_payload())
    monkeypatch.setattr(mcp_server, "SEARCH_CACHE", TTLCache(ttl=300, max_size=64))
    try:
        first = mcp_server.smart3w_search("quota cache probe", count=3, provider="yuanbao", fallback="")
        assert first["success"] is True, first
        assert first["provider"] == "yuanbao" and first["result_count"] == 2
        assert not first.get("cached")
        assert len(calls) == 1
        assert _items()["yuanbao"]["used"] == 1
        second = mcp_server.smart3w_search("quota cache probe", count=3, provider="yuanbao", fallback="")
        assert second["success"] is True and second["cached"] is True
        assert len(calls) == 1, "缓存命中不应再次调用上游"
        assert _items()["yuanbao"]["used"] == 1, "缓存命中不应再次计费"
        # 不同 count 是不同缓存键，会真正再调用一次并计一次。
        third = mcp_server.smart3w_search("quota cache probe", count=4, provider="yuanbao", fallback="")
        assert third["success"] is True and not third.get("cached")
        assert len(calls) == 2 and _items()["yuanbao"]["used"] == 2
    finally:
        ph.reset_provider_health()
