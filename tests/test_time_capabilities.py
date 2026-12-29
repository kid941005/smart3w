"""时间窗口归一化、能力矩阵与各 provider 时间参数映射测试。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

import smart3w_search_providers as sp
import smart3w_time_capabilities as tc
from smart3w_query import parse_query

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


def _clear_env(monkeypatch):
    for provider in sp.PROVIDERS.values():
        for env_name in (*provider.key_envs, *provider.multi_key_envs):
            monkeypatch.delenv(env_name, raising=False)
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FALLBACKS", "SMART3W_SEARCH_FREE_PROVIDERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sp, "load_provider_config", lambda *args, **kwargs: {})


def _capture(monkeypatch, payload):
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, payload

    monkeypatch.setattr(sp, "_request_json", fake_request)
    return captured


def _search(name, time_range="", query="hi", *, parsed=None, need_content=False):
    parsed_obj = parsed if parsed is not None else parse_query(query)
    return sp.PROVIDERS[name].search(query, parsed_obj, 5, "", time_range, need_content, api_key="test-key")


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("day", "day"),
        ("week", "week"),
        ("month", "month"),
        ("year", "year"),
        (" 12H ", "12h"),
        ("1h", "1h"),
        ("3d", "3d"),
        ("2w", "2w"),
        ("2mo", "2mo"),
        ("6y", "6y"),
    ],
)
def test_normalize_time_range_accepts_fixed_and_compact_relative(raw, canonical):
    assert tc.normalize_time_range(raw) == canonical
    assert tc.validate_time_range(raw) == canonical
    assert tc.parse_time_range(raw, now=NOW).canonical == canonical


@pytest.mark.parametrize("raw", [None, "", "   ", "0d", "0h", "-3d", "2m", "1.5d", "3dfoo", "1w2d", "bogus"])
def test_time_range_rejects_ambiguous_zero_and_unknown_values(raw):
    assert tc.parse_time_range(raw, now=NOW) is None
    assert tc.normalize_time_range(raw) == ""
    if raw is None or not str(raw).strip():
        assert tc.validate_time_range(raw) == ""
    with pytest.raises(ValueError):
        tc.validate_time_range(raw, allow_empty=False)
    if raw is not None and str(raw).strip():
        with pytest.raises(ValueError):
            tc.validate_time_range(raw)


def test_validate_time_range_non_empty_accepts_valid_value():
    assert tc.validate_time_range("2w", allow_empty=False) == "2w"


def test_parse_time_range_computes_relative_and_fixed_boundaries():
    window = tc.parse_time_range("12h", now=NOW)
    assert window is not None
    assert window.after == NOW - timedelta(hours=12)
    assert window.before == NOW
    assert window.kind == "relative" and window.fixed_range == ""
    assert window.duration_seconds == 12 * 3600
    assert window.active and not window.inverted

    two_weeks = tc.parse_time_range("2w", now=NOW)
    assert two_weeks.after == NOW - timedelta(days=14)
    two_months = tc.parse_time_range("2mo", now=NOW)
    assert two_months.after == NOW - timedelta(days=60)
    assert two_months.canonical == "2mo"

    fixed_year = tc.parse_time_range("year", now=NOW)
    assert fixed_year.kind == "fixed" and fixed_year.fixed_range == "year"
    assert fixed_year.after == NOW - timedelta(days=365)


def test_time_window_explicit_bounds_override_relative_range():
    parsed = parse_query("hi after:2026-01-01 before:2026-01-31")
    window = tc.time_window(parsed, "3d", now=NOW)
    assert window.from_absolute is True and window.kind == "mixed" and window.canonical == "3d"
    assert window.after == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert window.before == datetime(2026, 1, 31, 23, 59, 59, tzinfo=timezone.utc)

    assert tc.time_window(parse_query("hi"), "", now=NOW) is None
    relative = tc.time_window(parse_query("hi"), "3d", now=NOW)
    assert relative.kind == "relative" and not relative.from_absolute
    assert relative.after == NOW - timedelta(days=3) and relative.before == NOW
    after_only = tc.time_window(parse_query("hi after:2026-01-01"), "", now=NOW)
    assert after_only.kind == "absolute" and after_only.before is None


def test_published_in_time_window_handles_date_only_and_missing_dates():
    window = tc.time_window(parse_query("hi"), "3d", now=NOW)
    assert tc.published_in_time_window("2026-06-12", window) is True
    assert tc.published_in_time_window("2026-06-11", window) is False
    assert tc.published_in_time_window("2026-06-15", window) is True
    assert tc.published_in_time_window("2026-06-16", window) is False
    assert tc.published_in_time_window("2026-06-12T13:00:00Z", window) is True
    assert tc.published_in_time_window("2026-06-12T11:59:59Z", window) is False
    assert tc.published_in_time_window("", window) is False
    assert tc.published_in_time_window("not-a-date", window) is False
    assert tc.published_in_time_window("", None) is True


@pytest.mark.parametrize(
    ("raw", "bucket"),
    [
        ("day", "day"),
        ("week", "week"),
        ("month", "month"),
        ("year", "year"),
        ("12h", "day"),
        ("3d", "week"),
        ("8d", "month"),
        ("2w", "month"),
        ("2mo", "year"),
        ("200d", "year"),
        ("2y", ""),
    ],
)
def test_approximate_fixed_range_uses_covering_bucket_or_omits(raw, bucket):
    window = tc.time_window(parse_query("hi"), raw, now=NOW)
    assert tc.approximate_fixed_range(window) == bucket


def test_approximate_fixed_range_handles_absolute_bounds():
    both = tc.time_window(parse_query("hi after:2026-01-01 before:2026-01-11"), "", now=NOW)
    assert tc.approximate_fixed_range(both) == "month"
    single = tc.time_window(parse_query("hi after:2026-01-01"), "", now=NOW)
    assert tc.approximate_fixed_range(single) == ""
    too_long = tc.time_window(parse_query("hi after:2025-01-01 before:2026-06-01"), "", now=NOW)
    assert tc.approximate_fixed_range(too_long) == ""


def test_mapping_helpers_never_pass_relative_tokens_raw():
    window = tc.time_window(parse_query("hi"), "3d", now=NOW)
    assert tc.tavily_time_params(window) == {"time_range": "week"}
    assert tc.tavily_time_params("12h") == {"time_range": "day"}
    assert tc.tavily_time_params(tc.time_window(parse_query("hi"), "2y", now=NOW)) == {}

    tbs = tc.firecrawl_tbs(window)
    assert re.fullmatch(r"cdr:1,cd_min:\d{1,2}/\d{1,2}/\d{4},cd_max:\d{1,2}/\d{1,2}/\d{4}", tbs)
    assert tc.firecrawl_tbs("12h") == "qdr:d"
    assert tc.firecrawl_tbs("week") == "qdr:w"

    exa_params = tc.exa_time_params(window)
    assert set(exa_params) == {"startPublishedDate", "endPublishedDate"}
    assert exa_params["endPublishedDate"].endswith("Z")

    assert tc.yuanbao_freshness(window) == "d7"
    assert tc.yuanbao_freshness("12h") == "d1"
    assert tc.yuanbao_freshness("2w") == "m1"
    assert tc.yuanbao_freshness("2y") == ""
    assert tc.brave_freshness(window) == "pw"
    assert tc.brave_freshness("2mo") == "py"
    assert tc.searxng_time_range("2w") == "month"
    assert tc.searxng_time_range("2y") == ""


def test_time_filter_capability_no_constraint_and_inverted():
    clean = parse_query("hi")
    for name in ("searxng", "deepseek", "tavily", "brave", "exa", "firecrawl", "yuanbao", "doubao", "anysearch"):
        cap = tc.time_filter_capability(name, clean, "")
        assert cap["level"] == "exact" and cap["supports"] is True and cap["fields"] == []
    inverted = parse_query("hi after:2026-01-10 before:2026-01-01")
    for name in ("tavily", "firecrawl", "exa", "yuanbao", "brave", "doubao", "deepseek", "anysearch", "searxng"):
        cap = tc.time_filter_capability(name, inverted, "", access_mode="authenticated")
        assert cap["level"] == "unsupported" and cap["supports"] is False and cap["fields"] == []


def test_tavily_capabilities():
    clean = parse_query("hi")
    assert tc.time_filter_capability("tavily", clean, "week")["level"] == "exact"
    assert tc.time_filter_capability("tavily", clean, "week")["fields"] == ["time_range"]
    compact = tc.time_filter_capability("tavily", clean, "3d")
    assert compact["level"] == "approximate" and compact["fields"] == ["time_range"]
    absolute = tc.time_filter_capability("tavily", parse_query("hi after:2026-01-01 before:2026-01-31"), "3d")
    assert absolute["level"] == "exact" and absolute["fields"] == ["start_date", "end_date"]
    after_only = tc.time_filter_capability("tavily", parse_query("hi after:2026-01-01"), "")
    assert after_only["level"] == "exact" and after_only["fields"] == ["start_date"]
    too_long = tc.time_filter_capability("tavily", clean, "2y")
    assert too_long["level"] == "unsupported" and too_long["fields"] == []


def test_firecrawl_capabilities():
    clean = parse_query("hi")
    fixed = tc.time_filter_capability("firecrawl", clean, "week")
    assert fixed["level"] == "exact" and fixed["fields"] == ["tbs"]
    short = tc.time_filter_capability("firecrawl", clean, "12h")
    assert short["level"] == "approximate" and short["fields"] == ["tbs"]
    long = tc.time_filter_capability("firecrawl", clean, "3d")
    assert long["level"] == "approximate" and long["fields"] == ["tbs", "cd_min", "cd_max"]
    after_only = tc.time_filter_capability("firecrawl", parse_query("hi after:2026-01-01"), "")
    assert after_only["level"] == "exact" and after_only["fields"] == ["tbs", "cd_min"]
    before_only = tc.time_filter_capability("firecrawl", parse_query("hi before:2026-01-31"), "")
    assert before_only["level"] == "exact" and before_only["fields"] == ["tbs", "cd_max"]


def test_exa_capabilities_depend_on_access_mode():
    clean = parse_query("hi")
    keyed = tc.time_filter_capability("exa", clean, "3d", access_mode="authenticated")
    assert keyed["level"] == "exact"
    assert keyed["fields"] == ["startPublishedDate", "endPublishedDate"]
    keyed_after_only = tc.time_filter_capability("exa", parse_query("hi after:2026-01-01"), "", access_mode="keyed")
    assert keyed_after_only["level"] == "exact" and keyed_after_only["fields"] == ["startPublishedDate"]
    anon = tc.time_filter_capability("exa", clean, "3d", access_mode="anonymous")
    assert anon["level"] == "approximate" and anon["fields"] == [] and anon["supports"] is True
    assert "MCP" in anon["notes"] and "后过滤" in anon["notes"]
    anon_abs = tc.time_filter_capability(
        "exa", parse_query("hi after:2026-01-01 before:2026-01-31"), "", access_mode="keyless"
    )
    assert anon_abs["level"] == "approximate" and anon_abs["fields"] == []


def test_yuanbao_and_brave_capabilities():
    clean = parse_query("hi")
    for name, field in (("yuanbao", "Freshness"), ("brave", "freshness")):
        fixed = tc.time_filter_capability(name, clean, "week")
        assert fixed["level"] == "exact" and fixed["fields"] == [field]
        compact = tc.time_filter_capability(name, clean, "3d")
        assert compact["level"] == "approximate" and compact["fields"] == [field]
        both = tc.time_filter_capability(name, parse_query("hi after:2026-01-01 before:2026-01-11"), "")
        assert both["level"] == "approximate" and both["fields"] == [field]
        single = tc.time_filter_capability(name, parse_query("hi after:2026-01-01"), "")
        assert single["level"] == "unsupported" and single["fields"] == []
        too_long = tc.time_filter_capability(name, clean, "2y")
        assert too_long["level"] == "unsupported" and too_long["fields"] == []


def test_doubao_capabilities():
    clean = parse_query("hi")
    fixed = tc.time_filter_capability("doubao", clean, "week")
    assert fixed["level"] == "exact" and fixed["fields"] == ["TimeRange"]
    compact = tc.time_filter_capability("doubao", clean, "12h")
    assert compact["level"] == "approximate" and compact["fields"] == ["TimeRange"]
    both = tc.time_filter_capability("doubao", parse_query("hi after:2026-01-01 before:2026-01-31"), "3d")
    assert both["level"] == "exact" and both["fields"] == ["TimeRange"]
    after_only = tc.time_filter_capability("doubao", parse_query("hi after:2026-01-01"), "")
    assert after_only["level"] == "approximate" and after_only["fields"] == ["TimeRange"]
    before_only = tc.time_filter_capability("doubao", parse_query("hi before:2026-01-31"), "")
    assert before_only["level"] == "unsupported" and before_only["fields"] == []
    future = parse_query("hi after:2099-01-01")
    assert tc.time_filter_capability("doubao", future, "")["level"] == "unsupported"


def test_deepseek_anysearch_and_searxng_capabilities():
    clean = parse_query("hi")
    ds = tc.time_filter_capability("deepseek", clean, "3d")
    assert ds["level"] == "approximate" and ds["fields"] == ["query:after"]
    ds_abs = tc.time_filter_capability("deepseek", parse_query("hi after:2026-01-01 before:2026-01-31"), "3d")
    assert ds_abs["level"] == "exact" and ds_abs["fields"] == ["query:after", "query:before"]
    anysearch = tc.time_filter_capability("anysearch", clean, "week")
    assert anysearch["level"] == "unsupported" and anysearch["supports"] is False
    assert anysearch["fields"] == []
    searx = tc.time_filter_capability("searxng", clean, "week")
    assert searx["level"] == "approximate" and searx["fields"] == ["time_range"]
    searx_abs = tc.time_filter_capability("searxng", parse_query("hi after:2026-01-01 before:2026-01-11"), "")
    assert searx_abs["level"] == "approximate" and searx_abs["fields"] == ["time_range"]
    searx_single = tc.time_filter_capability("searxng", parse_query("hi after:2026-01-01"), "")
    assert searx_single["level"] == "unsupported" and searx_single["fields"] == []
    unknown = tc.time_filter_capability("mystery", clean, "week")
    assert unknown["level"] == "unsupported" and unknown["supports"] is False


def test_rank_chain_by_time_is_stable_and_access_mode_aware():
    clean = parse_query("hi")
    chain = ["anysearch", "searxng", "exa", "tavily", "brave"]
    assert tc.rank_chain_by_time(chain, clean, "week", access_mode="authenticated") == [
        "exa",
        "tavily",
        "brave",
        "searxng",
        "anysearch",
    ]
    assert tc.rank_chain_by_time(chain, clean, "week", access_mode={"exa": "anonymous"}) == [
        "tavily",
        "brave",
        "searxng",
        "exa",
        "anysearch",
    ]
    assert tc.rank_chain_by_time([], clean, "week") == []


def test_tavily_request_time_mapping(monkeypatch):
    _clear_env(monkeypatch)
    captured = _capture(monkeypatch, {"results": []})
    _search("tavily", "3d")
    body = captured["json_body"]
    assert body["time_range"] == "week" and "3d" not in json.dumps(body)
    _search("tavily", "12h")
    assert captured["json_body"]["time_range"] == "day"
    _search("tavily", "week")
    assert captured["json_body"]["time_range"] == "week"
    parsed = parse_query("hi after:2026-01-01 before:2026-01-31")
    _search("tavily", "3d", query=parsed.raw, parsed=parsed)
    body = captured["json_body"]
    assert body["start_date"] == "2026-01-01" and body["end_date"] == "2026-01-31"
    assert "time_range" not in body
    after_only = parse_query("hi after:2026-01-01")
    _search("tavily", "", query=after_only.raw, parsed=after_only)
    body = captured["json_body"]
    assert body["start_date"] == "2026-01-01" and "end_date" not in body


def test_firecrawl_request_time_mapping_and_domains(monkeypatch):
    _clear_env(monkeypatch)
    captured = _capture(monkeypatch, {"success": True, "data": {"web": []}})
    _search("firecrawl", "3d")
    tbs = captured["json_body"]["tbs"]
    assert re.fullmatch(r"cdr:1,cd_min:\d{1,2}/\d{1,2}/\d{4},cd_max:\d{1,2}/\d{1,2}/\d{4}", tbs)
    assert "3d" not in json.dumps(captured["json_body"])
    _search("firecrawl", "12h")
    assert captured["json_body"]["tbs"] == "qdr:d"
    _search("firecrawl", "week")
    assert captured["json_body"]["tbs"] == "qdr:w"
    parsed = parse_query("hi site:example.com after:2026-01-01 before:2026-01-31")
    _search("firecrawl", "3d", query=parsed.raw, parsed=parsed)
    body = captured["json_body"]
    assert body["tbs"] == "cdr:1,cd_min:1/1/2026,cd_max:1/31/2026"
    assert body["includeDomains"] == ["example.com"] and "excludeDomains" not in body
    assert "3d" not in json.dumps(body)
    before_only = parse_query("hi before:2026-01-31")
    _search("firecrawl", "", query=before_only.raw, parsed=before_only)
    assert captured["json_body"]["tbs"] == "cdr:1,cd_max:1/31/2026"
    excluded = parse_query("hi -site:evil.com")
    _search("firecrawl", "3d", query=excluded.raw, parsed=excluded)
    body = captured["json_body"]
    assert body["excludeDomains"] == ["evil.com"] and "includeDomains" not in body


def test_exa_rest_request_time_mapping(monkeypatch):
    _clear_env(monkeypatch)
    captured = _capture(monkeypatch, {"results": []})
    _search("exa", "3d")
    body = captured["json_body"]
    assert set(body) >= {"startPublishedDate", "endPublishedDate"}
    assert body["startPublishedDate"].endswith("Z") and body["endPublishedDate"].endswith("Z")
    assert "3d" not in json.dumps(body)
    parsed = parse_query("hi after:2026-01-01 before:2026-01-31")
    _search("exa", "3d", query=parsed.raw, parsed=parsed)
    body = captured["json_body"]
    assert body["startPublishedDate"] == "2026-01-01T00:00:00Z"
    assert body["endPublishedDate"] == "2026-01-31T23:59:59Z"
    after_only = parse_query("hi after:2026-01-01")
    _search("exa", "", query=after_only.raw, parsed=after_only)
    body = captured["json_body"]
    assert body["startPublishedDate"] == "2026-01-01T00:00:00Z" and "endPublishedDate" not in body
    before_only = parse_query("hi before:2026-01-31")
    _search("exa", "", query=before_only.raw, parsed=before_only)
    body = captured["json_body"]
    assert body["endPublishedDate"] == "2026-01-31T23:59:59Z" and "startPublishedDate" not in body
    _search("exa", "week")
    body = captured["json_body"]
    assert body["startPublishedDate"].endswith("Z") and body["endPublishedDate"].endswith("Z")


def test_exa_anonymous_mcp_sse_shape_and_client_postfilter(monkeypatch):
    _clear_env(monkeypatch)
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    result_text = (
        f"Title: Recent Hit\nURL: https://example.com/recent\nPublished: {recent}\nHighlights:\nfirst highlight\nsecond highlight\n\n"
        f"Title: Old Hit\nURL: https://example.com/old\nPublished: {old}\nHighlights:\nold highlight\n\n"
        "Title: Undated Hit\nURL: https://example.com/undated\nHighlights:\nno date\n"
    )
    sse = (
        "event: message\ndata: "
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": result_text}]},
            }
        )
        + "\n\n"
    )
    captured = {}

    def fake_request_text(method, url, **kwargs):
        captured.update({"method": method, "url": url, **kwargs})
        return 200, sse

    monkeypatch.setattr(sp, "_request_text", fake_request_text)
    parsed = parse_query("hi")
    rows = sp.PROVIDERS["exa"].search("hi", parsed, 5, "", "3d", False, prefer_keyless=True)
    assert captured["method"] == "POST" and captured["url"] == "https://mcp.exa.ai/mcp"
    headers = captured["headers"]
    assert "Authorization" not in headers
    assert headers["Accept"] == "application/json, text/event-stream"
    rpc = captured["json_body"]
    assert rpc["jsonrpc"] == "2.0" and rpc["method"] == "tools/call"
    assert rpc["params"]["name"] == "web_search_exa"
    assert rpc["params"]["arguments"] == {"query": "hi", "numResults": 5}
    assert "3d" not in json.dumps(rpc).replace("web_search_exa", "")
    assert [row.url for row in rows] == ["https://example.com/recent"]
    row = rows[0]
    assert row.access_mode == "anonymous" and row.to_dict()["access_mode"] == "anonymous"
    assert row.title == "Recent Hit" and row.snippet == "first highlight\nsecond highlight"
    assert row.published_at.startswith(recent[:10])
    assert row.provider_rank == 0


def test_exa_anonymous_mcp_json_response_and_undated_unfiltered(monkeypatch):
    _clear_env(monkeypatch)
    result_text = "Title: Plain JSON\nURL: https://example.com/plain\nHighlights:\njson highlight\n"
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": result_text}]}}
    monkeypatch.setattr(sp, "_request_text", lambda *args, **kwargs: (200, json.dumps(payload)))
    rows = sp.PROVIDERS["exa"].search("hi", parse_query("hi"), 3, "", "", False, prefer_keyless=True)
    assert len(rows) == 1 and rows[0].url == "https://example.com/plain"
    assert rows[0].access_mode == "anonymous"
    assert rows[0].content == "" and rows[0].snippet == "json highlight"


def test_yuanbao_brave_doubao_deepseek_request_time_mapping(monkeypatch):
    _clear_env(monkeypatch)
    yb = _capture(monkeypatch, {"Response": {"Pages": []}})
    _search("yuanbao", "week")
    assert yb["json_body"]["Freshness"] == "d7"
    _search("yuanbao", "3d")
    assert yb["json_body"]["Freshness"] == "d7"
    _search("yuanbao", "12h")
    assert yb["json_body"]["Freshness"] == "d1"
    _search("yuanbao", "2w")
    assert yb["json_body"]["Freshness"] == "m1"
    parsed = parse_query("hi after:2026-01-01 before:2026-01-11")
    _search("yuanbao", "3d", query=parsed.raw, parsed=parsed)
    assert yb["json_body"]["Freshness"] == "m1"
    after_only = parse_query("hi after:2026-01-01")
    _search("yuanbao", "", query=after_only.raw, parsed=after_only)
    assert "Freshness" not in yb["json_body"]
    _search("yuanbao", "2y")
    assert "Freshness" not in yb["json_body"]

    brave = _capture(monkeypatch, {"web": {"results": []}})
    _search("brave", "week")
    assert brave["params"]["freshness"] == "pw"
    _search("brave", "3d")
    assert brave["params"]["freshness"] == "pw"
    _search("brave", "12h")
    assert brave["params"]["freshness"] == "pd"
    _search("brave", "2mo")
    assert brave["params"]["freshness"] == "py"
    _search("brave", "", query=after_only.raw, parsed=after_only)
    assert "freshness" not in brave["params"]
    _search("brave", "2y")
    assert "freshness" not in brave["params"]

    doubao = _capture(monkeypatch, {"ResponseMetadata": {}, "Result": {"WebResults": []}})
    _search("doubao", "week")
    assert doubao["json_body"]["TimeRange"] == "OneWeek"
    _search("doubao", "3d")
    range_value = doubao["json_body"]["TimeRange"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}", range_value)
    assert "3d" not in json.dumps(doubao["json_body"])
    _search("doubao", "3d", query=parsed.raw, parsed=parsed)
    assert doubao["json_body"]["TimeRange"] == "2026-01-01..2026-01-11"
    _search("doubao", "", query=after_only.raw, parsed=after_only)
    expected_today = datetime.now(timezone.utc).date().isoformat()
    assert doubao["json_body"]["TimeRange"] == f"2026-01-01..{expected_today}"
    _search("doubao", "", query=parse_query("hi before:2026-01-31").raw, parsed=parse_query("hi before:2026-01-31"))
    assert "TimeRange" not in doubao["json_body"]
    _search("doubao", "2y")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}", doubao["json_body"]["TimeRange"])

    ds = _capture(monkeypatch, {"results": []})
    _search("deepseek", "3d")
    query_text = ds["json_body"]["query"]
    assert "after:" in query_text and "3d" not in query_text
    assert "before:" not in query_text
    _search("deepseek", "3d", query=parsed.raw, parsed=parsed)
    query_text = ds["json_body"]["query"]
    assert query_text.startswith("hi after:2026-01-01 before:2026-01-11")
    assert "3d" not in query_text


def test_anysearch_receives_no_time_parameters(monkeypatch):
    _clear_env(monkeypatch)
    captured = _capture(monkeypatch, {"code": 0, "data": {"results": []}})
    _search("anysearch", "week")
    body = captured["json_body"]
    assert set(body) == {"query", "max_results"}
    parsed = parse_query("hi after:2026-01-01 before:2026-01-31")
    _search("anysearch", "3d", query=parsed.raw, parsed=parsed)
    assert set(captured["json_body"]) == {"query", "max_results"}
    assert "week" not in json.dumps(captured["json_body"])
