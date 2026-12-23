"""P1 行为测试：Tavily / Firecrawl / AnySearch / Exa 的匿名与认证双档。

覆盖：稳定匿名指纹与公开能力 API、无 key 状态与健康、请求头/请求体、显式 key
优先级、prefer_keyless 严格不跨档、匿名冷却与 keyed 多 key 轮换互不污染，
以及 test_provider_connection 的匿名探测。所有网络请求均被 monkeypatch。
"""

import json

import pytest

import smart3w_search_providers as sp
from smart3w_provider_health import ProviderHealthStore

DUAL_TIER = ("tavily", "firecrawl", "anysearch", "exa")
KEY_ONLY = ("deepseek", "brave", "yuanbao", "doubao")


def _clear_env(monkeypatch):
    """移除真实环境变量和本地 provider 配置，避免测试消耗或依赖任何真实 key。"""
    for provider in sp.PROVIDERS.values():
        for env_name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(env_name, raising=False)
    for env_name in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(sp, "load_provider_config", lambda *args, **kwargs: {})


def _tavily_payload():
    return {
        "results": [
            {
                "title": "T",
                "url": "https://example.com/tavily",
                "content": "snippet",
                "score": 0.9,
            }
        ]
    }


def _firecrawl_payload():
    return {
        "success": True,
        "data": {
            "web": [
                {
                    "title": "FC",
                    "url": "https://example.com/firecrawl",
                    "description": "desc",
                    "markdown": "# markdown",
                    "score": 0.7,
                    "metadata": {
                        "publishedTime": "2024-01-02T03:04:05Z",
                        "siteName": "FC Site",
                    },
                }
            ]
        },
    }


def _anysearch_success_payload():
    return {
        "code": 0,
        "message": "success",
        "request_id": "req-ok",
        "data": {
            "results": [
                {"title": "A", "url": "https://example.com/anysearch", "snippet": "snip"}
            ]
        },
    }


def _exa_mcp_text():
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": "Title: Anon Exa\nURL: https://example.com/exa-anon\nHighlights:\nFresh highlight",
                }
            ]
        },
    }
    return "event: message\ndata: " + json.dumps(payload) + "\n\n"


def test_keyless_public_capabilities_and_anonymous_fingerprint(monkeypatch):
    _clear_env(monkeypatch)
    for name in DUAL_TIER:
        expected = sp.key_fingerprint(name, sp.KEYLESS_KEY_ID)
        assert sp.KEYLESS_KEY_ID == "<anonymous>"
        assert sp.provider_keyless_capable(name) is True
        assert sp.provider_keyless_capable(" " + name.upper() + " ") is True
        assert sp.provider_access_modes(name) == ["anonymous", "authenticated"]
        assert sp.provider_access_modes(name.upper()) == ["anonymous", "authenticated"]
        assert sp.provider_anonymous_fingerprint(name) == sp.anonymous_fingerprint(name) == expected
        assert len(expected) == 16
        assert expected != sp.key_fingerprint(name, "sk-real-secret")
    for name in KEY_ONLY:
        assert sp.provider_keyless_capable(name) is False
        assert sp.provider_access_modes(name) == ["authenticated"]
        assert sp.provider_anonymous_fingerprint(name) == sp.key_fingerprint(name, sp.KEYLESS_KEY_ID)
    assert sp.provider_access_modes("searxng") == ["anonymous"]
    assert sp.provider_keyless_capable("does-not-exist") is False
    assert sp.provider_access_modes("does-not-exist") == []


def test_keyless_status_health_without_keys(monkeypatch):
    _clear_env(monkeypatch)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    status = {row["name"]: row for row in sp.provider_status()}
    health_rows = {row["name"]: row for row in sp.provider_health_status(store)}
    health = {name: row["health"] for name, row in health_rows.items()}
    for name in DUAL_TIER:
        provider = sp.PROVIDERS[name]
        assert provider.available() is True
        row = status[name]
        assert row["available"] is True
        assert row["keyless"] is True
        assert row["access_modes"] == ["anonymous", "authenticated"]
        assert row["key_count"] == 0
        info = health[name]
        assert info["state"] != "not_configured"
        assert info["state"] == "ok"
        assert [item["key_id"] for item in info["keys"]] == [sp.anonymous_fingerprint(name)]
    for name in KEY_ONLY:
        assert sp.PROVIDERS[name].available() is False
        row = status[name]
        assert row["available"] is False
        assert row["keyless"] is False
        assert row["access_modes"] == ["authenticated"]
        info = health[name]
        assert info["state"] == "not_configured"
        assert info["keys"] == []


def test_keyless_health_uses_real_key_fingerprint_when_keys_exist(monkeypatch):
    _clear_env(monkeypatch)
    secret = "tv-live-secret-value"
    monkeypatch.setenv("TAVILY_API_KEY", secret)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    status = {row["name"]: row for row in sp.provider_status()}
    health_rows = {row["name"]: row for row in sp.provider_health_status(store)}
    health = {name: row["health"] for name, row in health_rows.items()}
    row = status["tavily"]
    assert row["available"] is True
    assert row["keyless"] is True
    assert row["access_modes"] == ["anonymous", "authenticated"]
    assert row["key_count"] == 1
    info = health["tavily"]
    real_fp = sp.key_fingerprint("tavily", secret)
    assert [item["key_id"] for item in info["keys"]] == [real_fp]
    assert sp.anonymous_fingerprint("tavily") not in [item["key_id"] for item in info["keys"]]
    assert secret not in json.dumps(sp.provider_status())
    assert secret not in json.dumps(sp.provider_health_status(store))


def test_tavily_dual_tier_headers_and_explicit_key_precedence(monkeypatch):
    _clear_env(monkeypatch)
    calls = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return 200, _tavily_payload()

    monkeypatch.setattr(sp, "_request_json", fake_json)
    provider = sp.PROVIDERS["tavily"]
    parsed = sp.parse_query("hello")

    rows = provider.search("hello", parsed, 3, "", "", False)
    assert len(rows) == 1
    assert rows[0].access_mode == "anonymous"
    assert rows[0].to_dict()["access_mode"] == "anonymous"
    call = calls[-1]
    assert call["method"] == "POST"
    assert call["url"] == sp.TAVILY_SEARCH_URL == "https://api.tavily.com/search"
    headers = call["headers"]
    assert headers.get("Authorization") is None
    assert headers["x-tavily-access-mode"] == "keyless"
    assert call["json_body"]["query"] == "hello"

    monkeypatch.setenv("TAVILY_API_KEY", "tv-key-from-env")
    rows = provider.search("hello", parsed, 3, "", "", False)
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer tv-key-from-env"
    assert "x-tavily-access-mode" not in call["headers"]
    assert "tv-key-from-env" not in json.dumps(rows[0].to_dict())

    rows = provider.search("hello", parsed, 3, "", "", False, prefer_keyless=True)
    assert rows[0].access_mode == "anonymous"
    call = calls[-1]
    assert "Authorization" not in call["headers"]
    assert call["headers"]["x-tavily-access-mode"] == "keyless"

    rows = provider.search(
        "hello", parsed, 3, "", "", False, api_key="tv-explicit-key", prefer_keyless=True
    )
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer tv-explicit-key"
    assert "x-tavily-access-mode" not in call["headers"]


def test_firecrawl_dual_tier_headers_and_explicit_key_precedence(monkeypatch):
    _clear_env(monkeypatch)
    calls = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return 200, _firecrawl_payload()

    monkeypatch.setattr(sp, "_request_json", fake_json)
    provider = sp.PROVIDERS["firecrawl"]
    parsed = sp.parse_query("hello")

    rows = provider.search("hello", parsed, 3, "", "", False)
    assert len(rows) == 1
    assert rows[0].access_mode == "anonymous"
    call = calls[-1]
    assert call["method"] == "POST"
    assert call["url"] == sp.FIRECRAWL_SEARCH_URL == "https://api.firecrawl.dev/v2/search"
    assert call["headers"] == {"Content-Type": "application/json"}
    assert call["json_body"]["query"] == "hello"
    assert call["json_body"]["limit"] == 3

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-key-from-env")
    rows = provider.search("hello", parsed, 3, "", "", False)
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer fc-key-from-env"
    assert "fc-key-from-env" not in json.dumps(rows[0].to_dict())

    rows = provider.search("hello", parsed, 3, "", "", False, prefer_keyless=True)
    assert rows[0].access_mode == "anonymous"
    call = calls[-1]
    assert call["headers"] == {"Content-Type": "application/json"}

    rows = provider.search(
        "hello", parsed, 3, "", "", False, api_key="fc-explicit-key", prefer_keyless=True
    )
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer fc-explicit-key"


def test_anysearch_dual_tier_headers_and_explicit_key_precedence(monkeypatch):
    _clear_env(monkeypatch)
    calls = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return 200, _anysearch_success_payload()

    monkeypatch.setattr(sp, "_request_json", fake_json)
    provider = sp.PROVIDERS["anysearch"]
    parsed = sp.parse_query("hello")

    rows = provider.search("hello", parsed, 3, "", "", False)
    assert len(rows) == 1
    assert rows[0].access_mode == "anonymous"
    call = calls[-1]
    assert call["method"] == "POST"
    assert call["url"] == sp.ANYSEARCH_SEARCH_URL == "https://api.anysearch.com/v1/search"
    assert call["headers"] == {"Content-Type": "application/json"}
    assert call["json_body"] == {"query": "hello", "max_results": 3}

    monkeypatch.setenv("ANYSEARCH_API_KEY", "any-key-from-env")
    rows = provider.search("hello", parsed, 3, "", "", False)
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer any-key-from-env"
    assert "any-key-from-env" not in json.dumps(rows[0].to_dict())

    rows = provider.search("hello", parsed, 3, "", "", False, prefer_keyless=True)
    assert rows[0].access_mode == "anonymous"
    call = calls[-1]
    assert call["headers"] == {"Content-Type": "application/json"}
    assert "Authorization" not in call["headers"]

    rows = provider.search(
        "hello", parsed, 3, "", "", False, api_key="any-explicit-key", prefer_keyless=True
    )
    assert rows[0].access_mode == "authenticated"
    call = calls[-1]
    assert call["headers"]["Authorization"] == "Bearer any-explicit-key"


def test_exa_anonymous_mcp_and_keyed_rest_are_isolated(monkeypatch):
    _clear_env(monkeypatch)
    text_calls = []
    json_calls = []

    def fake_text(method, url, **kwargs):
        text_calls.append({"method": method, "url": url, **kwargs})
        return 200, _exa_mcp_text()

    def fake_json(method, url, **kwargs):
        json_calls.append({"method": method, "url": url, **kwargs})
        return 200, {"results": [{"title": "Exa", "url": "https://example.com/exa-rest"}]}

    monkeypatch.setattr(sp, "_request_text", fake_text)
    monkeypatch.setattr(sp, "_request_json", fake_json)
    provider = sp.PROVIDERS["exa"]
    parsed = sp.parse_query("hello")

    rows = provider.search("hello", parsed, 3, "", "", False)
    assert len(rows) == 1 and rows[0].access_mode == "anonymous"
    assert rows[0].url == "https://example.com/exa-anon"
    assert len(text_calls) == 1 and json_calls == []
    call = text_calls[-1]
    assert call["method"] == "POST"
    assert call["url"] == sp.EXA_MCP_URL == "https://mcp.exa.ai/mcp"
    assert call["headers"]["Accept"] == "application/json, text/event-stream"
    assert call["headers"]["Content-Type"] == "application/json"
    assert "Authorization" not in call["headers"]
    body = call["json_body"]
    assert body["jsonrpc"] == "2.0"
    assert body["method"] == "tools/call"
    assert body["params"]["name"] == "web_search_exa"
    assert body["params"]["arguments"]["query"] == "hello"
    assert body["params"]["arguments"]["numResults"] == 3

    monkeypatch.setenv("EXA_API_KEY", "exa-key-from-env")
    rows = provider.search("hello", parsed, 3, "", "", False)
    assert rows[0].access_mode == "authenticated"
    assert len(json_calls) == 1 and len(text_calls) == 1
    call = json_calls[-1]
    assert call["url"] == sp.EXA_SEARCH_URL == "https://api.exa.ai/search"
    assert call["headers"]["Authorization"] == "Bearer exa-key-from-env"
    assert call["json_body"]["query"] == "hello"
    assert "exa-key-from-env" not in json.dumps(rows[0].to_dict())

    rows = provider.search("hello", parsed, 3, "", "", False, prefer_keyless=True)
    assert rows[0].access_mode == "anonymous"
    assert len(text_calls) == 2 and len(json_calls) == 1
    assert "Authorization" not in text_calls[-1]["headers"]

    rows = provider.search(
        "hello", parsed, 3, "", "", False, api_key="exa-explicit-key", prefer_keyless=True
    )
    assert rows[0].access_mode == "authenticated"
    assert len(json_calls) == 2 and len(text_calls) == 2
    assert json_calls[-1]["headers"]["Authorization"] == "Bearer exa-explicit-key"
def test_search_external_anonymous_health_and_cooldown(monkeypatch):
    _clear_env(monkeypatch)
    now = [1000.0]
    store = ProviderHealthStore("", clock=lambda: now[0])
    calls = []

    def fake_ok(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        return 200, _tavily_payload()

    monkeypatch.setattr(sp, "_request_json", fake_ok)
    parsed = sp.parse_query("hello")
    rows = sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store)
    assert [row["access_mode"] for row in rows] == ["anonymous"]
    assert len(calls) == 1
    assert "Authorization" not in calls[0]
    assert calls[0]["x-tavily-access-mode"] == "keyless"
    anon_fp = sp.anonymous_fingerprint("tavily")
    recorded = store.status("tavily")
    assert [item["key_id"] for item in recorded["keys"]] == [anon_fp]
    info = store.status("tavily", [anon_fp])
    assert info["state"] == "ok"
    assert info["keys"][0]["last_success_at"]

    def fake_fail(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        raise sp.ProviderError(
            "Tavily 搜索请求失败（HTTP 429）", code="HTTP_429", status=429, retryable=True
        )

    monkeypatch.setattr(sp, "_request_json", fake_fail)
    with pytest.raises(sp.ProviderError) as raised:
        sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store)
    exc = raised.value
    assert exc.status == 429
    assert exc.category == "rate_limit"
    assert exc.health["category"] == "rate_limit"
    info = store.status("tavily", [anon_fp])
    assert info["state"] == "cooling"
    entry = info["keys"][0]
    assert entry["key_id"] == anon_fp
    assert entry["category"] == "rate_limit"
    assert entry["retry_after_seconds"] > 0
    assert entry["last_failure_at"]
    assert [item["key_id"] for item in store.status("tavily")["keys"]] == [anon_fp]

    before = len(calls)
    with pytest.raises(sp.ProviderError) as cooling:
        sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store)
    assert cooling.value.code == "PROVIDER_COOLDOWN"
    assert cooling.value.retryable is True
    assert cooling.value.retry_after > 0
    assert cooling.value.category == "rate_limit"
    assert cooling.value.health["category"] == "rate_limit"
    assert "匿名" in str(cooling.value) and "冷却" in str(cooling.value)
    assert len(calls) == before


def test_search_external_prefer_keyless_never_falls_back_to_configured_key(monkeypatch):
    _clear_env(monkeypatch)
    secret = "tv-secret-key-for-tier-test"
    monkeypatch.setenv("TAVILY_API_KEY", secret)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_fail(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        raise sp.ProviderError(
            "Tavily 搜索请求失败（HTTP 429）", code="HTTP_429", status=429, retryable=True
        )

    monkeypatch.setattr(sp, "_request_json", fake_fail)
    parsed = sp.parse_query("hello")
    with pytest.raises(sp.ProviderError) as raised:
        sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store, prefer_keyless=True)
    assert raised.value.status == 429
    assert len(calls) == 1
    assert "Authorization" not in calls[0]
    assert calls[0]["x-tavily-access-mode"] == "keyless"
    anon_fp = sp.anonymous_fingerprint("tavily")
    real_fp = sp.key_fingerprint("tavily", secret)
    assert [item["key_id"] for item in store.status("tavily")["keys"]] == [anon_fp]
    assert real_fp not in [item["key_id"] for item in store.status("tavily")["keys"]]
    assert store.status("tavily", [anon_fp])["state"] == "cooling"

    keyed_calls = []

    def fake_keyed_ok(method, url, **kwargs):
        keyed_calls.append(dict(kwargs["headers"]))
        return 200, _tavily_payload()

    monkeypatch.setattr(sp, "_request_json", fake_keyed_ok)
    rows = sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store, prefer_keyless=False)
    assert rows[0]["access_mode"] == "authenticated"
    assert len(keyed_calls) == 1
    assert keyed_calls[0]["Authorization"] == f"Bearer {secret}"
    assert "x-tavily-access-mode" not in keyed_calls[0]
    assert secret not in json.dumps(rows)
    ids = [item["key_id"] for item in store.status("tavily")["keys"]]
    assert set(ids) == {anon_fp, real_fp}
    assert store.status("tavily", [real_fp])["state"] == "ok"
    assert store.status("tavily", [anon_fp])["state"] == "cooling"


def test_search_external_keyed_multi_key_rotation_and_no_anonymous_fallback(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("TAVILY_API_KEYS", "tv-key-one,tv-key-two")
    parsed = sp.parse_query("hello")
    fp1 = sp.key_fingerprint("tavily", "tv-key-one")
    fp2 = sp.key_fingerprint("tavily", "tv-key-two")
    anon_fp = sp.anonymous_fingerprint("tavily")

    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_rotate(method, url, **kwargs):
        headers = dict(kwargs["headers"])
        calls.append(headers)
        if headers.get("Authorization") == "Bearer tv-key-one":
            raise sp.ProviderError(
                "Tavily 搜索请求失败（HTTP 429）", code="HTTP_429", status=429, retryable=True
            )
        return 200, _tavily_payload()

    monkeypatch.setattr(sp, "_request_json", fake_rotate)
    rows = sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store)
    assert [row["access_mode"] for row in rows] == ["authenticated"]
    assert [headers.get("Authorization") for headers in calls] == [
        "Bearer tv-key-one",
        "Bearer tv-key-two",
    ]
    assert all("x-tavily-access-mode" not in headers for headers in calls)
    ids = [item["key_id"] for item in store.status("tavily")["keys"]]
    assert set(ids) == {fp1, fp2}
    assert anon_fp not in ids
    info1 = store.status("tavily", [fp1])
    info2 = store.status("tavily", [fp2])
    assert info1["state"] == "cooling"
    assert info1["keys"][0]["category"] == "rate_limit"
    assert info2["state"] == "ok"
    assert info2["keys"][0]["last_success_at"]

    # 两个真实 key 都 429 时：只轮换 keyed，绝不发起匿名请求，也不写匿名健康。
    store_all_fail = ProviderHealthStore("", clock=lambda: 1000.0)
    all_fail_calls = []

    def fake_all_fail(method, url, **kwargs):
        headers = dict(kwargs["headers"])
        all_fail_calls.append(headers)
        raise sp.ProviderError(
            "Tavily 搜索请求失败（HTTP 429）", code="HTTP_429", status=429, retryable=True
        )

    monkeypatch.setattr(sp, "_request_json", fake_all_fail)
    with pytest.raises(sp.ProviderError) as raised:
        sp.search_external("tavily", "hello", parsed, 3, "", "", False, health=store_all_fail)
    assert raised.value.status == 429
    assert [headers.get("Authorization") for headers in all_fail_calls] == [
        "Bearer tv-key-one",
        "Bearer tv-key-two",
    ]
    assert all("x-tavily-access-mode" not in headers for headers in all_fail_calls)
    recorded_ids = [item["key_id"] for item in store_all_fail.status("tavily")["keys"]]
    assert set(recorded_ids) == {fp1, fp2}
    assert anon_fp not in recorded_ids
    assert anon_fp not in [
        item["key_id"] for item in store_all_fail.status("tavily")["keys"]
    ]


@pytest.mark.parametrize(
    ("status", "category"),
    [(403, "bot_wall"), (429, "rate_limit")],
)
def test_firecrawl_anonymous_botwall_and_rate_limit_are_cooled_down(
    monkeypatch, status, category
):
    _clear_env(monkeypatch)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_fail(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        raise sp.ProviderError(
            f"Firecrawl 搜索请求失败（HTTP {status}）",
            code=f"HTTP_{status}",
            status=status,
            retryable=False,
        )

    monkeypatch.setattr(sp, "_request_json", fake_fail)
    parsed = sp.parse_query("hello")
    with pytest.raises(sp.ProviderError) as raised:
        sp.search_external("firecrawl", "hello", parsed, 3, "", "", False, health=store)
    exc = raised.value
    assert exc.category == category
    assert exc.retryable is True
    assert exc.health["category"] == category
    assert exc.status == status
    assert len(calls) == 1
    assert "Authorization" not in calls[0]
    assert calls[0] == {"Content-Type": "application/json"}
    anon_fp = sp.anonymous_fingerprint("firecrawl")
    info = store.status("firecrawl", [anon_fp])
    assert info["state"] == "cooling"
    entry = info["keys"][0]
    assert entry["key_id"] == anon_fp
    assert entry["category"] == category
    assert entry["retry_after_seconds"] > 0

    with pytest.raises(sp.ProviderError) as cooling:
        sp.search_external("firecrawl", "hello", parsed, 3, "", "", False, health=store)
    assert cooling.value.code == "PROVIDER_COOLDOWN"
    assert cooling.value.retry_after > 0
    assert cooling.value.category == category
    assert cooling.value.health["category"] == category
    assert len(calls) == 1


def test_anysearch_bad_key_auth_failure_does_not_auto_fallback_anonymous(monkeypatch):
    _clear_env(monkeypatch)
    secret = "any-bad-secret-key"
    monkeypatch.setenv("ANYSEARCH_API_KEY", secret)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_json(method, url, **kwargs):
        headers = dict(kwargs["headers"])
        calls.append(headers)
        if headers.get("Authorization"):
            return 200, {
                "code": "invalid_api_key",
                "message": f"bad key {secret} rejected",
                "request_id": "req-bad-key",
            }
        return 200, _anysearch_success_payload()

    monkeypatch.setattr(sp, "_request_json", fake_json)
    parsed = sp.parse_query("hello")
    with pytest.raises(sp.ProviderError) as raised:
        sp.search_external("anysearch", "hello", parsed, 3, "", "", False, health=store)
    exc = raised.value
    assert exc.category == "auth"
    assert exc.status == 403
    assert exc.retryable is False
    assert len(calls) == 1
    assert calls[0]["Authorization"] == f"Bearer {secret}"
    assert secret not in str(exc)
    assert secret not in json.dumps(exc.health)
    real_fp = sp.key_fingerprint("anysearch", secret)
    anon_fp = sp.anonymous_fingerprint("anysearch")
    assert [item["key_id"] for item in store.status("anysearch")["keys"]] == [real_fp]
    assert store.status("anysearch", [real_fp])["state"] == "cooling"
    assert store.status("anysearch", [real_fp])["keys"][0]["category"] == "auth"
    assert anon_fp not in [item["key_id"] for item in store.status("anysearch")["keys"]]

    # 只有显式免费档（prefer_keyless=True）才允许改用匿名档；keyed 冷却不阻止匿名档。
    rows = sp.search_external(
        "anysearch", "hello", parsed, 3, "", "", False, health=store, prefer_keyless=True
    )
    assert [row["access_mode"] for row in rows] == ["anonymous"]
    assert len(calls) == 2
    assert "Authorization" not in calls[1]
    assert calls[1] == {"Content-Type": "application/json"}
    assert store.status("anysearch", [anon_fp])["state"] == "ok"
    assert store.status("anysearch", [real_fp])["state"] == "cooling"
    assert secret not in json.dumps(rows)


def test_provider_connection_anonymous_probe_with_keys_uses_and_records_anonymous_tier(monkeypatch):
    _clear_env(monkeypatch)
    secret = "tv-secret-for-connection-test"
    monkeypatch.setenv("TAVILY_API_KEY", secret)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_json(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        return 200, _tavily_payload()

    monkeypatch.setattr(sp, "_request_json", fake_json)
    anon_fp = sp.anonymous_fingerprint("tavily")
    result = sp.test_provider_connection("tavily", anon_fp, health=store)
    assert result["success"] is True
    assert result["access_mode"] == "anonymous"
    assert result["fingerprint"] == anon_fp
    assert result["result_count"] == 1
    assert result["category"] == "ok"
    assert result["status"] == 200
    assert "Authorization" not in calls[-1]
    assert calls[-1]["x-tavily-access-mode"] == "keyless"
    assert [item["key_id"] for item in store.status("tavily")["keys"]] == [anon_fp]
    assert store.status("tavily", [anon_fp])["state"] == "ok"
    assert secret not in json.dumps(result)

    real_fp = sp.key_fingerprint("tavily", secret)
    keyed = sp.test_provider_connection("tavily", health=store)
    assert keyed["success"] is True
    assert keyed["access_mode"] == "authenticated"
    assert keyed["fingerprint"] == real_fp
    assert calls[-1]["Authorization"] == f"Bearer {secret}"
    assert "x-tavily-access-mode" not in calls[-1]
    assert secret not in json.dumps(keyed)
    ids = [item["key_id"] for item in store.status("tavily")["keys"]]
    assert set(ids) == {anon_fp, real_fp}
    assert store.status("tavily", [real_fp])["state"] == "ok"


def test_provider_connection_without_keys_tests_anonymous_and_records_its_health(monkeypatch):
    _clear_env(monkeypatch)
    store = ProviderHealthStore("", clock=lambda: 1000.0)
    calls = []

    def fake_ok(method, url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        return 200, _firecrawl_payload()

    monkeypatch.setattr(sp, "_request_json", fake_ok)
    anon_fp = sp.anonymous_fingerprint("firecrawl")
    result = sp.test_provider_connection("firecrawl", health=store)
    assert result["success"] is True
    assert result["access_mode"] == "anonymous"
    assert result["fingerprint"] == anon_fp
    assert result["result_count"] == 1
    assert len(calls) == 1
    assert calls[0] == {"Content-Type": "application/json"}
    assert [item["key_id"] for item in store.status("firecrawl")["keys"]] == [anon_fp]
    assert store.status("firecrawl", [anon_fp])["state"] == "ok"
    assert store.status("firecrawl", [anon_fp])["keys"][0]["last_success_at"]

    with pytest.raises(sp.ProviderError) as missing:
        sp.test_provider_connection("firecrawl", "0000000000000000", health=store)
    assert missing.value.code == "KEY_NOT_FOUND"

    # 自动匿名探测失败时，结果与健康都归属匿名指纹，而不伪造任何真实 key。
    fail_store = ProviderHealthStore("", clock=lambda: 1000.0)

    def fake_fail(method, url, **kwargs):
        raise sp.ProviderError(
            "Firecrawl 搜索请求失败（HTTP 403）",
            code="HTTP_403",
            status=403,
            retryable=False,
        )

    monkeypatch.setattr(sp, "_request_json", fake_fail)
    failed = sp.test_provider_connection("firecrawl", health=fail_store)
    assert failed["success"] is False
    assert failed["access_mode"] == "anonymous"
    assert failed["fingerprint"] == anon_fp
    assert failed["category"] == "bot_wall"
    assert failed["error_code"] == "HTTP_403"
    assert failed["status"] == 403
    assert failed["message"]
    info = fail_store.status("firecrawl", [anon_fp])
    assert info["state"] == "cooling"
    assert info["keys"][0]["key_id"] == anon_fp
    assert info["keys"][0]["category"] == "bot_wall"
    assert info["keys"][0]["retry_after_seconds"] > 0
    assert info["keys"][0]["last_failure_at"]


def test_free_chain_auto_appends_keyless_and_keeps_declared_order(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "anysearch,searxng,tavily")
    monkeypatch.setenv("SMART3W_SEARCH_FALLBACKS", "brave")
    parsed = sp.parse_query("hello")

    usable, skipped = sp.resolve_chain("free", "", parsed)

    # 用户声明顺序在前，自动补齐尚未声明的 keyless providers，之后才走 fallback/priority。
    assert usable == ["anysearch", "searxng", "tavily", "exa", "firecrawl"]
    assert any(item["provider"] == "brave" for item in skipped)


def test_free_chain_with_time_window_ranks_by_anonymous_capability(monkeypatch):
    _clear_env(monkeypatch)
    # 即便配置了 Exa 真实 key，free 路由也只走匿名档；匿名 Exa 无日期参数，不能按 exact 排。
    monkeypatch.setenv("EXA_API_KEY", "exa-test-key")
    parsed = sp.parse_query("hello")

    usable, _ = sp.resolve_chain("free", "", parsed, time_range="week")

    # exact: tavily, firecrawl；anonymous Exa / SearXNG 均为 approximate（原链中 searxng 在前）；
    # unsupported: anysearch。deepseek 等 key-only 无 key 被跳过。
    assert usable == ["tavily", "firecrawl", "searxng", "exa", "anysearch"]
    assert "exa" in usable and "anysearch" in usable


def test_auto_chain_with_time_window_ranks_exact_before_approximate(monkeypatch):
    _clear_env(monkeypatch)
    parsed = sp.parse_query("hello")

    usable, _ = sp.resolve_chain("auto", "", parsed, time_range="week")

    # exact: tavily, firecrawl；approximate: exa（无 key 匿名，原链在 searxng 前）、searxng；unsupported: anysearch。
    assert usable == ["tavily", "firecrawl", "exa", "searxng", "anysearch"]


def test_auto_chain_engines_keeps_searxng_first_even_with_time_range(monkeypatch):
    _clear_env(monkeypatch)
    parsed = sp.parse_query("hello")

    usable, _ = sp.resolve_chain(
        "auto", "", parsed, engines="google", time_range="week"
    )

    # 显式 engines/categories 强制 SearXNG 优先，不做时间能力重排。
    assert usable == ["searxng", "tavily", "exa", "firecrawl", "anysearch"]
