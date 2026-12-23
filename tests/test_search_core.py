"""核心 search_web 的 provider 链、契约与 fallback 行为。"""


import smart3w_core as core
from smart3w_search_providers import ProviderError


def _clear_search_env(monkeypatch):
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)


def test_search_web_searxng_outputs_unified_contract(monkeypatch):
    _clear_search_env(monkeypatch)

    def fake_searxng(*args, **kwargs):
        return {
            "success": True,
            "engine": "searxng",
            "instance": "https://searx.example",
            "results": [
                {
                    "title": "rust async",
                    "url": "https://example.com/rust",
                    "snippet": "rust async runtime",
                    "publishedDate": "2024-01-02T03:04:05Z",
                    "engines": ["google", "bing"],
                }
            ],
            "result_count": 1,
        }

    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    out = core.search_web("site:example.com rust async", count=5)

    assert out["success"] is True
    assert out["provider"] == "searxng"
    assert out["params"]["operators"]["sites"] == ["example.com"]
    item = out["results"][0]
    assert item["published_at"] == "2024-01-02T03:04:05Z"
    assert 0.0 <= item["rerank_score"] <= 3.0
    assert item["authority"] >= 1


def test_search_web_external_content_survives_merge(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(
        core,
        "resolve_chain",
        lambda *args, **kwargs: (["deepseek"], []),
    )
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *args, **kwargs: [
            {
                "title": "T",
                "url": "https://example.com/a",
                "snippet": "S",
                "content": "full body",
                "summary": "summary",
                "provider": "deepseek",
                "provider_rank": 0,
                "engines": ["deepseek"],
                "published_at": "2024-01-02T03:04:05Z",
            }
        ],
    )

    out = core.search_web("q", count=5, provider="deepseek", need_content=True)
    assert out["success"] is True
    assert out["provider"] == "deepseek"
    item = out["results"][0]
    assert item["content"] == "full body"
    assert item["summary"] == "summary"
    assert item["provider"] == "deepseek"


def test_search_web_passes_intent_to_external_provider(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["deepseek"], []))
    captured = {}

    def fake_external(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return [
            {
                "title": "T",
                "url": "https://example.com/a",
                "snippet": "q",
                "provider": "deepseek",
                "provider_rank": 0,
                "engines": ["deepseek"],
            }
        ]

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("q", count=5, provider="deepseek", intent="rust tokio runtime")
    assert out["success"] is True
    assert captured["kwargs"]["intent"] == "rust tokio runtime"


def test_search_web_falls_back_after_provider_error(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(
        core,
        "resolve_chain",
        lambda *args, **kwargs: (["deepseek", "searxng"], [{"provider": "tavily", "reason": "未配置 API key"}]),
    )

    def fake_external(*args, **kwargs):
        raise ProviderError("rate limited", code="HTTP_429", retryable=True, status=429)

    monkeypatch.setattr(core, "search_external", fake_external)
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "instance": "https://searx.example",
            "results": [
                {"title": "fallback", "url": "https://example.com/f", "snippet": "fallback"}
            ],
            "result_count": 1,
        },
    )

    out = core.search_web("q", count=5, provider="deepseek")
    assert out["success"] is True
    assert out["provider"] == "searxng"
    assert out["fallback_used"] is True
    assert out["provider_skipped"] == [{"provider": "tavily", "reason": "未配置 API key"}]
    assert "deepseek" in out["log"]


def test_search_web_reports_no_usable_provider(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(
        core,
        "resolve_chain",
        lambda *args, **kwargs: ([], [{"provider": "deepseek", "reason": "未配置 API key"}]),
    )
    out = core.search_web("q", provider="deepseek")
    assert out["success"] is False
    assert out["provider_skipped"] == [{"provider": "deepseek", "reason": "未配置 API key"}]


def test_search_web_does_not_fallback_on_non_retryable_error(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["deepseek", "searxng"], []))
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ProviderError("bad request", code="HTTP_400", retryable=False, status=400)
        ),
    )
    monkeypatch.setattr(core, "_search_searxng", lambda *args, **kwargs: {"success": True, "results": []})

    out = core.search_web("q", provider="deepseek")
    assert out["success"] is False
    assert out["providers_tried"] == ["deepseek"]
    assert "searxng" not in out["providers_tried"]


def test_search_web_auto_selection_is_not_reported_as_fallback(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["searxng"], []))
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "instance": "https://searx.example",
            "results": [{"title": "a", "url": "https://example.com/a", "snippet": "a"}],
            "result_count": 1,
        },
    )
    out = core.search_web("q", provider="auto")
    assert out["success"] is True
    assert out["fallback_used"] is False


def test_search_web_free_strategy_uses_free_provider_without_fallback_flag(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "tavily")
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily"], []))
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *args, **kwargs: [
            {
                "title": "T",
                "url": "https://example.com/a",
                "snippet": "S",
                "provider": "tavily",
                "provider_rank": 0,
                "engines": ["tavily"],
            }
        ],
    )
    out = core.search_web("q", count=5, provider="free")
    assert out["success"] is True
    assert out["provider"] == "tavily"
    assert out["fallback_used"] is False


def test_search_web_free_strategy_reports_paid_provider_fallback(monkeypatch):
    _clear_search_env(monkeypatch)
    monkeypatch.setenv("SMART3W_SEARCH_FREE_PROVIDERS", "searxng")
    # Brave 只支持认证档，是真正的付费/需 Key 回退来源（Exa 等 keyless-capable 不再算付费回退）。
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["brave"], []))
    monkeypatch.setattr(
        core,
        "search_external",
        lambda *args, **kwargs: [
            {
                "title": "T",
                "url": "https://example.com/a",
                "snippet": "S",
                "provider": "brave",
                "provider_rank": 0,
                "engines": ["brave"],
            }
        ],
    )
    out = core.search_web("q", count=5, provider="free")
    assert out["success"] is True
    assert out["provider"] == "brave"
    assert out["fallback_used"] is True
