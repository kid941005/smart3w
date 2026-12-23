"""Exa、Firecrawl、元宝搜索 provider 与免费优先链的回归测试。"""

import pytest

import smart3w_search_providers as sp
from smart3w_provider_health import classify_provider_error
from smart3w_query import parse_query


def _clear_env(monkeypatch):
    for provider in sp.PROVIDERS.values():
        for name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(name, raising=False)
    for name in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
    ):
        monkeypatch.delenv(name, raising=False)


def _capture(monkeypatch, payload):
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, payload

    monkeypatch.setattr(sp, "_request_json", fake_request)
    return captured


def _set_all_external_keys(monkeypatch):
    for name in sp.EXTERNAL_PROVIDER_ORDER:
        monkeypatch.setenv(sp.PROVIDERS[name].key_envs[0], f"key-{name}")


def test_exa_maps_contract_and_query_operators(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("EXA_API_KEY", "exa-key")
    captured = _capture(
        monkeypatch,
        {
            "results": [
                {
                    "title": "Rust Async",
                    "url": "https://example.com/rust",
                    "text": "full text about rust",
                    "highlights": ["rust async", "runtime"],
                    "publishedDate": "2024-01-02T03:04:05Z",
                    "author": "Example",
                    "score": 0.72,
                }
            ]
        },
    )
    parsed = parse_query(
        "site:example.com -site:evil.com rust after:2024-01-01 before:2024-02-01"
    )
    rows = sp.PROVIDERS["exa"].search(parsed.cleaned or "rust", parsed, 5, "en", "week", True)

    assert captured["method"] == "POST"
    assert captured["url"] == sp.EXA_SEARCH_URL
    assert captured["headers"]["Authorization"] == "Bearer exa-key"
    body = captured["json_body"]
    assert body["query"] == "rust"
    assert body["numResults"] == 5
    assert body["includeDomains"] == ["example.com"]
    assert body["excludeDomains"] == ["evil.com"]
    assert body["startPublishedDate"] == "2024-01-01T00:00:00Z"
    assert body["endPublishedDate"] == "2024-02-01T23:59:59Z"
    assert body["contents"] == {"text": {"maxCharacters": sp.MAX_RESULT_CONTENT_CHARS}}
    item = rows[0].to_dict()
    assert item["provider"] == "exa" and item["provider_rank"] == 0
    assert item["snippet"] == "rust async\nruntime"
    assert item["summary"] == "full text about rust"
    assert item["content"] == "full text about rust"
    assert item["published_at"].startswith("2024-01-02")
    assert item["published_at_source"] == "exa"
    assert item["site_name"] == "Example"
    assert item["score"] == 0.72


def test_exa_default_text_is_bounded_and_time_range_maps(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("SMART3W_EXA_API_KEY", "exa-key")
    captured = _capture(monkeypatch, {"results": []})
    rows = sp.PROVIDERS["exa"].search("q", parse_query("q"), 150, "zh-CN", "week", False)

    assert rows == []
    body = captured["json_body"]
    assert body["numResults"] == 100
    assert body["contents"] == {"text": {"maxCharacters": sp.EXA_SNIPPET_TEXT_CHARS}}
    assert "summary" not in body["contents"]
    assert body["startPublishedDate"].endswith("Z")


def test_firecrawl_maps_contract_with_markdown(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-key")
    captured = _capture(
        monkeypatch,
        {
            "success": True,
            "data": {
                "web": [
                    {
                        "title": "T",
                        "url": "https://example.com/a",
                        "description": "short description",
                        "markdown": "# Markdown body",
                        "score": 0.4,
                        "metadata": {
                            "publishedTime": "2024-01-02T03:04:05Z",
                            "siteName": "Example",
                        },
                    }
                ]
            },
        },
    )
    parsed = parse_query("site:example.com -site:evil.com q")
    rows = sp.PROVIDERS["firecrawl"].search("q", parsed, 7, "en", "week", True)

    assert captured["method"] == "POST"
    assert captured["url"] == sp.FIRECRAWL_SEARCH_URL
    assert captured["headers"]["Authorization"] == "Bearer fc-key"
    body = captured["json_body"]
    assert body["query"] == "q"
    assert body["limit"] == 7
    assert body["tbs"] == "qdr:w"
    assert body["includeDomains"] == ["example.com"]
    assert "excludeDomains" not in body
    assert body["scrapeOptions"] == {"formats": [{"type": "markdown"}]}
    item = rows[0].to_dict()
    assert item["provider"] == "firecrawl" and item["provider_rank"] == 0
    assert item["snippet"] == "short description"
    assert item["summary"] == "short description"
    assert item["content"] == "# Markdown body"
    assert item["published_at"].startswith("2024-01-02")
    assert item["published_at_source"] == "firecrawl"
    assert item["site_name"] == "Example"
    assert item["score"] == 0.4


def test_firecrawl_exclude_only_and_no_scrape_without_need_content(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("SMART3W_FIRECRAWL_API_KEY", "fc-key")
    captured = _capture(monkeypatch, {"data": {"web": []}})
    parsed = parse_query("q -site:evil.com")
    rows = sp.PROVIDERS["firecrawl"].search("q", parsed, 5, "en", "day", False)

    assert rows == []
    body = captured["json_body"]
    assert body["excludeDomains"] == ["evil.com"]
    assert "includeDomains" not in body
    assert "scrapeOptions" not in body
    assert body["tbs"] == "qdr:d"


def test_yuanbao_maps_json_string_pages_and_truncates(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("TENCENT_YUANBAO_API_KEY", "yb-key")
    pages = [
        {
            "title": "Rust Async",
            "url": "https://example.com/a",
            "passage": "<em>Rust</em> async &amp; runtime",
            "content": "full body",
            "date": "2024-06-07 19:00:51",
            "site": "Example",
            "score": 0.9,
        },
        '{"title":"JSON row","url":"https://example.com/b","passage":"second"}',
        "not-json",
        {"title": "missing url"},
        {"title": "Third", "url": "https://example.com/c", "passage": "third"},
        {"title": "Fourth", "url": "https://example.com/d", "passage": "fourth"},
    ]
    captured = _capture(monkeypatch, {"Response": {"Pages": pages, "RequestId": "req-1"}})
    parsed = parse_query("site:example.com rust")
    rows = sp.PROVIDERS["yuanbao"].search("site:example.com rust", parsed, 3, "zh-CN", "week", True)

    assert captured["method"] == "POST"
    assert captured["url"] == sp.YUANBAO_SEARCH_URL
    assert captured["headers"]["Authorization"] == "Bearer yb-key"
    body = captured["json_body"]
    assert body == {
        "Query": "rust",
        "Cnt": 10,
        "Site": "example.com",
        "Freshness": "d7",
        "NeedContent": True,
    }
    assert [row.url for row in rows] == [
        "https://example.com/a",
        "https://example.com/b",
        "https://example.com/c",
    ]
    item = rows[0].to_dict()
    assert item["provider"] == "yuanbao" and item["provider_rank"] == 0
    assert item["title"] == "Rust Async"
    assert item["snippet"] == "Rust async & runtime"
    assert item["summary"] == "Rust async & runtime"
    assert item["content"] == "full body"
    assert item["published_at"].startswith("2024-06-07")
    assert item["published_at_source"] == "yuanbao"
    assert item["site_name"] == "Example"
    assert item["score"] == 0.9
    assert rows[1].to_dict()["provider_rank"] == 1
    assert rows[1].to_dict()["snippet"] == "second"


def test_yuanbao_exclude_sites_and_cnt_rounding(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("YUANBAO_API_KEY", "yb-key")
    captured = _capture(monkeypatch, {"Response": {"Pages": []}})
    parsed = parse_query("q -site:a.com -site:b.com")
    rows = sp.PROVIDERS["yuanbao"].search(parsed.cleaned or "q", parsed, 27, "", "", False)

    assert rows == []
    body = captured["json_body"]
    assert body["Query"] == "q"
    assert body["Cnt"] == 30
    assert body["Site"] == "exclude:a.com|b.com"
    assert "NeedContent" not in body
    assert "Freshness" not in body


@pytest.mark.parametrize(
    ("code", "status", "category", "retryable"),
    [
        ("AuthFailure.SignatureFailure", 403, "auth", False),
        ("UnauthorizedOperation", 403, "auth", False),
        ("LimitExceeded", 402, "quota", False),
        ("ResourceUnavailable", 402, "quota", False),
        ("ResourceInsufficient", 402, "quota", False),
        ("RequestLimitExceeded", 429, "rate_limit", True),
        ("InternalError", 502, "server_error", True),
    ],
)
def test_yuanbao_error_codes_are_classified(code, status, category, retryable):
    with pytest.raises(sp.ProviderError) as excinfo:
        sp._raise_yuanbao_error({"Code": code, "Message": "sensitive upstream detail"})
    error = excinfo.value
    assert error.status == status
    assert error.category == category
    assert error.retryable is retryable
    assert error.code == f"HTTP_{status}"
    assert "sensitive upstream detail" not in str(error)
    assert classify_provider_error(error) == category


def test_yuanbao_handles_business_error_and_nested_http_error(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("YUANBAO_API_KEY", "yb-key")
    monkeypatch.setattr(
        sp,
        "_request_json",
        lambda *args, **kwargs: (
            200,
            {"Response": {"Error": {"Code": "LimitExceeded", "Message": "quota"}}},
        ),
    )
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["yuanbao"].search("q", parse_query("q"), 5, "", "", False)
    assert excinfo.value.status == 402
    assert excinfo.value.category == "quota"
    assert classify_provider_error(excinfo.value) == "quota"

    def raising(*args, **kwargs):
        raise sp.ProviderError(
            "upstream",
            code="HTTP_400",
            retryable=False,
            status=400,
            provider_code="requestlimitexceeded",
            provider_message="too frequent",
        )

    monkeypatch.setattr(sp, "_request_json", raising)
    with pytest.raises(sp.ProviderError) as excinfo:
        sp.PROVIDERS["yuanbao"].search("q", parse_query("q"), 5, "", "", False)
    assert excinfo.value.status == 429
    assert excinfo.value.category == "rate_limit"
    assert excinfo.value.retryable is True


def test_tencent_nested_error_body_is_extracted():
    code, message = sp._provider_error_details(
        b'{"Response":{"Error":{"Code":"RequestLimitExceeded","Message":"too many"}}}'
    )
    assert code == "requestlimitexceeded"
    assert message == "too many"


def test_free_mode_defaults_to_searxng_before_paid(monkeypatch):
    _clear_env(monkeypatch)
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("free", "", parse_query("q"))

    assert chain == ["searxng", "tavily", "exa", "firecrawl", "anysearch", "deepseek", "brave", "yuanbao", "doubao"]
    assert skipped == []


def test_free_mode_honors_custom_order_and_aliases(monkeypatch):
    _clear_env(monkeypatch)
    _set_all_external_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "yuanbao-search, tavily, searx")
    chain, skipped = sp.resolve_chain("free", "", parse_query("q"))

    assert chain == ["yuanbao", "tavily", "searxng", "exa", "firecrawl", "anysearch", "deepseek", "brave", "doubao"]
    assert skipped == []


def test_free_mode_skips_unconfigured_but_keeps_searxng_fallback(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("EXA_API_KEY", "exa-key")
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "nonesuch,exa-search,brave")
    chain, skipped = sp.resolve_chain("free", "", parse_query("q"))

    assert chain == ["exa", "tavily", "firecrawl", "anysearch", "searxng"]
    assert {"provider": "brave", "reason": "未配置 API key"} in skipped


def test_free_mode_paid_fallback_argument_overrides_default_order(monkeypatch):
    _clear_env(monkeypatch)
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("free", "firecrawl, exa", parse_query("q"))

    assert chain == [
        "searxng", "tavily", "exa", "firecrawl", "anysearch", "deepseek", "brave", "yuanbao", "doubao"
    ]
    assert skipped == []


def test_resolve_chain_auto_need_content_order(monkeypatch):
    _clear_env(monkeypatch)
    _set_all_external_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("auto", "", parse_query("q"), need_content=True)

    assert chain == ["deepseek", "tavily", "exa", "firecrawl", "yuanbao", "doubao", "anysearch", "searxng", "brave"]
    assert skipped == []
