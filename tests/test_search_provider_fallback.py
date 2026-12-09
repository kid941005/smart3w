"""provider 鉴权失败不中断 fallback（P1-5）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_core as core  # noqa: E402
from smart3w_search_providers import ProviderError  # noqa: E402


def test_auth_failure_is_skipped_and_fallback_continues(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["tavily", "searxng"], []))

    def fake_external(name, *args, **kwargs):
        raise ProviderError("bad key", retryable=False, status=401)

    monkeypatch.setattr(core, "search_external", fake_external)
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *args, **kwargs: {
            "success": True,
            "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}],
        },
    )

    out = core.search_web("query", provider="tavily")
    assert out["success"] is True
    assert out["provider"] == "searxng"
    reasons = [item["reason"] for item in out["provider_skipped"]]
    assert any("鉴权失败" in reason for reason in reasons)
