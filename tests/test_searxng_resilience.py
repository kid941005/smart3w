"""SearXNG 韧性：引擎故障透传、实例兜底、自适应翻页、超时预算与 safesearch。"""

import inspect
import json
import time

import smart3w_core as core
import smart3w_rank as rank_mod
from smart3w_query import parse_query


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def read(self, size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _body(results, unresponsive=None, total=None):
    payload = {"results": results}
    if unresponsive is not None:
        payload["unresponsive_engines"] = unresponsive
    if total is not None:
        payload["number_of_results"] = total
    return json.dumps(payload).encode("utf-8")


def _result(index):
    return {"title": f"t{index}", "url": f"https://example.com/{index}", "content": "c"}


def test_empty_instance_falls_back_and_keeps_unresponsive(monkeypatch):
    calls = []

    def fake_open(req, context=None, timeout=None):
        url = req.full_url
        calls.append(url)
        if url.startswith("https://a.example"):
            return _FakeResp(_body([], [["google", "Suspended: CAPTCHA"]]))
        return _FakeResp(_body([_result(1), _result(2)]))

    monkeypatch.setenv("SEARXNG_INSTANCES", "https://b.example")
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 2, "https://a.example")

    assert out["success"] is True
    assert out["instance"] == "https://b.example"
    assert out["result_count"] == 2
    assert out["unresponsive_engines"] == [["google", "Suspended: CAPTCHA"]]
    assert "a.example" in out["log"]
    assert len(calls) == 2


def test_all_engines_unavailable_reports_reason(monkeypatch):
    body = _body([], [["google", "Suspended: CAPTCHA"], ["duckduckgo", "CAPTCHA"]])
    monkeypatch.setattr(core, "_open_search", lambda req, **kw: _FakeResp(body))
    out = core._search_searxng("q", 5, "https://a.example")

    assert out["success"] is False
    assert out["error_code"] == "SEARCH_ENGINES_UNAVAILABLE"
    assert "Suspended: CAPTCHA" in out["error"]
    assert out["unresponsive_engines"] == [
        ["google", "Suspended: CAPTCHA"],
        ["duckduckgo", "CAPTCHA"],
    ]


def test_adaptive_pagination_uses_actual_first_page_size(monkeypatch):
    calls = []

    def fake_open(req, context=None, timeout=None):
        page = 2 if "pageno=2" in req.full_url else 1
        calls.append(page)
        if page == 1:
            return _FakeResp(_body([_result(i) for i in range(25)]))
        return _FakeResp(_body([_result(100 + i) for i in range(5)]))

    monkeypatch.delenv("SMART3W_SEARXNG_PAGE_SIZE", raising=False)
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 30, "https://a.example")

    assert out["result_count"] == 30
    assert calls == [1, 2]


def test_page_size_hint_stops_useless_pagination(monkeypatch):
    calls = []

    def fake_open(req, context=None, timeout=None):
        calls.append(req.full_url)
        return _FakeResp(_body([_result(i) for i in range(5)]))

    monkeypatch.setenv("SMART3W_SEARXNG_PAGE_SIZE", "10")
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 10, "https://a.example")

    assert out["result_count"] == 5
    assert len(calls) == 1


def test_short_first_page_without_total_does_not_paginate(monkeypatch):
    calls = []

    def fake_open(req, context=None, timeout=None):
        calls.append(req.full_url)
        return _FakeResp(_body([_result(i) for i in range(3)]))

    monkeypatch.delenv("SMART3W_SEARXNG_PAGE_SIZE", raising=False)
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 10, "https://a.example")

    assert out["result_count"] == 3
    assert len(calls) == 1


def test_total_count_forces_pagination(monkeypatch):
    calls = []

    def fake_open(req, context=None, timeout=None):
        page = 2 if "pageno=2" in req.full_url else 1
        calls.append(page)
        start = 0 if page == 1 else 3
        return _FakeResp(_body([_result(start + i) for i in range(3)], total=10))

    monkeypatch.delenv("SMART3W_SEARXNG_PAGE_SIZE", raising=False)
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 10, "https://a.example")

    assert out["result_count"] == 6
    assert calls[:2] == [1, 2]


def test_safesearch_zero_is_explicit(monkeypatch):
    captured = {}

    def fake_open(req, context=None, timeout=None):
        captured["url"] = req.full_url
        return _FakeResp(_body([_result(1)]))

    monkeypatch.setattr(core, "_open_search", fake_open)
    core._search_searxng("q", 1, "https://a.example")
    assert "safesearch=0" in captured["url"]


def test_deadline_exhausted_returns_without_request(monkeypatch):
    called = []

    def fake_open(req, **kwargs):
        called.append(req)
        return _FakeResp(b"{}")

    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core._search_searxng("q", 5, "https://a.example", deadline=time.monotonic() - 1)

    assert out["success"] is False
    assert "搜索总超时" in out["error"]
    assert called == []


def test_language_defaults_to_unset(monkeypatch):
    captured = {}

    def fake_open(req, context=None, timeout=None):
        captured["url"] = req.full_url
        return _FakeResp(_body([_result(1)]))

    monkeypatch.setattr(core, "_open_search", fake_open)
    core.cmd_search("q", 5, "https://a.example")

    assert "language=" not in captured["url"]
    assert inspect.signature(core.search_web).parameters["language"].default == ""
    assert inspect.signature(core.cmd_search).parameters["language"].default == ""


def test_finalize_uses_searxng_score_as_tiebreak(monkeypatch):
    monkeypatch.setattr(rank_mod, "dedupe_results", lambda results, *a, **k: list(results))
    low = {
        "url": "https://a.example/1",
        "title": "a",
        "snippet": "x",
        "rerank_score": 1.5,
        "score": 0.1,
        "positions": [5],
    }
    high = {
        "url": "https://b.example/1",
        "title": "b",
        "snippet": "x",
        "rerank_score": 1.5,
        "score": 0.9,
        "positions": [1],
    }

    out = rank_mod.finalize_results([low, high], parse_query("x"), 2)

    assert out[0]["url"] == "https://b.example/1"


def test_search_web_propagates_searxng_error_code(monkeypatch):
    monkeypatch.setattr(
        core,
        "_search_searxng",
        lambda *a, **k: {
            "success": False,
            "error": "searxng: 0 条结果（引擎不可用: google: access denied）",
            "error_code": "SEARCH_ENGINES_UNAVAILABLE",
            "unresponsive_engines": [["google", "access denied"]],
        },
    )

    out = core.search_web("q", 5, "https://a.example", provider="searxng")

    assert out["success"] is False
    assert out["error_code"] == "SEARCH_ENGINES_UNAVAILABLE"
    assert out["unresponsive_engines"] == [["google", "access denied"]]


def test_doctor_reports_degraded_search(monkeypatch):
    from smart3w_mcp_tools import doctor as doctor_mod

    monkeypatch.setattr(doctor_mod.srv, "_run_fetch", lambda args: "ok")
    monkeypatch.setattr(
        doctor_mod.srv,
        "search_web",
        lambda *a, **k: {
            "success": True,
            "instance": "https://a.example",
            "result_count": 3,
            "unresponsive_engines": [["google", "Suspended: CAPTCHA"]],
        },
    )

    out = doctor_mod.smart3w_doctor(check_search=True)

    assert out["success"] is True
    assert out["search"]["status"] == "degraded"
    assert out["search"]["unresponsive_engines"] == [["google", "Suspended: CAPTCHA"]]
