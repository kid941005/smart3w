"""Provider 单次尝试超时：可配、受总预算收紧、可回退且不写长冷却。"""

from __future__ import annotations

import time

import pytest

import smart3w_core as core
import smart3w_provider_health as health
import smart3w_search_providers as sp
from smart3w_query import parse_query


def _install_fake_client(monkeypatch, response_factory, captured=None):
    captured = captured if captured is not None else {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def close(self):
            return None

        def stream(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["stream_timeout"] = kwargs.get("timeout")
            return response_factory()

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)
    return captured


class _JsonResponse:
    status_code = 200
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self):
        yield b'{"results": []}'


def test_provider_timeout_seconds_reads_per_provider_env_and_falls_back(monkeypatch):
    monkeypatch.delenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", raising=False)
    monkeypatch.delenv("SMART3W_PROVIDER_TIMEOUT_SEARXNG", raising=False)
    monkeypatch.delenv("SMART3W_PROVIDER_TIMEOUT_TAVILY", raising=False)
    assert sp.provider_timeout_seconds("deepseek") == 20.0
    assert sp.provider_timeout_seconds("searxng") == 20.0

    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", "7.5")
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_SEARXNG", " 12 ")
    assert sp.provider_timeout_seconds("deepseek") == 7.5
    assert sp.provider_timeout_seconds("DeepSeek") == 7.5
    assert sp.provider_timeout_seconds("searxng") == 12.0
    assert sp.provider_timeout_seconds("tavily") == 20.0

    for raw in ("", "0", "-3", "nan", "inf", "not-a-number"):
        monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_TAVILY", raw)
        assert sp.provider_timeout_seconds("tavily") == 20.0
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_TAVILY", "999")
    assert sp.provider_timeout_seconds("tavily") == sp.MAX_PROVIDER_TIMEOUT == 120.0


def test_attempt_budget_uses_shorter_bound_and_resets_contexts(monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", "7.5")
    outer = time.monotonic() + 30.0
    before = time.monotonic()
    with sp.provider_attempt_budget("deepseek", outer_deadline=outer) as attempt_deadline:
        after = time.monotonic()
        assert before + 7.45 <= attempt_deadline <= after + 7.55
        assert sp._PROVIDER_DEADLINE.get() == outer
        assert sp._PROVIDER_ATTEMPT_DEADLINE.get() == attempt_deadline
    assert sp._PROVIDER_DEADLINE.get() is None
    assert sp._PROVIDER_ATTEMPT_DEADLINE.get() is None

    shorter = time.monotonic() + 3.0
    with sp.provider_attempt_budget("deepseek", outer_deadline=shorter) as effective:
        assert effective == shorter
        assert sp._PROVIDER_DEADLINE.get() == shorter
        assert sp._PROVIDER_ATTEMPT_DEADLINE.get() > shorter
    assert sp._PROVIDER_DEADLINE.get() is None
    assert sp._PROVIDER_ATTEMPT_DEADLINE.get() is None


def test_expired_attempt_deadline_raises_retryable_provider_timeout(monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", "0.05")

    class SlowBodyResponse:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            time.sleep(0.08)
            yield b'{"late": true}'

    captured = _install_fake_client(monkeypatch, SlowBodyResponse)
    try:
        with pytest.raises(sp.ProviderError) as caught:
            with sp.provider_attempt_budget("deepseek", outer_deadline=time.monotonic() + 10):
                sp._request_text("POST", sp.DEEPSEEK_SEARCH_URL, timeout=20)
    finally:
        sp.close_provider_clients()
    assert caught.value.code == "PROVIDER_TIMEOUT"
    assert caught.value.retryable is True
    assert caught.value.category == "timeout"
    assert 0 < captured["stream_timeout"] <= 0.05 + 1e-6
    assert sp._PROVIDER_DEADLINE.get() is None
    assert sp._PROVIDER_ATTEMPT_DEADLINE.get() is None


def test_outer_budget_still_wins_over_longer_attempt_timeout(monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", "20")

    class SlowEnterResponse:
        def __enter__(self):
            time.sleep(0.08)
            raise sp.httpx.ReadTimeout("deadline elapsed")

        def __exit__(self, *exc):
            return False

    captured = _install_fake_client(monkeypatch, SlowEnterResponse)
    try:
        with pytest.raises(sp.ProviderError) as caught:
            with sp.provider_attempt_budget("deepseek", outer_deadline=time.monotonic() + 0.04):
                sp._request_text("POST", sp.DEEPSEEK_SEARCH_URL, timeout=20)
    finally:
        sp.close_provider_clients()
    assert caught.value.code == "SEARCH_BUDGET_EXCEEDED"
    assert caught.value.retryable is False
    assert captured["stream_timeout"] <= 0.04 + 1e-6


def test_attempt_timeout_is_timeout_category_without_cooldown():
    exc = sp.ProviderError(
        "provider 请求超过单次尝试超时",
        code="PROVIDER_TIMEOUT",
        retryable=True,
        category="timeout",
    )
    assert health.classify_provider_error(exc) == health.TIMEOUT
    assert health.classify_provider_error(sp.ProviderError("attempt", code="PROVIDER_TIMEOUT")) == health.TIMEOUT
    assert health.cooldown_seconds_for(exc) == 0.0
    store = health.ProviderHealthStore("")
    info = store.record_failure("deepseek", "key-a", exc)
    assert info["category"] == "timeout"
    assert info["cooldown_seconds"] == 0.0
    assert info["cooldown_until"] is None
    assert store.cooldown_info("deepseek", "key-a") is None
    assert store.status("deepseek", ["key-a"])["state"] == "ok"


def test_search_budget_exhaustion_is_timeout_without_provider_cooldown():
    exc = sp.ProviderError(
        "provider 请求超出本次搜索总时间预算",
        code="SEARCH_BUDGET_EXCEEDED",
        retryable=False,
        category="timeout",
    )
    assert health.classify_provider_error(exc) == health.TIMEOUT
    assert health.cooldown_seconds_for(exc) == 0.0
    # 即使异常带有 Retry-After，也不能把请求级预算耗尽升级成 provider 冷却。
    with_retry_after = sp.ProviderError(
        "provider 请求超出本次搜索总时间预算",
        code="SEARCH_BUDGET_EXCEEDED",
        retryable=False,
        category="timeout",
        retry_after=30,
    )
    assert health.cooldown_seconds_for(with_retry_after) == 0.0
    store = health.ProviderHealthStore("")
    info = store.record_failure("deepseek", "key-a", exc)
    assert info["category"] == "timeout"
    assert info["cooldown_seconds"] == 0.0
    assert info["cooldown_until"] is None
    assert store.cooldown_info("deepseek", "key-a") is None
    assert store.status("deepseek", ["key-a"])["state"] == "ok"


def test_search_external_clamps_request_timeout_to_provider_setting_and_total_budget(monkeypatch):
    for name in (
        "SMART3W_DEEPSEEK_API_KEY",
        "DEEPSEEK_API_KEY",
        "SMART3W_DEEPSEEK_API_KEYS",
        "DEEPSEEK_API_KEYS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SMART3W_DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("SMART3W_PROVIDER_TIMEOUT_DEEPSEEK", "0.4")
    captured = _install_fake_client(monkeypatch, _JsonResponse)
    parsed = parse_query("needle")
    store = health.ProviderHealthStore("")
    try:
        with sp.provider_search_deadline(time.monotonic() + 10):
            assert sp.search_external("deepseek", "needle", parsed, 1, "en", "", False, health=store) == []
        assert 0.25 <= captured["stream_timeout"] <= 0.4 + 1e-6
        assert captured["stream_timeout"] < 10
        assert sp._PROVIDER_DEADLINE.get() is None
        assert sp._PROVIDER_ATTEMPT_DEADLINE.get() is None
        with sp.provider_search_deadline(time.monotonic() + 0.25):
            assert sp.search_external("deepseek", "needle", parsed, 1, "en", "", False, health=store) == []
        assert 0 < captured["stream_timeout"] <= 0.25 + 1e-6
    finally:
        sp.close_provider_clients()


def test_core_serial_fallback_continues_after_attempt_timeout(monkeypatch):
    names = ["deepseek", "tavily"]
    calls = []
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (names, []))

    def fake_external(name, query, *args, **kwargs):
        calls.append(name)
        if name == "deepseek":
            raise sp.ProviderError(
                "provider 请求超过单次尝试超时",
                code="PROVIDER_TIMEOUT",
                retryable=True,
                category="timeout",
            )
        return [{"title": "needle answer", "url": "https://tavily.example/needle", "provider": name}]

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("needle", count=2, provider="priority", deadline=time.monotonic() + 10)
    assert calls == ["deepseek", "tavily"]
    assert out["success"] is True
    assert out["provider"] == "tavily"
    assert out["providers_tried"] == names
    failure = out["provider_failures"][0]
    assert failure["provider"] == "deepseek"
    assert failure["error_code"] == "PROVIDER_TIMEOUT"
    assert failure["category"] == "timeout"
    assert failure["retryable"] is True
    assert sp._PROVIDER_DEADLINE.get() is None
    assert sp._PROVIDER_ATTEMPT_DEADLINE.get() is None
