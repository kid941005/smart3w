"""第三方搜索 provider 的请求映射、结果契约与 fallback 链。"""

import pytest

import smart3w_search_providers as sp
from smart3w_query import parse_query


def _clear_keys(monkeypatch):
    for provider in sp.PROVIDERS.values():
        for name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(name, raising=False)
    for name in (
        "SMART3W_SEARCH_PROVIDER",
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_deepseek_maps_contract(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, {
            "results": [
                {
                    "title": "T",
                    "url": "https://example.com/a",
                    "rerank_score": 2.5,
                    "authority": 3,
                    "date": "2024-01-02T03:04:05Z",
                    "snippet": "short",
                    "summary": "S",
                    "content": "C",
                    "site_name": "Example",
                }
            ]
        }

    monkeypatch.setattr(sp, "_request_json", fake_request)
    rows = sp.PROVIDERS["deepseek"].search(
        "site:example.com q", parse_query("site:example.com q"), 5, "zh-CN", "", True
    )

    assert captured["method"] == "POST"
    assert captured["url"] == sp.DEEPSEEK_SEARCH_URL
    assert captured["json_body"]["count"] == 5
    assert captured["json_body"]["need_content"] is True
    assert captured["json_body"]["query"] == "site:example.com q lang:zh"
    item = rows[0].to_dict()
    assert item["provider"] == "deepseek"
    assert item["published_at"] == "2024-01-02T03:04:05Z"
    assert item["published_at_source"] == "deepseek"
    assert item["snippet"] == "short"
    assert item["summary"] == "S"
    assert item["content"] == "C"
    assert item["authority"] == 3


def test_deepseek_passes_intent_and_maps_language_time_range(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, {"results": []}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    sp.PROVIDERS["deepseek"].search(
        "rust " * 40,
        parse_query("rust"),
        5,
        "en-US",
        "week",
        True,
        intent="如何选择 rust 异步运行时 " * 20,
    )

    body = captured["json_body"]
    assert len(body["query"]) <= sp.MAX_DEEPSEEK_QUERY_CHARS
    assert "lang:en" in body["query"]
    assert "after:" in body["query"]
    assert body["ori_question"].startswith("如何选择")
    assert len(body["ori_question"]) <= sp.MAX_DEEPSEEK_QUERY_CHARS


def test_deepseek_rejects_empty_query(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")
    called = False

    def fake_request(method, url, **kwargs):
        nonlocal called
        called = True
        return 200, {"results": []}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    with pytest.raises(sp.ProviderError) as exc:
        sp.PROVIDERS["deepseek"].search(
            "   ",
            parse_query(""),
            5,
            "zh-CN",
            "",
            False,
        )
    assert exc.value.code == "INVALID_QUERY"
    assert not called


def test_deepseek_does_not_duplicate_query_operators(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, {"results": []}

    monkeypatch.setattr(sp, "_request_json", fake_request)
    sp.PROVIDERS["deepseek"].search(
        "q lang:en after:2024-01-01",
        parse_query("q"),
        5,
        "en",
        "week",
        False,
    )

    query = captured["json_body"]["query"]
    assert query.count("lang:") == 1
    assert query.count("after:") == 1


def test_deepseek_keeps_snippet_summary_content_and_unknown_authority(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")

    def fake_request(method, url, **kwargs):
        return 200, {
            "results": [
                {
                    "title": "T",
                    "url": "https://example.com/a",
                    "snippet": "short snippet",
                    "summary": "longer summary",
                    "content": "full body",
                    "authority": -1,
                }
            ]
        }

    monkeypatch.setattr(sp, "_request_json", fake_request)
    rows = sp.PROVIDERS["deepseek"].search(
        "q",
        parse_query("q"),
        5,
        "zh-CN",
        "",
        False,
    )
    item = rows[0].to_dict()
    assert item["snippet"] == "short snippet"
    assert item["summary"] == "longer summary"
    assert item["content"] == "full body"
    assert "authority" not in item


def test_deepseek_keeps_zero_authority(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "key")

    def fake_request(method, url, **kwargs):
        return 200, {
            "results": [
                {
                    "title": "T",
                    "url": "https://example.com/a",
                    "authority": 0,
                }
            ]
        }

    monkeypatch.setattr(sp, "_request_json", fake_request)
    rows = sp.PROVIDERS["deepseek"].search(
        "q",
        parse_query("q"),
        5,
        "zh-CN",
        "",
        False,
    )
    assert rows[0].to_dict()["authority"] == 0


def test_tavily_maps_domains_and_content(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("TAVILY_API_KEY", "key")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, {
            "results": [
                {
                    "title": "T",
                    "url": "https://example.com/a",
                    "content": "snippet",
                    "raw_content": "full",
                    "score": 0.8,
                    "published_date": "2024-01-02",
                }
            ]
        }

    monkeypatch.setattr(sp, "_request_json", fake_request)
    parsed = parse_query("site:example.com -site:evil.com q")
    rows = sp.PROVIDERS["tavily"].search("q", parsed, 5, "en", "", True)

    assert captured["json_body"]["include_domains"] == ["example.com"]
    assert captured["json_body"]["exclude_domains"] == ["evil.com"]
    assert captured["json_body"]["include_raw_content"] is True
    item = rows[0].to_dict()
    assert item["content"] == "full"
    assert item["published_at"] == "2024-01-02"


def test_brave_reads_web_results(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "key")
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, {
            "web": {
                "results": [
                    {
                        "title": "T",
                        "url": "https://example.com/a",
                        "description": "D",
                        "page_age": "2024-01-02T03:04:05Z",
                        "profile": {"name": "Example"},
                    }
                ]
            }
        }

    monkeypatch.setattr(sp, "_request_json", fake_request)
    rows = sp.PROVIDERS["brave"].search("q", parse_query("q"), 5, "en", "week", False)

    assert captured["method"] == "GET"
    assert captured["params"]["freshness"] == "pw"
    assert captured["params"]["search_lang"] == "en"
    item = rows[0].to_dict()
    assert item["published_at"] == "2024-01-02T03:04:05Z"
    assert item["site_name"] == "Example"


def test_resolve_chain_auto_prefers_external_for_site_operator(monkeypatch):
    _clear_keys(monkeypatch)
    for name in sp.EXTERNAL_PROVIDER_ORDER:
        monkeypatch.setenv(sp.PROVIDERS[name].key_envs[0], "key")
    chain, skipped = sp.resolve_chain("auto", "", parse_query("site:example.com q"))
    assert chain == ["deepseek", "tavily", "brave", "exa", "firecrawl", "yuanbao", "doubao", "anysearch", "searxng"]
    assert skipped == []


def test_resolve_chain_skips_missing_key_and_falls_back(monkeypatch):
    _clear_keys(monkeypatch)
    chain, skipped = sp.resolve_chain("deepseek", "", parse_query("q"))
    assert chain == ["searxng"]
    assert skipped == [{"provider": "deepseek", "reason": "未配置 API key"}]


def test_search_external_rejects_unknown_provider():
    with pytest.raises(sp.ProviderError):
        sp.search_external("nope", "q", parse_query("q"), 5, "zh-CN", "", False)
