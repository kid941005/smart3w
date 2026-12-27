"""搜索总预算贯穿 provider 请求与融合预过滤的离线测试。"""

from __future__ import annotations

import time

import pytest

import smart3w_core as core
import smart3w_search_providers as sp


def _install_fake_client(monkeypatch, response_factory, captured=None):
    captured = captured if captured is not None else {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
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
        yield b'{"ok": true}'


def test_provider_request_clamps_timeout_to_shared_deadline_and_resets(monkeypatch):
    captured = _install_fake_client(monkeypatch, _JsonResponse)
    deadline = time.monotonic() + 0.3
    with sp.provider_search_deadline(deadline):
        status, text = sp._request_text("GET", "https://api.example.test/search", timeout=20)
    assert status == 200
    assert text == '{"ok": true}'
    assert captured["url"] == "https://api.example.test/search"
    # deadline - time.monotonic() 可能因浮点舍入比最初增加的预算多约 1e-13 秒。
    assert 0 < captured["timeout"] <= 0.3 + 1e-9
    assert sp._PROVIDER_DEADLINE.get() is None


def test_expired_shared_deadline_fails_before_opening_http_client(monkeypatch):
    def forbidden_client(**kwargs):
        raise AssertionError("expired budget must not create an HTTP client")

    monkeypatch.setattr(sp.httpx, "Client", forbidden_client)
    with pytest.raises(sp.ProviderError) as caught:
        with sp.provider_search_deadline(time.monotonic() - 1):
            sp._request_text("GET", "https://api.example.test/search")
    assert caught.value.code == "SEARCH_BUDGET_EXCEEDED"
    assert caught.value.retryable is False
    assert caught.value.category == "timeout"
    assert sp._PROVIDER_DEADLINE.get() is None


def test_provider_timeout_is_budget_only_when_shared_deadline_is_exhausted(monkeypatch):
    class TimeoutResponse:
        def __enter__(self):
            raise sp.httpx.ReadTimeout("provider timed out")

        def __exit__(self, *exc):
            return False

    _install_fake_client(monkeypatch, TimeoutResponse)
    with pytest.raises(sp.ProviderError) as ordinary:
        with sp.provider_search_deadline(time.monotonic() + 10):
            sp._request_text("GET", "https://api.example.test/search")
    assert ordinary.value.code == "TIMEOUT"
    assert ordinary.value.retryable is True
    assert ordinary.value.category == ""

    class _SlowEnterResponse(TimeoutResponse):
        def __enter__(self):
            time.sleep(0.08)
            raise sp.httpx.ReadTimeout("deadline elapsed")

    _install_fake_client(monkeypatch, _SlowEnterResponse)
    with pytest.raises(sp.ProviderError) as budget:
        with sp.provider_search_deadline(time.monotonic() + 0.04):
            sp._request_text("GET", "https://api.example.test/search")
    assert budget.value.code == "SEARCH_BUDGET_EXCEEDED"
    assert budget.value.retryable is False
    assert budget.value.category == "timeout"
    assert sp._PROVIDER_DEADLINE.get() is None


def test_streamed_provider_body_cannot_outlive_shared_deadline(monkeypatch):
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

    _install_fake_client(monkeypatch, SlowBodyResponse)
    with pytest.raises(sp.ProviderError) as caught:
        with sp.provider_search_deadline(time.monotonic() + 0.04):
            sp._request_text("GET", "https://api.example.test/search")
    assert caught.value.code == "SEARCH_BUDGET_EXCEEDED"
    assert caught.value.retryable is False
    assert caught.value.category == "timeout"


def test_search_web_fusion_shares_deadline_and_skips_prefilter_truncation(monkeypatch):
    names = ["deepseek", "tavily", "exa"]
    deadline = time.monotonic() + 5.0
    captured = {}
    counts = {}
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (names, []))

    def fake_external(name, query, *args, **kwargs):
        captured[name] = sp._PROVIDER_DEADLINE.get()
        counts[name] = args[1] if len(args) > 1 else kwargs.get("count")
        rows = []
        for offset, (title, path, rank) in enumerate(
            [
                ("noise alpha first", "noise0", 0),
                ("noise alpha second", "noise1", 1),
            ]
            if name == "deepseek"
            else [
                ("needle result first", "needle0", 2 if name == "tavily" else 4),
                ("needle result second", "needle1", 3 if name == "tavily" else 5),
            ]
        ):
            rows.append(
                {
                    "title": title,
                    "url": f"https://{name}.example/{path}{offset}",
                    "provider": name,
                    "provider_rank": rank,
                }
            )
        return rows

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("needle", count=1, provider="multi", deadline=deadline)

    assert out["success"] is True
    assert out["provider"] == "fusion"
    assert out["result_count"] == 1
    assert out["results"][0]["url"].startswith("https://tavily.example/needle")
    assert set(captured) == set(names)
    assert all(value == deadline for value in captured.values())
    assert counts == {name: 2 for name in names}
    # count=1 的缺省融合上限是 2 条；核心传入的更大上限让 6 条都进入相关性过滤。
    assert out["fusion"]["result_count"] == 6
    assert 4.0 < out["fusion"]["budget_seconds"] <= 5.0
    assert sp._PROVIDER_DEADLINE.get() is None


def test_fusion_provider_deadline_is_bounded_by_fusion_wait_budget(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["deepseek"], []))
    monkeypatch.setattr(core, "get_fusion_budget_seconds", lambda: 0.6)
    captured = []

    def fake_external(name, query, *args, **kwargs):
        captured.append(sp._PROVIDER_DEADLINE.get())
        return [
            {
                "title": "needle answer",
                "url": "https://deepseek.example/needle",
                "provider": name,
            }
        ]

    monkeypatch.setattr(core, "search_external", fake_external)
    before = time.monotonic()
    out = core.search_web("needle", count=1, provider="multi", deadline=before + 30)
    after = time.monotonic()
    assert out["success"] is True
    assert len(captured) == 1
    # 外层预算远大于融合等待预算时，HTTP 请求仍应在约 0.6s 后自行超时退出。
    assert before + 0.55 <= captured[0] <= after + 0.65
    assert captured[0] < before + 5
    assert out["fusion"]["budget_seconds"] <= 0.6
    assert sp._PROVIDER_DEADLINE.get() is None


def test_search_web_serial_external_uses_deadline_and_stops_on_budget_error(monkeypatch):
    names = ["deepseek", "tavily"]
    deadline = time.monotonic() + 3.0
    captured = []
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (names, []))

    def fake_external(name, query, *args, **kwargs):
        captured.append((name, sp._PROVIDER_DEADLINE.get()))
        raise sp.ProviderError(
            "shared budget exhausted",
            code="SEARCH_BUDGET_EXCEEDED",
            retryable=False,
            category="timeout",
        )

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("needle", count=2, provider="priority", deadline=deadline)
    assert out["success"] is False
    assert captured == [("deepseek", deadline)]
    assert out["providers_tried"] == ["deepseek"]
    failures = out["provider_failures"]
    assert len(failures) == 1
    assert failures[0]["error_code"] == "SEARCH_BUDGET_EXCEEDED"
    assert failures[0]["category"] == "timeout"
    assert failures[0]["retryable"] is False
    assert sp._PROVIDER_DEADLINE.get() is None


def test_search_web_serial_success_receives_deadline_context(monkeypatch):
    monkeypatch.setattr(core, "resolve_chain", lambda *args, **kwargs: (["deepseek"], []))
    deadline = time.monotonic() + 3.0
    captured = []

    def fake_external(name, query, *args, **kwargs):
        captured.append((name, sp._PROVIDER_DEADLINE.get()))
        return [
            {
                "title": "needle answer",
                "url": "https://deepseek.example/needle",
                "provider": name,
            }
        ]

    monkeypatch.setattr(core, "search_external", fake_external)
    out = core.search_web("needle", count=2, provider="priority", deadline=deadline)
    assert out["success"] is True
    assert out["provider"] == "deepseek"
    assert captured == [("deepseek", deadline)]
    assert sp._PROVIDER_DEADLINE.get() is None
