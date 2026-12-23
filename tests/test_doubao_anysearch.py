"""豆包（火山联网搜索）与 AnySearch provider 的离线回归测试。"""

import json

import pytest

import smart3w_search_providers as sp
from smart3w_provider_config import (
    EXTERNAL_PROVIDER_ORDER,
    PROVIDER_ALIASES,
    PROVIDER_NAMES,
    canonical_provider,
)
from smart3w_provider_health import classify_provider_error
from smart3w_query import parse_query

DOUBAO_KEY_ENVS = (
    "SMART3W_DOUBAO_API_KEY",
    "DOUBAO_API_KEY",
    "DOUBAO_SEARCH_API_KEY",
    "VOLCENGINE_SEARCH_API_KEY",
    "VOLCENGINE_API_KEY",
)
DOUBAO_MULTI_KEY_ENVS = (
    "SMART3W_DOUBAO_API_KEYS",
    "DOUBAO_API_KEYS",
    "DOUBAO_SEARCH_API_KEYS",
    "VOLCENGINE_SEARCH_API_KEYS",
    "VOLCENGINE_API_KEYS",
)
ANYSEARCH_KEY_ENVS = (
    "SMART3W_ANYSEARCH_API_KEY",
    "ANYSEARCH_API_KEY",
    "ANY_SEARCH_API_KEY",
    "ANYSEARCH_SEARCH_API_KEY",
)
ANYSEARCH_MULTI_KEY_ENVS = (
    "SMART3W_ANYSEARCH_API_KEYS",
    "ANYSEARCH_API_KEYS",
    "ANY_SEARCH_API_KEYS",
    "ANYSEARCH_SEARCH_API_KEYS",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    """清掉本机可能存在的 provider key / 代理变量，并使用独立的空配置文件。"""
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
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))


def _capture(monkeypatch, payload, status=200):
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return status, payload

    monkeypatch.setattr(sp, "_request_json", fake_request)
    return captured


def _doubao_payload(results):
    return {"ResponseMetadata": {"RequestId": "req-db"}, "Result": {"WebResults": results}}


def _anysearch_payload(results):
    return {
        "code": 0,
        "message": "success",
        "request_id": "req-any-1",
        "data": {
            "results": results,
            "metadata": {"total_results": len(results), "search_time_ms": 12},
        },
    }


def test_doubao_request_contract_and_mapping(monkeypatch):
    secret = "db-secret"
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", secret)
    captured = _capture(
        monkeypatch,
        _doubao_payload(
            [
                {
                    "Title": "Rust Async",
                    "Url": "https://example.com/rust",
                    "Summary": "<em>Summary body</em> about rust",
                    "Snippet": "short snippet",
                    "PublishTime": "2024-01-02 03:04:05",
                    "SiteName": "Example",
                    "Score": 0.9,
                },
                {
                    "Title": "Fallback only",
                    "Url": "https://example.com/fallback",
                    "Snippet": "only snippet text",
                    "PublishTime": "1970-01-01 08:00:00",
                },
                {"Title": "No URL", "Summary": "ignored"},
                "not-a-dict",
            ]
        ),
    )
    rows = sp.PROVIDERS["doubao"].search("rust", parse_query("rust"), 5, "en", "", False)

    assert captured["method"] == "POST"
    assert captured["url"] == sp.DOUBAO_SEARCH_URL == "https://open.feedcoopapi.com/search_api/web_search"
    assert captured["headers"] == {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }
    assert captured["timeout"] == sp.DEFAULT_PROVIDER_TIMEOUT == 20
    body = captured["json_body"]
    assert body == {
        "Query": "rust",
        "SearchType": "web",
        "Count": 5,
        "Filter": {"NeedUrl": True},
    }
    assert "language" not in body and "Language" not in body
    assert "TimeRange" not in body
    assert len(rows) == 2
    first = rows[0]
    assert first.provider == "doubao" and first.provider_rank == 0
    assert first.title == "Rust Async"
    assert first.summary == "Summary body about rust"
    assert first.content == "Summary body about rust"
    assert first.snippet == "short snippet"
    assert first.published_at.startswith("2024-01-02")
    assert first.published_at_source == "doubao"
    assert first.site_name == "Example"
    assert first.score == 0.0 and first.authority is None
    second = rows[1]
    assert second.provider_rank == 1
    assert second.title == "Fallback only"
    assert second.summary == "only snippet text"
    assert second.content == "only snippet text"
    assert second.snippet == "only snippet text"
    assert second.published_at == "" and second.published_at_source == ""


def test_doubao_query_operators_filters_and_date_range(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    captured = _capture(monkeypatch, _doubao_payload([]))
    parsed = parse_query(
        "site:example.com -site:evil.com lang:en rust after:2024-01-01 before:2024-02-01"
    )
    rows = sp.PROVIDERS["doubao"].search(parsed.raw, parsed, 500, "en", "week", True)
    assert rows == []
    body = captured["json_body"]
    assert body["Query"] == "rust"
    assert body["Count"] == 50
    assert body["Filter"] == {
        "NeedUrl": True,
        "Sites": "example.com",
        "BlockHosts": "evil.com",
        "NeedContent": True,
    }
    assert body["TimeRange"] == "2024-01-01..2024-02-01"
    assert set(body) == {"Query", "SearchType", "Count", "Filter", "TimeRange"}


def test_doubao_exclude_sites_only_and_need_content_off(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    captured = _capture(monkeypatch, _doubao_payload([]))
    parsed = parse_query("rust -site:evil.com")
    sp.PROVIDERS["doubao"].search(parsed.raw, parsed, 3, "", "week", False)
    body = captured["json_body"]
    assert body["Filter"] == {"NeedUrl": True, "BlockHosts": "evil.com"}
    assert body["Count"] == 3
    assert body["TimeRange"] == "OneWeek"


@pytest.mark.parametrize(
    "time_range, expected",
    [
        ("day", "OneDay"),
        ("week", "OneWeek"),
        ("month", "OneMonth"),
        ("year", "OneYear"),
        ("", None),
        ("bogus", None),
    ],
)
def test_doubao_time_range_mapping(monkeypatch, time_range, expected):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    captured = _capture(monkeypatch, _doubao_payload([]))
    sp.PROVIDERS["doubao"].search("q", parse_query("q"), 10, "zh-CN", time_range, False)
    body = captured["json_body"]
    if expected is None:
        assert "TimeRange" not in body
    else:
        assert body["TimeRange"] == expected
    assert "language" not in body and "Language" not in body


@pytest.mark.parametrize("count, expected", [(0, 1), (-5, 1), (7, 7), (50, 50), (200, 50)])
def test_doubao_count_is_clamped(monkeypatch, count, expected):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    captured = _capture(monkeypatch, _doubao_payload([]))
    sp.PROVIDERS["doubao"].search("q", parse_query("q"), count, "", "", False)
    assert captured["json_body"]["Count"] == expected


def test_doubao_query_is_clipped_to_100_chars(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    captured = _capture(monkeypatch, _doubao_payload([]))
    sp.PROVIDERS["doubao"].search("x" * 150, parse_query("x" * 150), 5, "", "", False)
    assert captured["json_body"]["Query"] == "x" * 100
    assert len(captured["json_body"]["Query"]) == 100


def test_doubao_results_are_truncated_to_requested_count(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    items = [
        {"Title": f"T{i}", "Url": f"https://example.com/{i}", "Summary": f"S{i}"}
        for i in range(6)
    ]
    _capture(monkeypatch, _doubao_payload(items))
    rows = sp.PROVIDERS["doubao"].search("q", parse_query("q"), 2, "", "", False)
    assert [row.url for row in rows] == ["https://example.com/0", "https://example.com/1"]
    assert [row.provider_rank for row in rows] == [0, 1]


def test_doubao_missing_key_and_empty_query(monkeypatch):
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False)
    assert excinfo.value.code == "MISSING_KEY"
    assert excinfo.value.retryable is False
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["doubao"].search("   ", parse_query("   "), 5, "", "", False)
    assert excinfo.value.code == "INVALID_QUERY"
    assert excinfo.value.retryable is False


@pytest.mark.parametrize(
    "code_n, status, category, retryable",
    [
        (10401, 403, "auth", False),
        (10403, 403, "auth", False),
        (10409, 403, "auth", False),
        (10406, 402, "quota", False),
        (10408, 402, "quota", False),
        (10410, 402, "quota", False),
        (10412, 402, "quota", False),
        (700429, 429, "rate_limit", True),
        (99999, 502, "server_error", True),
    ],
)
def test_doubao_embedded_error_classification(monkeypatch, code_n, status, category, retryable):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    monkeypatch.setattr(
        sp,
        "_request_json",
        lambda *args, **kwargs: (
            200,
            {
                "ResponseMetadata": {
                    "Error": {"CodeN": code_n, "Code": f"Err{code_n}", "Message": "upstream detail"}
                }
            },
        ),
    )
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert error.status == status
    assert error.category == category
    assert error.retryable is retryable
    assert error.code == f"HTTP_{status}"
    assert error.provider_code == str(code_n)
    assert error.provider_message == "upstream detail"
    assert classify_provider_error(error) == category


def test_doubao_error_code_string_forms(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    cases = [
        ({"CodeN": "10401", "Code": "Unauthorized", "Message": "m"}, 403, "auth"),
        ({"CodeN": 0, "Code": "700429", "Message": "m"}, 429, "rate_limit"),
        ({"Code": "10406", "Message": "m"}, 402, "quota"),
    ]
    for error_body, status, category in cases:
        monkeypatch.setattr(
            sp,
            "_request_json",
            lambda *args, _error=error_body, **kwargs: (
                200,
                {"ResponseMetadata": {"Error": _error}},
            ),
        )
        with pytest.raises(sp.ProviderError) as excinfo:
            sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False)
        assert excinfo.value.status == status
        assert excinfo.value.category == category
        assert classify_provider_error(excinfo.value) == category


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"ResponseMetadata": {}},
        {"Result": {"WebResults": "bad"}},
        [],
    ],
)
def test_doubao_invalid_payload(monkeypatch, payload):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    monkeypatch.setattr(sp, "_request_json", lambda *args, **kwargs: (200, payload))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False)
    assert excinfo.value.code == "INVALID_RESPONSE"


def test_doubao_empty_results(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    for payload in ({"Result": {}}, {"Result": {"WebResults": []}}):
        monkeypatch.setattr(sp, "_request_json", lambda *args, _p=payload, **kwargs: (200, _p))
        assert sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False) == []

class _FakeStreamResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.headers = {}
        self._body = json.dumps(payload).encode("utf-8")

    def iter_bytes(self):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_doubao_real_request_json_path_with_mocked_httpx(monkeypatch):
    secret = "db-http-key"
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", secret)
    monkeypatch.setenv("SMART3W_PROXY_URL", "http://127.0.0.1:7890")
    calls = {}
    payload = _doubao_payload([{"Title": "T", "Url": "https://example.com/a", "Summary": "S"}])

    class FakeClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, method, url, **kwargs):
            calls.update({"method": method, "url": url, **kwargs})
            return _FakeStreamResponse(200, payload)

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)
    rows = sp.PROVIDERS["doubao"].search("q", parse_query("q"), 3, "", "", False)

    assert len(rows) == 1 and rows[0].summary == "S"
    assert calls["client"] == {
        "timeout": sp.DEFAULT_PROVIDER_TIMEOUT,
        "follow_redirects": False,
        "trust_env": False,
        "proxy": "http://127.0.0.1:7890",
    }
    assert calls["method"] == "POST"
    assert calls["url"] == sp.DOUBAO_SEARCH_URL
    assert calls["headers"]["Authorization"] == f"Bearer {secret}"
    assert calls["json"] == {
        "Query": "q",
        "SearchType": "web",
        "Count": 3,
        "Filter": {"NeedUrl": True},
    }


def test_doubao_http_error_through_mocked_httpx(monkeypatch):
    monkeypatch.setenv("DOUBAO_API_KEY", "db-key")
    payload = {"ResponseMetadata": {"Error": {"CodeN": 10401, "Message": "auth failed"}}}

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, method, url, **kwargs):
            return _FakeStreamResponse(500, payload)

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["doubao"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert error.status == 500
    assert error.code == "HTTP_500"
    assert error.retryable is True
    assert classify_provider_error(error) == "server_error"


def test_anysearch_request_contract_and_mapping(monkeypatch):
    secret = "as-secret"
    monkeypatch.setenv("ANYSEARCH_API_KEY", secret)
    captured = _capture(
        monkeypatch,
        _anysearch_payload(
            [
                {"title": "Title One", "url": "https://example.com/1", "snippet": "Snippet <b>one</b>"},
                {"title": "", "url": "https://example.com/2", "snippet": ""},
                {"title": "Missing URL", "snippet": "ignored"},
                "not-a-dict",
            ]
        ),
    )
    rows = sp.PROVIDERS["anysearch"].search("rust", parse_query("rust"), 5, "en", "week", True)

    assert captured["method"] == "POST"
    assert captured["url"] == sp.ANYSEARCH_SEARCH_URL == "https://api.anysearch.com/v1/search"
    assert captured["headers"] == {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }
    assert captured["timeout"] == sp.DEFAULT_PROVIDER_TIMEOUT == 20
    assert captured["json_body"] == {"query": "rust", "max_results": 5}
    assert len(rows) == 2
    first = rows[0]
    assert first.provider == "anysearch" and first.provider_rank == 0
    assert first.title == "Title One"
    assert first.snippet == "Snippet <b>one</b>"
    assert first.summary == "Snippet <b>one</b>"
    assert first.content == ""
    assert first.score == 0.0
    assert first.authority is None
    assert first.published_at == "" and first.published_at_source == ""
    item = first.to_dict()
    assert item["provider"] == "anysearch" and item["provider_rank"] == 0
    assert item["snippet"] == "Snippet <b>one</b>"
    assert "content" not in item
    assert "authority" not in item
    assert item["score"] == 0.0
    second = rows[1]
    assert second.provider_rank == 1
    assert second.title == "https://example.com/2"
    assert second.snippet == "" and second.summary == "" and second.content == ""


def test_anysearch_query_operators_and_count_clamp(monkeypatch):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    captured = _capture(monkeypatch, _anysearch_payload([]))
    parsed = parse_query(
        'site:example.com -site:evil.com lang:en "rust async" after:2024-01-01 -spam'
    )
    rows = sp.PROVIDERS["anysearch"].search(parsed.raw, parsed, 100, "en", "week", True)
    assert rows == []
    assert captured["json_body"] == {"query": '"rust async"', "max_results": 10}
    assert "language" not in captured["json_body"]
    assert "time_range" not in captured["json_body"]
    assert "tag" not in captured["json_body"]


@pytest.mark.parametrize("count, expected", [(0, 1), (-5, 1), (3, 3), (10, 10), (100, 10)])
def test_anysearch_count_is_clamped(monkeypatch, count, expected):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    captured = _capture(monkeypatch, _anysearch_payload([]))
    sp.PROVIDERS["anysearch"].search("q", parse_query("q"), count, "", "", False)
    assert captured["json_body"]["max_results"] == expected


def test_anysearch_missing_key_and_empty_query(monkeypatch):
    # AnySearch 支持匿名免 Key 档：无密钥时仍可调用，且不携带 Authorization。
    captured = _capture(monkeypatch, _anysearch_payload([]))
    rows = sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    assert rows == []
    assert "Authorization" not in captured["headers"]
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("   ", parse_query("   "), 5, "", "", False)
    assert excinfo.value.code == "INVALID_QUERY"
    assert excinfo.value.retryable is False


@pytest.mark.parametrize(
    "code, status, category, retryable",
    [
        (401, 403, "auth", False),
        ("invalid_api_key", 403, "auth", False),
        (402, 402, "quota", False),
        ("quota_exceeded", 402, "quota", False),
        (429, 429, "rate_limit", True),
        ("rate_limit_exceeded", 429, "rate_limit", True),
        (500, 502, "server_error", True),
        ("SERVICE_UNAVAILABLE", 502, "server_error", True),
    ],
)
def test_anysearch_business_error_classification(monkeypatch, code, status, category, retryable):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    monkeypatch.setattr(
        sp,
        "_request_json",
        lambda *args, **kwargs: (
            200,
            {
                "code": code,
                "message": "upstream rejected request",
                "request_id": "req-any-err-1",
                "data": {},
            },
        ),
    )
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert error.status == status
    assert error.category == category
    assert error.retryable is retryable
    assert error.code == f"HTTP_{status}"
    assert error.provider_code == str(code).lower()
    assert error.provider_message == "upstream rejected request"
    assert "upstream rejected request" in str(error)
    assert "request_id=req-any-err-1" in str(error)
    assert error.request_id == "req-any-err-1"
    assert classify_provider_error(error) == category


def test_anysearch_error_message_redacts_key_and_keeps_request_id(monkeypatch):
    secret = "as-" + "very-secret-key-123"
    monkeypatch.setenv("ANYSEARCH_API_KEY", secret)
    message = f"bad key {secret}; Authorization: " + "Bearer " + secret
    monkeypatch.setattr(
        sp,
        "_request_json",
        lambda *args, **kwargs: (
            200,
            {
                "code": "invalid_api_key",
                "message": message,
                "request_id": "req-abc_123",
            },
        ),
    )
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert secret not in str(error)
    assert secret not in error.provider_message
    assert "***" in error.provider_message
    assert "request_id=req-abc_123" in str(error)
    assert error.request_id == "req-abc_123"
    assert error.status == 403
    assert classify_provider_error(error) == "auth"


@pytest.mark.parametrize(
    "payload",
    [
        {"message": "missing code"},
        {"code": 12345, "message": "unknown failure"},
        {"code": None},
        {"code": -1, "message": "negative"},
    ],
)
def test_anysearch_nonzero_or_missing_code_is_error(monkeypatch, payload):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    monkeypatch.setattr(sp, "_request_json", lambda *args, **kwargs: (200, payload))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert error.status == 502
    assert error.category == "server_error"
    assert error.retryable is True
    assert classify_provider_error(error) == "server_error"


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 0},
        {"code": 0, "data": {"results": []}},
        {"code": "0", "data": {"results": None}},
    ],
)
def test_anysearch_empty_results(monkeypatch, payload):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    monkeypatch.setattr(sp, "_request_json", lambda *args, **kwargs: (200, payload))
    assert sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False) == []


@pytest.mark.parametrize("payload", [[], {"code": 0, "data": {"results": "bad"}}])
def test_anysearch_invalid_payload(monkeypatch, payload):
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as-key")
    monkeypatch.setattr(sp, "_request_json", lambda *args, **kwargs: (200, payload))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    assert excinfo.value.code == "INVALID_RESPONSE"


def test_anysearch_http_error_through_mocked_httpx(monkeypatch):
    secret = "as-http-key"
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEY", secret)
    calls = {}

    class FakeClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, method, url, **kwargs):
            calls.update({"method": method, "url": url, **kwargs})
            return _FakeStreamResponse(
                401,
                {"code": 401, "message": "unauthorized", "request_id": "req-http"},
            )

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["anysearch"].search("q", parse_query("q"), 5, "", "", False)
    error = excinfo.value
    assert error.status == 401
    assert error.code == "HTTP_401"
    assert classify_provider_error(error) == "auth"
    assert calls["client"]["timeout"] == sp.DEFAULT_PROVIDER_TIMEOUT
    assert calls["client"]["follow_redirects"] is False
    assert calls["client"]["trust_env"] is False
    assert calls["method"] == "POST"
    assert calls["url"] == sp.ANYSEARCH_SEARCH_URL
    assert calls["headers"]["Authorization"] == f"Bearer {secret}"
    assert calls["json"] == {"query": "q", "max_results": 5}


@pytest.mark.parametrize("env_name", DOUBAO_KEY_ENVS)
def test_doubao_single_key_env_aliases(monkeypatch, env_name):
    provider = sp.PROVIDERS["doubao"]
    assert provider.key_envs == DOUBAO_KEY_ENVS
    value = f"key-from-{env_name}"
    monkeypatch.setenv(env_name, value)
    assert provider.api_key() == value
    assert provider.available() is True
    assert provider.api_keys() == [value]


@pytest.mark.parametrize("env_name", DOUBAO_MULTI_KEY_ENVS)
def test_doubao_multi_key_env_aliases(monkeypatch, env_name):
    provider = sp.PROVIDERS["doubao"]
    assert provider.multi_key_envs == DOUBAO_MULTI_KEY_ENVS
    monkeypatch.setenv(env_name, "k1, k2; k3" + chr(10) + "k1")
    assert provider.api_keys() == ["k1", "k2", "k3"]
    assert provider.api_key() == "k1"


def test_doubao_multi_keys_priority_and_dedupe(monkeypatch):
    provider = sp.PROVIDERS["doubao"]
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEYS", "m1, shared")
    monkeypatch.setenv("DOUBAO_API_KEYS", "m2")
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", "shared")
    monkeypatch.setenv("DOUBAO_API_KEY", "s2")
    monkeypatch.setenv("VOLCENGINE_API_KEY", "s5")
    assert provider.api_keys() == ["m1", "shared", "m2", "s2", "s5"]
    assert provider.api_key() == "m1"


@pytest.mark.parametrize("env_name", ANYSEARCH_KEY_ENVS)
def test_anysearch_single_key_env_aliases(monkeypatch, env_name):
    provider = sp.PROVIDERS["anysearch"]
    assert provider.key_envs == ANYSEARCH_KEY_ENVS
    value = f"key-from-{env_name}"
    monkeypatch.setenv(env_name, value)
    assert provider.api_key() == value
    assert provider.available() is True
    assert provider.api_keys() == [value]


@pytest.mark.parametrize("env_name", ANYSEARCH_MULTI_KEY_ENVS)
def test_anysearch_multi_key_env_aliases(monkeypatch, env_name):
    provider = sp.PROVIDERS["anysearch"]
    assert provider.multi_key_envs == ANYSEARCH_MULTI_KEY_ENVS
    monkeypatch.setenv(env_name, "k1, k2; k3" + chr(10) + "k1")
    assert provider.api_keys() == ["k1", "k2", "k3"]
    assert provider.api_key() == "k1"


def test_anysearch_multi_keys_priority_and_dedupe(monkeypatch):
    provider = sp.PROVIDERS["anysearch"]
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEYS", "am1, shared")
    monkeypatch.setenv("ANYSEARCH_API_KEYS", "am2")
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEY", "shared")
    monkeypatch.setenv("ANYSEARCH_API_KEY", "as2")
    monkeypatch.setenv("ANYSEARCH_SEARCH_API_KEY", "as4")
    assert provider.api_keys() == ["am1", "shared", "am2", "as2", "as4"]
    assert provider.api_key() == "am1"


def test_registry_order_aliases_and_provider_metadata():
    assert sp.provider_names() == [
        "searxng",
        "deepseek",
        "tavily",
        "brave",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
    ]
    assert sp.EXTERNAL_PROVIDER_ORDER == (
        "deepseek",
        "tavily",
        "brave",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
    )
    assert sp.PROVIDER_NAMES == ("searxng", *sp.EXTERNAL_PROVIDER_ORDER)
    assert EXTERNAL_PROVIDER_ORDER == sp.EXTERNAL_PROVIDER_ORDER
    assert PROVIDER_NAMES == sp.PROVIDER_NAMES
    assert EXTERNAL_PROVIDER_ORDER.index("doubao") == EXTERNAL_PROVIDER_ORDER.index("yuanbao") + 1
    assert EXTERNAL_PROVIDER_ORDER.index("anysearch") == EXTERNAL_PROVIDER_ORDER.index("doubao") + 1
    assert isinstance(sp.PROVIDERS["doubao"], sp.DoubaoProvider)
    assert isinstance(sp.PROVIDERS["anysearch"], sp.AnySearchProvider)
    assert sp.PROVIDERS["doubao"].name == "doubao"
    assert sp.PROVIDERS["anysearch"].name == "anysearch"
    assert sp.PROVIDERS["doubao"].base_url == sp.DOUBAO_SEARCH_URL
    assert sp.PROVIDERS["anysearch"].base_url == sp.ANYSEARCH_SEARCH_URL
    aliases = {
        "doubao-search": "doubao",
        "volcengine": "doubao",
        "volcengine-search": "doubao",
        "volcengine-doubao": "doubao",
        "any-search": "anysearch",
        "any_search": "anysearch",
    }
    for alias, canonical in aliases.items():
        assert PROVIDER_ALIASES[alias] == canonical
        assert canonical_provider(alias) == canonical
        assert canonical_provider(f" {alias.upper()} ") == canonical
    assert canonical_provider("doubao") == "doubao"
    assert canonical_provider("anysearch") == "anysearch"


def test_provider_status_lists_new_providers():
    status = {item["name"]: item for item in sp.provider_status()}
    assert list(status)[-2:] == ["doubao", "anysearch"]
    assert status["doubao"]["base_url"] == sp.DOUBAO_SEARCH_URL
    assert status["doubao"]["key_env"] == list(DOUBAO_KEY_ENVS)
    assert status["doubao"]["multi_key_env"] == list(DOUBAO_MULTI_KEY_ENVS)
    assert status["anysearch"]["base_url"] == sp.ANYSEARCH_SEARCH_URL
    assert status["anysearch"]["key_env"] == list(ANYSEARCH_KEY_ENVS)
    assert status["anysearch"]["multi_key_env"] == list(ANYSEARCH_MULTI_KEY_ENVS)


def _set_all_external_keys(monkeypatch):
    for name in sp.EXTERNAL_PROVIDER_ORDER:
        monkeypatch.setenv(sp.PROVIDERS[name].key_envs[0], f"key-{name}")


def test_auto_chain_includes_new_providers(monkeypatch):
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("auto", "", parse_query("q"))
    assert chain == [
        "deepseek",
        "tavily",
        "brave",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
        "searxng",
    ]
    assert skipped == []


def test_auto_chain_with_filters_keeps_new_providers_before_searxng(monkeypatch):
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("auto", "", parse_query("site:example.com q"))
    assert chain == [*sp.EXTERNAL_PROVIDER_ORDER, "searxng"]
    assert skipped == []


def test_auto_chain_need_content_includes_new_providers(monkeypatch):
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("auto", "", parse_query("q"), need_content=True)
    assert chain == [
        "deepseek",
        "tavily",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
        "searxng",
        "brave",
    ]
    assert skipped == []


def test_auto_chain_skips_unconfigured_key_only_new_providers(monkeypatch):
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", "only-doubao")
    chain, skipped = sp.resolve_chain("auto", "", parse_query("q"))
    # 免 Key 可用来源（Tavily/Exa/Firecrawl/AnySearch）无密钥也会进入 auto 链，
    # 只有必须认证的 DeepSeek/Brave/元宝/豆包会被跳过。
    assert chain == ["tavily", "exa", "firecrawl", "doubao", "anysearch", "searxng"]
    assert {"provider": "anysearch", "reason": "未配置 API key"} not in skipped
    assert {"provider": "deepseek", "reason": "未配置 API key"} in skipped
    assert {"provider": "brave", "reason": "未配置 API key"} in skipped
    assert {"provider": "yuanbao", "reason": "未配置 API key"} in skipped
    assert {"provider": "doubao", "reason": "未配置 API key"} not in skipped


def test_free_chain_includes_new_providers(monkeypatch):
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("free", "", parse_query("q"))
    assert chain == [
        "searxng",
        "tavily",
        "exa",
        "firecrawl",
        "anysearch",
        "deepseek",
        "brave",
        "yuanbao",
        "doubao",
    ]
    assert skipped == []


def test_free_chain_custom_order_with_aliases(monkeypatch):
    _set_all_external_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "any-search, doubao-search, tavily")
    chain, skipped = sp.resolve_chain("free", "", parse_query("q"))
    assert chain == [
        "anysearch",
        "doubao",
        "tavily",
        "exa",
        "firecrawl",
        "searxng",
        "deepseek",
        "brave",
        "yuanbao",
    ]
    assert skipped == []


def test_priority_chain_includes_new_providers(monkeypatch):
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("priority", "", parse_query("q"))
    assert chain == ["searxng", *sp.EXTERNAL_PROVIDER_ORDER]
    assert skipped == []
    assert "doubao" in chain and "anysearch" in chain
    assert chain.index("anysearch") == chain.index("doubao") + 1


def test_explicit_and_alias_chains_for_new_providers(monkeypatch):
    monkeypatch.setenv("SMART3W_DOUBAO_API_KEY", "db")
    monkeypatch.setenv("SMART3W_ANYSEARCH_API_KEY", "as")
    chain, skipped = sp.resolve_chain("any-search", "", parse_query("q"))
    assert chain == ["anysearch", "searxng"]
    assert skipped == []
    chain, skipped = sp.resolve_chain("doubao-search", "anysearch", parse_query("q"))
    assert chain == ["doubao", "anysearch"]
    assert skipped == []
    chain, skipped = sp.resolve_chain("volcengine", "any-search", parse_query("q"))
    assert chain == ["doubao", "anysearch"]
    assert skipped == []
