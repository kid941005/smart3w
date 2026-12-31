"""MCP search 层的 provider 参数、缓存隔离与正文复用。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server  # noqa: E402


def test_search_passes_provider_fallback_and_intent(monkeypatch):
    captured = {}

    def fake_search(*args, **kwargs):
        captured.update(kwargs)
        return {"success": True, "results": [], "result_count": 0}

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    mcp_server.smart3w_search(
        "provider-params",
        3,
        provider="deepseek",
        fallback="tavily,searxng",
        intent="find official docs",
    )

    assert captured["provider"] == "deepseek"
    assert captured["fallback"] == "tavily,searxng"
    assert captured["intent"] == "find official docs"
    assert captured["need_content"] is False


def test_read_top_turns_on_need_content(monkeypatch):
    captured = {}

    def fake_search(*args, **kwargs):
        captured.update(kwargs)
        return {
            "success": True,
            "results": [{"title": "t", "url": "https://example.com/a"}],
            "result_count": 1,
        }

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    monkeypatch.setattr(
        mcp_server,
        "_run_fetch_file",
        lambda *args, **kwargs: {
            "success": True,
            "content": "body",
            "truncated": False,
            "total_length": 4,
        },
    )
    mcp_server.smart3w_search("need-content", 1, read_top=1)

    assert captured["need_content"] is True


def test_search_cache_key_includes_provider(monkeypatch):
    calls = []

    def fake_search(*args, **kwargs):
        calls.append(kwargs.get("provider"))
        return {"success": True, "results": [], "result_count": 0}

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    mcp_server.smart3w_search("cache-provider-key", 1, provider="deepseek")
    mcp_server.smart3w_search("cache-provider-key", 1, provider="tavily")

    assert calls == ["deepseek", "tavily"]


def test_read_top_reuses_provider_content(monkeypatch):
    payload = {
        "success": True,
        "results": [
            {
                "title": "t",
                "url": "https://example.com/reuse",
                "content": "provider body",
            }
        ],
        "result_count": 1,
    }
    monkeypatch.setattr(mcp_server, "search_web", lambda *args, **kwargs: payload)

    def fail_fetch(*args, **kwargs):
        raise AssertionError("provider content should be reused")

    monkeypatch.setattr(mcp_server, "_run_fetch_file", fail_fetch)
    result = mcp_server.smart3w_search("reuse-provider", 1, read_top=1, content_max_chars=5, response_mode="full")

    row = result["results"][0]
    assert row["content"] == "provi"
    assert row["content_truncated"] is True
    assert row["content_total_length"] == len("provider body")
    assert result["read_reused"] == 1
    assert result["read_succeeded"] == 1


def test_search_rejects_invalid_provider_arguments():
    assert mcp_server.smart3w_search("q", provider=123)["error_code"] == "INVALID_ARGUMENT"
    assert mcp_server.smart3w_search("q", fallback=[])["error_code"] == "INVALID_ARGUMENT"
    assert mcp_server.smart3w_search("q", intent=123)["error_code"] == "INVALID_ARGUMENT"
    assert mcp_server.smart3w_search("q", need_content="yes")["error_code"] == "INVALID_ARGUMENT"
